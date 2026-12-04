"""Local search index: SQLite FTS5 with BM25 over Korean morpheme lexemes.

Text is analyzed with kohybrid's KoreanTokenizer (Kiwi) before it reaches
SQLite, so ``대한민국에서`` and ``대한민국의`` are both indexed as
``대한민국``, and FTS5's built-in BM25 ranks the matches. The original
Markdown of every chunk is stored alongside for display.

With an embedder (optional), each chunk also gets a dense vector stored in the
same file, and search fuses the BM25 and vector rankings with reciprocal rank
fusion.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Dict, Iterable, List, Optional

import numpy as np

from kohybrid import KoreanTokenizer

from .documents import chunk_markdown, is_supported, load_markdown, plain_text, title_of
from .embeddings import from_blobs, to_blob

if TYPE_CHECKING:
    from .embeddings import Embedder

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
CREATE TABLE IF NOT EXISTS chunk_vectors (
    chunk_id INTEGER PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    vector BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

# Bump when parsing, chunking or tokenizing changes, so old indexes are rebuilt.
INDEX_VERSION = 2

# How many BM25 and vector candidates each side contributes to fusion.
HYBRID_CANDIDATES = 50


def reserve_fusion(keyword: List[int], vector: List[int], k: int) -> List[int]:
    """Keep the keyword ranking and give the last quarter of the ``k`` slots
    (at least one) to vector hits the keyword side did not find.

    Morpheme BM25 is hard to beat on questions that share words with the
    document (KorQuAD Recall@1 0.896, where weighting a multilingual embedding
    model in by rank fusion lowered it), so the keyword order is never
    changed; vectors add what keywords cannot reach, such as a paraphrase that
    shares no word with the text. If the keyword side has fewer hits, vectors
    fill the rest.
    """
    reserved = max(1, k // 4) if vector else 0
    head = keyword[: max(0, k - reserved)]
    seen = set(head)
    extra = [item for item in vector if item not in seen]
    out = head + extra[: k - len(head)]
    for item in keyword[len(head):]:
        if len(out) >= k:
            break
        if item not in out:
            out.append(item)
    return out[:k]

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
    keyword_rank: Optional[int] = None
    vector_rank: Optional[int] = None


def _fts_query(lexemes: Iterable[str], match_all: bool) -> str:
    terms = list(dict.fromkeys(lexemes))
    quoted = ['"' + term.replace('"', '""') + '"' for term in terms]
    return (" AND " if match_all else " OR ").join(quoted)


class DocumentIndex:
    def __init__(
        self,
        db_path: Path,
        tokenizer: Optional[KoreanTokenizer] = None,
        embedder: Optional["Embedder"] = None,
    ) -> None:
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
                "DROP TABLE IF EXISTS chunk_vectors; DROP TABLE IF EXISTS meta; "
                "DROP TABLE IF EXISTS chunks_fts; DROP TABLE IF EXISTS chunks; DROP TABLE IF EXISTS documents;"
            )
            self.conn.execute(f"PRAGMA user_version = {INDEX_VERSION}")
        self.conn.executescript(SCHEMA)
        self.embedder = embedder
        self._vectors: Optional[tuple] = None  # cached (chunk ids, matrix)
        if embedder is not None:
            stored = self.conn.execute("SELECT value FROM meta WHERE key = 'embedding_model'").fetchone()
            if not stored or stored[0] != embedder.name:
                # Vectors from another model are not comparable: drop them; they
                # are recomputed by the next index_documents call.
                with self.conn:
                    self.conn.execute("DELETE FROM chunk_vectors")
                    self.conn.execute(
                        "INSERT OR REPLACE INTO meta (key, value) VALUES ('embedding_model', ?)", (embedder.name,)
                    )

    def close(self) -> None:
        self.conn.close()

    # ---------------------------------------------------------------- writing

    @staticmethod
    def _embedding_text(title: str, heading: Optional[str], text: str) -> str:
        parts = [title] + ([heading] if heading and heading != title else []) + [plain_text(text)]
        return "\n".join(" ".join(part.split()) for part in parts if part)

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
        vectors = None
        if self.embedder is not None and chunks:
            vectors = self.embedder.embed_documents(
                [self._embedding_text(title, c.heading, c.text) for c in chunks]
            )
        with self._lock, self.conn:
            self._vectors = None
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
                if vectors is not None:
                    self.conn.execute(
                        "INSERT INTO chunk_vectors (chunk_id, vector) VALUES (?, ?)",
                        (cur.lastrowid, to_blob(vectors[chunk.ordinal])),
                    )
        return doc_id

    def embed_missing(self, batch: int = 64) -> int:
        """Compute vectors for chunks that have none (e.g. embeddings were just
        turned on for an existing index). Returns how many were added."""
        if self.embedder is None:
            return 0
        added = 0
        while True:
            with self._lock:
                rows = self.conn.execute(
                    "SELECT c.id, d.title, c.heading, c.text FROM chunks c JOIN documents d ON d.id = c.document_id "
                    "LEFT JOIN chunk_vectors v ON v.chunk_id = c.id WHERE v.chunk_id IS NULL LIMIT ?",
                    (batch,),
                ).fetchall()
            if not rows:
                return added
            vectors = self.embedder.embed_documents([self._embedding_text(t, h, x) for _, t, h, x in rows])
            with self._lock, self.conn:
                self._vectors = None
                self.conn.executemany(
                    "INSERT OR REPLACE INTO chunk_vectors (chunk_id, vector) VALUES (?, ?)",
                    [(row[0], to_blob(vector)) for row, vector in zip(rows, vectors)],
                )
            added += len(rows)

    def _delete(self, path: str) -> bool:
        row = self.conn.execute("SELECT id FROM documents WHERE path = ?", (path,)).fetchone()
        if not row:
            return False
        self.conn.execute(
            "DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks WHERE document_id = ?)", (row[0],)
        )
        self.conn.execute("DELETE FROM documents WHERE id = ?", (row[0],))
        return True

    def remove_tree(self, path: str) -> List[str]:
        """Remove the document at ``path``, or every document under it if it is
        a folder. Returns the removed paths."""
        resolved = str(Path(path).expanduser().resolve())
        with self._lock:
            paths = [
                p for (p,) in self.conn.execute(
                    "SELECT path FROM documents WHERE path = ? OR path LIKE ? ESCAPE '\\'",
                    (resolved, _like_prefix(resolved.rstrip(os.sep) + os.sep)),
                )
            ]
        for p in paths:
            self.remove(Path(p))
        return sorted(paths)

    def remove(self, path: Path) -> bool:
        with self._lock, self.conn:
            self._vectors = None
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
        if self.embedder is not None:
            self.embed_missing()
        report.seconds = time.perf_counter() - started
        return report

    # ---------------------------------------------------------------- reading

    def _keyword_ranking(self, lexemes: List[str], limit: int, path_prefix: Optional[str], match_all: bool) -> list:
        """(chunk id, positive BM25 score) best first."""
        if not lexemes:
            return []
        sql = (
            "SELECT c.id, bm25(chunks_fts, ?, ?) AS rank FROM chunks_fts "
            "JOIN chunks c ON c.id = chunks_fts.rowid JOIN documents d ON d.id = c.document_id "
            "WHERE chunks_fts MATCH ?"
        )
        params: list = [TITLE_WEIGHT, BODY_WEIGHT, _fts_query(lexemes, match_all)]
        if path_prefix:
            sql += " AND d.path LIKE ? ESCAPE '\\'"
            params.append(_like_prefix(str(Path(path_prefix).expanduser().resolve())))
        sql += " ORDER BY rank LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self.conn.execute(sql, params).fetchall()
        # FTS5 bm25() is lower-is-better; report a positive score.
        return [(row[0], -row[1]) for row in rows]

    def _vector_matrix(self) -> tuple:
        with self._lock:
            if self._vectors is None:
                rows = self.conn.execute("SELECT chunk_id, vector FROM chunk_vectors ORDER BY chunk_id").fetchall()
                ids = np.array([row[0] for row in rows], dtype=np.int64)
                dim = len(rows[0][1]) // 4 if rows else 0
                self._vectors = (ids, from_blobs([row[1] for row in rows], dim))
            return self._vectors

    def _vector_ranking(self, query: str, limit: int, path_prefix: Optional[str]) -> list:
        """(chunk id, cosine similarity) best first."""
        ids, matrix = self._vector_matrix()
        if not len(ids):
            return []
        scores = matrix @ self.embedder.embed_query(query)
        if path_prefix:
            prefix = str(Path(path_prefix).expanduser().resolve())
            with self._lock:
                allowed = {
                    row[0]
                    for row in self.conn.execute(
                        "SELECT c.id FROM chunks c JOIN documents d ON d.id = c.document_id "
                        "WHERE d.path LIKE ? ESCAPE '\\'",
                        (_like_prefix(prefix),),
                    )
                }
            mask = np.array([int(i) in allowed for i in ids])
            scores = np.where(mask, scores, -np.inf)
        top = np.argsort(-scores)[:limit]
        return [(int(ids[i]), float(scores[i])) for i in top if np.isfinite(scores[i])]

    def search(
        self,
        query: str,
        k: int = 8,
        path_prefix: Optional[str] = None,
        match_all: bool = False,
        mode: str = "auto",
    ) -> List[Hit]:
        """Search the index.

        ``mode`` is ``"keyword"`` (BM25 over morphemes), ``"vector"``,
        ``"hybrid"`` (reciprocal rank fusion of both), or ``"auto"``: hybrid
        when an embedder is configured, keyword otherwise. ``match_all`` only
        applies to the keyword side.
        """
        if mode == "auto":
            mode = "hybrid" if self.embedder is not None else "keyword"
        if mode in ("vector", "hybrid") and self.embedder is None:
            raise ValueError("Vector search needs embeddings; start the server with --embeddings.")
        lexemes = self.tokenizer.tokenize(query)
        keyword: list = []
        vector: list = []
        if mode in ("keyword", "hybrid"):
            keyword = self._keyword_ranking(lexemes, k if mode == "keyword" else HYBRID_CANDIDATES, path_prefix, match_all)
        if mode in ("vector", "hybrid"):
            vector = self._vector_ranking(query, k if mode == "vector" else HYBRID_CANDIDATES, path_prefix)

        keyword_rank = {cid: rank for rank, (cid, _) in enumerate(keyword, start=1)}
        vector_rank = {cid: rank for rank, (cid, _) in enumerate(vector, start=1)}
        if mode == "hybrid":
            keyword_score = dict(keyword)
            vector_score = dict(vector)
            ids = reserve_fusion([cid for cid, _ in keyword], [cid for cid, _ in vector], k)
            ranked = [(cid, keyword_score.get(cid, vector_score.get(cid, 0.0))) for cid in ids]
        else:
            ranked = (keyword or vector)[:k]
        if not ranked:
            return []
        ids = [cid for cid, _ in ranked]
        with self._lock:
            rows = self.conn.execute(
                f"SELECT c.id, d.path, d.title, c.ordinal, c.heading, c.text FROM chunks c "
                f"JOIN documents d ON d.id = c.document_id WHERE c.id IN ({','.join('?' * len(ids))})",
                ids,
            ).fetchall()
        by_id: Dict[int, tuple] = {row[0]: row for row in rows}
        hits = []
        for cid, score in ranked:
            row = by_id.get(cid)
            if row is None:
                continue
            hits.append(
                Hit(
                    path=row[1], title=row[2], chunk=row[3], heading=row[4], score=round(score, 4), text=row[5],
                    keyword_rank=keyword_rank.get(cid), vector_rank=vector_rank.get(cid),
                )
            )
        return hits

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
