# /// script
# requires-python = ">=3.10"
# dependencies = ["korean-docs-mcp==0.3.0"]
# ///
"""Verify cells in two public documents with the released MCP server over stdio."""

import asyncio
import hashlib
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from mcp import Client
from mcp.client.stdio import StdioServerParameters


def download(folder, name, url, expected_sha256):
    with urlopen(url, timeout=60) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise ValueError(f"{name}: source bytes changed; check the source edition")
    path = folder / name
    path.write_bytes(data)
    return str(path)


async def demo(root):
    docs = root / "documents"
    docs.mkdir()
    workbook = download(
        docs,
        "msft-fy25-q4.xlsx",
        "https://cdn-dynmedia-1.microsoft.com/is/content/microsoftcorp/FinancialStatementFY25q4",
        "8650d557ae44d8cd55d6f7554eb22d48b6fac78ff328cb53f0456e2a053fc667",
    )
    hwpx = download(
        docs,
        "food-label.hwpx",
        "https://www.korea.kr/common/download.do?fileId=198603216&tblKey=GMN",
        "3b6e5cbe774f2c0d74bae7ada45ab4f26268e10f99389aea2743e9033ff2f3c7",
    )
    server = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "korean_docs_mcp.server",
            "--db",
            str(root / "demo.sqlite"),
        ],
    )
    async with Client(server) as client:

        async def call(name, **arguments):
            response = await client.call_tool(name, arguments)
            if response.is_error:
                raise RuntimeError(f"{name}: {response.content}")
            result = json.loads(response.content[0].text)
            if "error" in result:
                raise ValueError(result["error"])
            return result

        indexed = await call("index_documents", folder=str(docs))
        if indexed["failed"] or indexed["total_documents"] != 2:
            raise RuntimeError(f"Indexing failed: {indexed}")
        for cell, value, header, expected in [
            ("B12", "76441", "B6", "mismatch"),
            ("F12", "281724", "F6", "match"),
        ]:
            result = await call(
                "verify_excel_claim",
                path=workbook,
                sheet="Income Statements",
                cell=cell,
                metric="Total revenue",
                value=value,
                unit="million",
                year=2025,
                months=12,
            )
            print(
                f"{cell} · {value} · {result['status']} · {header}: {result['evidence'][header]}"
            )
            if result["status"] != expected:
                raise ValueError(f"Unexpected verdict for {cell}")

        hits = await call("find_hwpx_cells", path=hwpx, text="표시기준 및 가이드라인")
        (cell,) = hits["cells"]
        reopened = await call("find_hwpx_cells", path=hwpx, reference=cell["reference"])
        if reopened["cells"] != [cell]:
            raise ValueError("Reopened cell differs from the search result")
        print(
            f"{cell['text']} · 표 {cell['table']}, {cell['row']}행 {cell['column']}열 · "
            f"{cell['row_span']}행 × {cell['column_span']}열 병합"
        )
        print(cell["reference"])


if __name__ == "__main__":
    with TemporaryDirectory() as scratch:
        asyncio.run(demo(Path(scratch)))
