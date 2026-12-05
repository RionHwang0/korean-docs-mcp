"""MCP server exposing a local Korean document index (HWP, HWPX, PDF, Office, Markdown, text)."""

from __future__ import annotations

import os
from functools import lru_cache
from itertools import islice
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError
from pathlib import Path
from typing import Annotated, Literal, Optional

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from . import __version__
from .index import DocumentIndex

INSTRUCTIONS = """\
Searches the user's local Korean documents (HWP, HWPX, PDF, DOCX, XLSX, PPTX,
Markdown, text).
Call index_documents on a folder once before searching it; calling it again
only re-reads files that changed. search uses Korean morpheme analysis, so
query with the plain words you are looking for (e.g. "예산 편성 기준"), not
with full sentences. Use read_document with a path and chunk number from a
search hit to read the surrounding text; tables come back as Markdown tables,
with merged cells repeated in every row they span. list_documents shows what
is indexed; remove_document takes documents out of the index (never off disk).
"""

server = MCPServer(name="korean-docs", version=__version__, instructions=INSTRUCTIONS)


def default_db_path() -> Path:
    configured = os.environ.get("KOREAN_DOCS_DB")
    if configured:
        return Path(configured).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(Path.home(), ".local", "share")
    return Path(base) / "korean-docs-mcp" / "index.sqlite3"


def _embedder():
    model = os.environ.get("KOREAN_DOCS_EMBEDDINGS", "").strip()
    if not model or model.lower() in ("0", "false", "no", "off"):
        return None
    from .embeddings import DEFAULT_MODEL, FastEmbedEmbedder

    return FastEmbedEmbedder(DEFAULT_MODEL if model.lower() in ("1", "true", "yes", "on") else model)


@lru_cache(maxsize=1)
def get_index() -> DocumentIndex:
    return DocumentIndex(default_db_path(), embedder=_embedder())


READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

FolderArg = Annotated[
    Optional[str],
    Field(description="Only documents under this folder (and its subfolders). Omit for every indexed document."),
]


@server.tool(
    title="Index a folder of documents",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    ),
)
def index_documents(
    folder: Annotated[str, Field(description="Absolute path of the folder to index; ~ is expanded.")],
    recursive: Annotated[bool, Field(description="Also index subfolders.")] = True,
) -> dict:
    """Index the HWP, HWPX, PDF, DOCX, XLSX, PPTX, Markdown and text files in a folder.

    Call this once before search can find anything in the folder, and again
    whenever its files may have changed: only new or modified files are parsed
    again, and files deleted from the folder are dropped from the index. It
    reads the files but never changes them; the index is a local SQLite file.
    The first run over many files takes a while (parsing, and embedding if the
    server runs with embeddings). Returns how many files were indexed, updated,
    unchanged or removed, and which files failed to parse and why.
    """
    report = get_index().index_folder(Path(folder), recursive=recursive)
    result = report.as_dict()
    result["folder"] = str(Path(folder).expanduser().resolve())
    result["total_documents"] = len(get_index().documents(result["folder"]))
    return result


@server.tool(title="Search indexed documents", annotations=READ_ONLY)
def search(
    query: Annotated[
        str,
        Field(description='Keywords to look for, e.g. "청년 주거 지원 대상". Plain words work better than a full sentence.'),
    ],
    limit: Annotated[int, Field(description="Maximum number of hits, 1-30.", ge=1, le=30)] = 8,
    folder: FolderArg = None,
    match_all: Annotated[
        bool, Field(description="Only return chunks that contain every query word (keyword side only).")
    ] = False,
    mode: Annotated[
        Literal["auto", "keyword", "vector", "hybrid"],
        Field(
            description='"auto" uses hybrid when the server runs with embeddings and keyword otherwise; '
            '"vector" and "hybrid" need embeddings.'
        ),
    ] = "auto",
) -> dict:
    """Find the passages in indexed documents that match a query.

    Use this to answer a question from the user's documents; use
    list_documents instead to see which documents exist. Korean morpheme
    analysis drops particles and endings, so "예산을" also finds "예산의".
    Ranking is BM25; with embeddings enabled, the last quarter of the hits are
    semantic matches the keyword search missed. Each hit has the passage text
    (a table is returned whole as a Markdown table, with merged cells repeated
    in every row they span), its heading, the document path and title, and a
    chunk number; pass the path and chunk to read_document for the surrounding
    text. Read-only. If nothing matches, try other or fewer words, or check that
    the folder was indexed.
    """
    index = get_index()
    try:
        hits = index.search(query, k=limit, path_prefix=folder, match_all=match_all, mode=mode)
    except ValueError as exc:
        return {"error": str(exc)}
    return {
        "query": query,
        "mode": mode if mode != "auto" else ("hybrid" if index.embedder is not None else "keyword"),
        "hits": [
            {
                "path": h.path,
                "title": h.title,
                "chunk": h.chunk,
                "heading": h.heading,
                "score": h.score,
                "text": h.text,
            }
            for h in hits
        ],
    }


@server.tool(title="Read an indexed document", annotations=READ_ONLY)
def read_document(
    path: Annotated[str, Field(description="Document path exactly as returned by search or list_documents.")],
    chunk: Annotated[
        Optional[int],
        Field(description="Chunk number from a search hit; the text starts a little before it. Omit to start at the beginning."),
    ] = None,
    max_chars: Annotated[int, Field(description="Maximum characters to return, 500-20000.", ge=500, le=20000)] = 6000,
    offset: Annotated[
        Optional[int],
        Field(description="Character offset to start from, e.g. the next_offset of a previous call, to keep reading."),
    ] = None,
) -> dict:
    """Read an indexed document as Markdown, from the start, around a search hit, or from an offset.

    Use after search, when a hit's passage is not enough and you need the text
    around it, or to read a whole document page by page: when the result has a
    next_offset, call again with offset=next_offset. The document must have
    been indexed; the text comes from the index, so re-run index_documents if
    the file changed. Read-only.
    """
    index = get_index()
    doc = index.document(path)
    if doc is None:
        return {"error": f"Not indexed: {path}. Run index_documents on its folder first."}
    max_chars = max(500, min(int(max_chars), 20000))
    markdown = doc["markdown"]
    start = 0
    if offset is not None:
        start = max(0, min(int(offset), len(markdown)))
    elif chunk is not None:
        chunk_start = index.chunk_offset(path, int(chunk))
        if chunk_start is None:
            return {"error": f"Chunk {chunk} does not exist; the document has {doc['chunks']} chunks."}
        # Back up to the start of a paragraph shortly before the chunk.
        start = markdown.rfind("\n\n", 0, max(0, chunk_start - 300))
        start = 0 if start < 0 else start + 2
    end = min(len(markdown), start + max_chars)
    if end < len(markdown):
        boundary = markdown.rfind("\n", start, end)
        if boundary > start + max_chars // 2:
            end = boundary
    return {
        "path": doc["path"],
        "title": doc["title"],
        "total_chars": doc["chars"],
        "offset": start,
        "next_offset": end if end < len(markdown) else None,
        "text": markdown[start:end],
    }


def _indexed_source(path: str, suffix: str) -> Path:
    doc = get_index().document(path)
    if doc is None:
        raise ValueError(f"Not indexed: {path}")
    source = Path(doc["path"])
    if source.suffix.lower() != suffix:
        raise ValueError(f"This tool reads {suffix} files")
    return source


@server.tool(title="Verify a number against an indexed workbook", annotations=READ_ONLY)
def verify_excel_claim(
    path: Annotated[str, Field(description="Indexed .xlsx path returned by search or list_documents.")],
    sheet: Annotated[str, Field(description="Worksheet name as it appears in the workbook.")],
    cell: Annotated[str, Field(description="Address of the numeric cell, e.g. F12.")],
    metric: Annotated[str, Field(description="Metric label in the claim, e.g. Total revenue.")],
    value: Annotated[str, Field(description="Claimed number as a string in the stated unit.")],
    unit: Annotated[str, Field(description="Scale or unit of the claim, e.g. million, percent or per_share.")],
    year: Annotated[int, Field(description="Claimed reporting year.")],
    months: Annotated[int, Field(description="Length of the reporting period in months (3, 6, 9 or 12).")],
    region: Annotated[Optional[str], Field(description="Optional table range including headers, e.g. A4:H28.")] = None,
) -> dict:
    """Verify the current XLSX source value, scale, metric and reporting period.

    Use the path returned by search. Units include one, thousand, million,
    billion, ten_thousand, hundred_million, percent and per_share. Months can
    be 3, 6, 9 or 12. Region can bound one table including its headers.
    Returns match, mismatch or insufficient with the source cell evidence.
    """
    from sheetclaim import Claim, verify
    try:
        source = _indexed_source(path, ".xlsx")
        return verify(source, Claim(sheet, cell, metric, value, unit, year, months), region=region).as_dict()
    except (ValueError, OSError, BadZipFile, ParseError) as exc:
        return {"error": str(exc)}


@server.tool(title="Find source cells in an indexed HWPX table", annotations=READ_ONLY)
def find_hwpx_cells(
    path: Annotated[str, Field(description="Indexed .hwpx path returned by search or list_documents.")],
    text: Annotated[str, Field(description="Literal text to find in table cells.")] = "",
    limit: Annotated[int, Field(description="Maximum number of matching cells to return.", ge=1, le=100)] = 20,
    reference: Annotated[Optional[str], Field(description="Exact reference from a previous hit in this file.")] = None,
) -> dict:
    """Search current table cells for literal text, or reopen one fingerprinted reference.

    Each hit identifies the section, table, source row and column, and merged
    span. When reference is supplied, text is ignored. An edited document
    invalidates references to its previous version.
    """
    from hwpxrefs import Document
    try:
        doc = Document.open(_indexed_source(path, ".hwpx"))
        hits = [doc.resolve(reference)] if reference else islice(doc.find(text), limit + 1)
        cells = [c.as_dict() for c in hits]
        return {"sha256": doc.sha256, "cells": cells[:limit], "more": len(cells) > limit}
    except (ValueError, KeyError, OSError, BadZipFile, ParseError) as exc:
        return {"error": str(exc)}


@server.tool(title="List indexed documents", annotations=READ_ONLY)
def list_documents(
    folder: FolderArg = None,
    limit: Annotated[int, Field(description="Maximum number of documents to return, 1-500.", ge=1, le=500)] = 100,
    offset: Annotated[int, Field(description="Number of documents to skip, for paging.", ge=0)] = 0,
) -> dict:
    """List the documents in the index, sorted by path, with title, size, chunk count and modification time.

    Use this to see what has been indexed (for example to check that
    index_documents covered a folder, or to pick a document to read with
    read_document). To find content inside documents, use search instead.
    Results are paged: total is the number of matching documents, and when
    more remain, call again with offset=next_offset. Read-only.
    """
    documents = get_index().documents(folder)
    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
    page = documents[offset: offset + limit]
    more = offset + limit < len(documents)
    return {
        "total": len(documents),
        "count": len(page),
        "next_offset": offset + limit if more else None,
        "documents": page,
    }


@server.tool(
    title="Remove documents from the index",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False
    ),
)
def remove_document(
    path: Annotated[
        str,
        Field(description="Path of an indexed document, or of a folder to remove every indexed document under it."),
    ],
) -> dict:
    """Remove a document, or every document under a folder, from the search index.

    Use this when a document should no longer appear in search results, for
    example a file that was moved out of an indexed folder or a folder that
    should not be searched any more. It deletes index entries only: the files
    on disk are never touched, and running index_documents on the folder again
    adds them back. Returns the paths that were removed.
    """
    index = get_index()
    removed = index.remove_tree(path)
    return {"removed": removed, "count": len(removed)}


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(prog="korean-docs-mcp", description=__doc__)
    parser.add_argument("--db", help="Index database path (default: $KOREAN_DOCS_DB or ~/.local/share/korean-docs-mcp)")
    parser.add_argument("--index", metavar="FOLDER", action="append", default=[],
                        help="Index this folder before starting (repeatable)")
    parser.add_argument(
        "--embeddings",
        nargs="?",
        const="1",
        metavar="MODEL",
        help="Add semantic search with a local embedding model (needs korean-docs-mcp[embeddings]). "
        "MODEL: e5-large (default), minilm, mpnet, or a fastembed model name",
    )
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()
    if args.db:
        os.environ["KOREAN_DOCS_DB"] = args.db
    if args.embeddings:
        os.environ["KOREAN_DOCS_EMBEDDINGS"] = args.embeddings
    for folder in args.index:
        get_index().index_folder(Path(folder))
    server.run(transport=args.transport)


if __name__ == "__main__":
    main()
