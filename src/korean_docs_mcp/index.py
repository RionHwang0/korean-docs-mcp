"""Local search index: SQLite FTS5 with BM25 over Korean morpheme lexemes.

Text is analyzed with kohybrid's KoreanTokenizer (Kiwi) before it reaches
SQLite, so ``대한민국에서`` and ``대한민국의`` are both indexed as
``대한민국``, and FTS5's built-in BM25 ranks the matches. The original
Markdown of every chunk is stored alongside for display.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, List, Optional

from kohybrid import KoreanTokenizer

from .documents import chunk_markdown, is_supported, load_markdown, plain_text, title_of

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    mtime REAL NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    chars INTEGER NOT NULL,
    markdown TEXT NOT NULL,
    indexed_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    heading TEXT,
    start INTEGER NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_document ON chunks(document_id, ordinal);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    title, body, tokenize = 'unicode61 remove_diacritics 0'
);
"""

# Bump when parsing, chunking or tokenizing changes, so old indexes are rebuilt.
INDEX_VERSION = 1

# BM25 column weights: a match in the document title counts double.
TITLE_WEIGHT, BODY_WEIGHT = 2.0, 1.0


@dataclass
class IndexReport:
    indexed: List[str] = field(default_factory=list)
    updated: List[str] = field(default_factory=list)
    unchanged: int = 0
    removed: List[str] = field(default_factory=list)
    failed: List[dict] = field(default_factory=list)
    seconds: float = 0.0

    def as_dict(self) -> dict:
        return {
            "indexed": len(self.indexed),
            "updated": len(self.updated),
            "unchanged": self.unchanged,
            "removed": len(self.removed),
            "failed": self.failed,
            "seconds": round(self.seconds, 2),
        }


@dataclass
class Hit:
    path: str
    title: str
    chunk: int
    heading: Optional[str]
    score: float
    text: str


def _fts_query(lexemes: Iterable[str], match_all: bool) -> str:
    terms = list(dict.fromkeys(lexemes))
    quoted = ['"' + term.replace('"', '""') + '"' for term in terms]
    return (" AND " if match_all else " OR ").join(quoted)


class DocumentIndex:
    def __init__(self, db_path: Path, tokenizer: Optional[KoreanTokenizer] = None) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.tokenizer = tokenizer or KoreanTokenizer()
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version != INDEX_VERSION:
            # Built by another version of the analyzer: start over so every
            # document is re-read on the next index_documents call.
            self.conn.executescript(
                "DROP TABLE IF EXISTS chunks_fts; DROP TABLE IF EXISTS chunks; DROP TABLE IF EXISTS documents;"
            )
            self.conn.execute(f"PRAGMA user_version = {INDEX_VERSION}")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # ---------------------------------------------------------------- writing

    def _lexemes(self, texts: List[str]) -> List[str]:
        plain = [plain_text(text) for text in texts]
        return [" ".join(lexemes) for lexemes in self.tokenizer.tokenize_batch(plain)]

    def add_document(self, path: Path, markdown: str, stat: Optional[os.stat_result] = None, sha256: str = "") -> int:
        """Insert or replace one document and its chunks; returns the document id."""
        path = Path(path).resolve()
        stat = stat or path.stat()
        title = title_of(markdown, path)
        chunks = chunk_markdown(markdown)
        title_lexemes = self._lexemes([f"{title} {path.stem}"])[0]
        body_lexemes = self._lexemes([c.text for c in chunks]) if chunks else []
        with self._lock, self.conn:
            self._delete(str(path))
            cur = self.conn.execute(
                "INSERT INTO documents (path, title, mtime, size, sha256, chars, markdown, indexed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (str(path), title, stat.st_mtime, stat.st_size, sha256, len(markdown), markdown, time.time()),
            )
            doc_id = cur.lastrowid
            for chunk, lexemes in zip(chunks, body_lexemes):
                cur = self.conn.execute(
                    "INSERT INTO chunks (document_id, ordinal, heading, start, text) VALUES (?, ?, ?, ?, ?)",
                    (doc_id, chunk.ordinal, chunk.heading, chunk.start, chunk.text),
                )
                self.conn.execute(
                    "INSERT INTO chunks_fts (rowid, title, body) VALUES (?, ?, ?)",
                    (cur.lastrowid, title_lexemes, lexemes),
                )
        return doc_id

    def _delete(self, path: str) -> bool:
        row = self.conn.execute("SELECT id FROM documents WHERE path = ?", (path,)).fetchone()
        if not row:
            return False
        self.conn.execute(
            "DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks WHERE document_id = ?)", (row[0],)
        )
        self.conn.execute("DELETE FROM documents WHERE id = ?", (row[0],))
        return True

    def remove(self, path: Path) -> bool:
        with self._lock, self.conn:
            return self._delete(str(Path(path).resolve()))

    def index_folder(self, folder: Path, recursive: bool = True) -> IndexReport:
        """Index supported files under ``folder``; re-parse only changed files.

        Files that were indexed under this folder but no longer exist are
        removed from the index.
        """
        started = time.perf_counter()
        folder = Path(folder).expanduser().resolve()
        if not folder.is_dir():
            raise NotADirectoryError(str(folder))
        report = IndexReport()
        pattern = "**/*" if recursive else "*"
        seen = set()
        for path in sorted(folder.glob(pattern)):
            if not path.is_file() or not is_supported(path):
                continue
            if any(part.startswith(".") for part in path.relative_to(folder).parts):
                continue
            path = path.resolve()
            seen.add(str(path))
            stat = path.stat()
            with self._lock:
                row = self.conn.execute(
                    "SELECT mtime, size, sha256 FROM documents WHERE path = ?", (str(path),)
                ).fetchone()
            if row and row[0] == stat.st_mtime and row[1] == stat.st_size:
                report.unchanged += 1
                continue
            try:
                data = path.read_bytes()
                digest = hashlib.sha256(data).hexdigest()
                if row and row[2] == digest:
                    with self._lock, self.conn:
                        self.conn.execute(
                            "UPDATE documents SET mtime = ?, size = ? WHERE path = ?",
                            (stat.st_mtime, stat.st_size, str(path)),
                        )
                    report.unchanged += 1
                    continue
                markdown = load_markdown(path)
                self.add_document(path, markdown, stat, digest)
                (report.updated if row else report.indexed).append(str(path))
            except Exception as exc:  # a broken file must not stop the rest
                report.failed.append({"path": str(path), "error": f"{type(exc).__name__}: {exc}"[:300]})
        prefix = str(folder) + os.sep
        with self._lock:
            stale = [
                p for (p,) in self.conn.execute("SELECT path FROM documents WHERE path LIKE ? ESCAPE '\\'",
                                                 (_like_prefix(prefix),))
                if p not in seen and (recursive or os.path.dirname(p) == str(folder))
            ]
        for path in stale:
            self.remove(Path(path))
            report.removed.append(path)
        report.seconds = time.perf_counter() - started
        return report

    # ---------------------------------------------------------------- reading

    def search(self, query: str, k: int = 8, path_prefix: Optional[str] = None, match_all: bool = False) -> List[Hit]:
        lexemes = self.tokenizer.tokenize(query)
        if not lexemes:
            return []
        sql = (
            "SELECT d.path, d.title, c.ordinal, c.heading, bm25(chunks_fts, ?, ?) AS rank, c.text "
            "FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.rowid JOIN documents d ON d.id = c.document_id "
            "WHERE chunks_fts MATCH ?"
        )
        params: list = [TITLE_WEIGHT, BODY_WEIGHT, _fts_query(lexemes, match_all)]
        if path_prefix:
            sql += " AND d.path LIKE ? ESCAPE '\\'"
            params.append(_like_prefix(str(Path(path_prefix).expanduser().resolve())))
        sql += " ORDER BY rank LIMIT ?"
        params.append(int(k))
        with self._lock:
            rows = self.conn.execute(sql, params).fetchall()
        # FTS5 bm25() is lower-is-better; report a positive score.
        return [Hit(path=r[0], title=r[1], chunk=r[2], heading=r[3], score=round(-r[4], 4), text=r[5]) for r in rows]

    def document(self, path: str) -> Optional[dict]:
        resolved = str(Path(path).expanduser().resolve())
        with self._lock:
            row = self.conn.execute(
                "SELECT d.path, d.title, d.markdown, d.chars, d.mtime, COUNT(c.id) FROM documents d "
                "LEFT JOIN chunks c ON c.document_id = d.id WHERE d.path = ? GROUP BY d.id",
                (resolved,),
            ).fetchone()
        if not row:
            return None
        return {"path": row[0], "title": row[1], "markdown": row[2], "chars": row[3], "mtime": row[4], "chunks": row[5]}

    def chunk_offset(self, path: str, ordinal: int) -> Optional[int]:
        resolved = str(Path(path).expanduser().resolve())
        with self._lock:
            row = self.conn.execute(
                "SELECT c.start FROM chunks c JOIN documents d ON d.id = c.document_id WHERE d.path = ? AND c.ordinal = ?",
                (resolved, ordinal),
            ).fetchone()
        return row[0] if row else None

    def documents(self, path_prefix: Optional[str] = None) -> List[dict]:
        sql = ("SELECT d.path, d.title, d.chars, COUNT(c.id), d.mtime FROM documents d "
               "LEFT JOIN chunks c ON c.document_id = d.id")
        params: list = []
        if path_prefix:
            sql += " WHERE d.path LIKE ? ESCAPE '\\'"
            params.append(_like_prefix(str(Path(path_prefix).expanduser().resolve())))
        sql += " GROUP BY d.id ORDER BY d.path"
        with self._lock:
            rows = self.conn.execute(sql, params).fetchall()
        return [{"path": r[0], "title": r[1], "chars": r[2], "chunks": r[3],
                 "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(r[4]))} for r in rows]


def _like_prefix(prefix: str) -> str:
    escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return escaped + "%"
