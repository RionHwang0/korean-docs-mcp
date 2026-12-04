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
    return folder


async def test_stdio_round_trip(tmp_path, docs):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "korean_docs_mcp", "--db", str(tmp_path / "index.sqlite3")],
    )
    async with Client(params) as client:
        tools = {tool.name for tool in (await client.list_tools()).tools}
        assert tools == {"index_documents", "search", "read_document", "list_documents"}

        indexed = payload(await client.call_tool("index_documents", {"folder": str(docs)}))
        assert indexed["indexed"] == 2 and indexed["total_documents"] == 2

        listed = payload(await client.call_tool("list_documents", {}))
        assert listed["count"] == 2

        found = payload(await client.call_tool("search", {"query": "디지털 교과서 예산", "limit": 3}))
        top = found["hits"][0]
        assert Path(top["path"]).name == "2027 예산.hwpx"
        assert "| 디지털 교과서 | 495 |" in top["text"]

        page = payload(await client.call_tool("read_document", {"path": top["path"], "chunk": top["chunk"]}))
        assert "디지털 교과서" in page["text"]

        missing = payload(await client.call_tool("read_document", {"path": str(docs / "none.hwp")}))
        assert "Not indexed" in missing["error"]
