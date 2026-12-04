"""MCP server exposing a local Korean document index (HWP, HWPX, Markdown, text)."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Optional

from mcp.server.mcpserver import MCPServer

from . import __version__
from .index import DocumentIndex

INSTRUCTIONS = """\
Searches the user's local Korean documents (HWP, HWPX, Markdown, text).
Call index_documents on a folder once before searching it; calling it again
only re-reads files that changed. search uses Korean morpheme analysis, so
query with the plain words you are looking for (e.g. "예산 편성 기준"), not
with full sentences. Use read_document with a path and chunk number from a
search hit to read the surrounding text; tables come back as Markdown tables.
"""

server = MCPServer(name="korean-docs", version=__version__, instructions=INSTRUCTIONS)


def default_db_path() -> Path:
    configured = os.environ.get("KOREAN_DOCS_DB")
    if configured:
        return Path(configured).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(Path.home(), ".local", "share")
    return Path(base) / "korean-docs-mcp" / "index.sqlite3"


@lru_cache(maxsize=1)
def get_index() -> DocumentIndex:
    return DocumentIndex(default_db_path())


@server.tool()
def index_documents(folder: str, recursive: bool = True) -> dict:
    """Index HWP, HWPX, Markdown and text files in a folder so they can be searched.

    Only new or changed files are parsed again; files deleted from the folder
    are dropped from the index. Returns counts and any files that failed.

    Args:
        folder: Absolute path of the folder (``~`` is allowed).
        recursive: Also index subfolders. Default true.
    """
    report = get_index().index_folder(Path(folder), recursive=recursive)
    result = report.as_dict()
    result["folder"] = str(Path(folder).expanduser().resolve())
    result["total_documents"] = len(get_index().documents(result["folder"]))
    return result


@server.tool()
def search(query: str, limit: int = 8, folder: Optional[str] = None, match_all: bool = False) -> dict:
    """Search indexed documents with Korean morpheme-aware BM25 ranking.

    Particles and endings are ignored, so "예산을" also finds "예산의". Each hit
    returns the matching chunk (tables are kept whole as Markdown) with its
    document path and chunk number for read_document.

    Args:
        query: Words to look for, e.g. "청년 주거 지원 대상".
        limit: Maximum number of hits (1-30). Default 8.
        folder: Only search documents under this folder.
        match_all: Require every query word to appear in the chunk. Default false.
    """
    limit = max(1, min(int(limit), 30))
    hits = get_index().search(query, k=limit, path_prefix=folder, match_all=match_all)
    return {
        "query": query,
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


@server.tool()
def read_document(path: str, chunk: Optional[int] = None, max_chars: int = 6000) -> dict:
    """Read an indexed document as Markdown.

    Without ``chunk`` it returns the beginning of the document. With a chunk
    number from a search hit it returns text starting a little before that
    chunk. Use ``next_offset`` hints to keep reading long documents.

    Args:
        path: Document path as returned by search or list_documents.
        chunk: Chunk number from a search hit, to read around that match.
        max_chars: Maximum characters to return (500-20000). Default 6000.
    """
    index = get_index()
    doc = index.document(path)
    if doc is None:
        return {"error": f"Not indexed: {path}. Run index_documents on its folder first."}
    max_chars = max(500, min(int(max_chars), 20000))
    markdown = doc["markdown"]
    start = 0
    if chunk is not None:
        offset = index.chunk_offset(path, int(chunk))
        if offset is None:
            return {"error": f"Chunk {chunk} does not exist; the document has {doc['chunks']} chunks."}
        # Back up to the start of a paragraph shortly before the chunk.
        start = markdown.rfind("\n\n", 0, max(0, offset - 300))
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


@server.tool()
def list_documents(folder: Optional[str] = None) -> dict:
    """List indexed documents with their titles, sizes and chunk counts.

    Args:
        folder: Only list documents under this folder.
    """
    documents = get_index().documents(folder)
    return {"count": len(documents), "documents": documents}


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(prog="korean-docs-mcp", description=__doc__)
    parser.add_argument("--db", help="Index database path (default: $KOREAN_DOCS_DB or ~/.local/share/korean-docs-mcp)")
    parser.add_argument("--index", metavar="FOLDER", action="append", default=[],
                        help="Index this folder before starting (repeatable)")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()
    if args.db:
        os.environ["KOREAN_DOCS_DB"] = args.db
    for folder in args.index:
        get_index().index_folder(Path(folder))
    server.run(transport=args.transport)


if __name__ == "__main__":
    main()
