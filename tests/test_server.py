"""End-to-end: start the server as a subprocess and talk to it over stdio."""

import json
import shutil
import sys
from pathlib import Path

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters

FIXTURES = Path(__file__).parent / "fixtures"


def payload(result):
    assert not result.is_error, result
    if getattr(result, "structured_content", None):
        return result.structured_content
    return json.loads(result.content[0].text)


@pytest.fixture
def docs(tmp_path):
    folder = tmp_path / "공문서"
    folder.mkdir()
    shutil.copy(FIXTURES / "04_rowspan_groups.hwpx", folder / "2027 예산.hwpx")
    shutil.copy(FIXTURES / "10_reading_order.hwp", folder / "reading.hwp")
    shutil.copy(FIXTURES / "plan.pdf", folder / "계획.pdf")
    return folder


async def test_stdio_round_trip(tmp_path, docs):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "korean_docs_mcp", "--db", str(tmp_path / "index.sqlite3")],
    )
    async with Client(params) as client:
        tools = {tool.name for tool in (await client.list_tools()).tools}
        assert tools == {"index_documents", "search", "read_document", "list_documents", "remove_document", "verify_excel_claim", "find_hwpx_cells"}

        indexed = payload(await client.call_tool("index_documents", {"folder": str(docs)}))
        assert indexed["indexed"] == 3 and indexed["total_documents"] == 3

        listed = payload(await client.call_tool("list_documents", {}))
        assert listed["total"] == 3 and listed["count"] == 3 and listed["next_offset"] is None
        paged = payload(await client.call_tool("list_documents", {"limit": 2}))
        assert paged["count"] == 2 and paged["next_offset"] == 2
        rest = payload(await client.call_tool("list_documents", {"limit": 2, "offset": 2}))
        assert rest["count"] == 1 and rest["next_offset"] is None

        found = payload(await client.call_tool("search", {"query": "디지털 교과서 예산", "limit": 3}))
        top = found["hits"][0]
        assert Path(top["path"]).name == "2027 예산.hwpx"
        assert "| 디지털 교과서 | 495 |" in top["text"]

        page = payload(await client.call_tool("read_document", {"path": top["path"], "chunk": top["chunk"]}))
        assert "디지털 교과서" in page["text"]

        pdf = payload(await client.call_tool("search", {"query": "시범 학교 선정", "limit": 1}))
        assert Path(pdf["hits"][0]["path"]).name == "계획.pdf"
        assert pdf["mode"] == "keyword"

        no_vectors = payload(await client.call_tool("search", {"query": "학교", "mode": "vector"}))
        assert "embeddings" in no_vectors["error"]

        whole = payload(await client.call_tool("read_document", {"path": top["path"], "max_chars": 500}))
        if whole["next_offset"] is not None:
            more = payload(
                await client.call_tool("read_document", {"path": top["path"], "offset": whole["next_offset"]})
            )
            assert more["offset"] == whole["next_offset"]

        missing = payload(await client.call_tool("read_document", {"path": str(docs / "none.hwp")}))
        assert "Not indexed" in missing["error"]

        removed = payload(await client.call_tool("remove_document", {"path": str(docs / "계획.pdf")}))
        assert removed["count"] == 1
        assert (docs / "계획.pdf").exists()  # index entry only, file untouched
        gone = payload(await client.call_tool("search", {"query": "시범 학교 선정"}))
        assert all(Path(h["path"]).name != "계획.pdf" for h in gone["hits"])
        folder = payload(await client.call_tool("remove_document", {"path": str(docs)}))
        assert folder["count"] == 2
        assert payload(await client.call_tool("list_documents", {}))["total"] == 0


async def test_source_cells_through_stdio(tmp_path, docs):
    from openpyxl import Workbook

    path = docs / "report.xlsx"
    wb = Workbook()
    sheet = wb.active
    sheet.title = "Budget"
    for coord, value in {"A1": "단위: 백만원", "B2": "3개월", "B3": 2025,
                         "A4": "예산", "B4": 7}.items():
        sheet[coord] = value
    wb.save(path)
    params = StdioServerParameters(command=sys.executable,
                                   args=["-m", "korean_docs_mcp", "--db", str(tmp_path / "sources.sqlite3")])
    async with Client(params) as client:
        payload(await client.call_tool("index_documents", {"folder": str(docs)}))
        claim = {"path": str(path), "sheet": "Budget", "cell": "B4", "metric": "예산",
                 "value": "7", "unit": "million", "year": 2025, "months": 12}
        result = payload(await client.call_tool("verify_excel_claim", claim))
        assert result["status"] == "mismatch" and result["evidence"]["B2"] == "3개월"
        hwpx = str(docs / "2027 예산.hwpx")
        hit = payload(await client.call_tool("find_hwpx_cells", {"path": hwpx, "text": "분야"}))["cells"][0]
        reopened = payload(await client.call_tool("find_hwpx_cells", {"path": hwpx, "reference": hit["reference"]}))
        assert reopened["cells"] == [hit]
