"""Retrieval benchmark on KorQuAD 1.0 (dev): which SQLite FTS5 setup finds Korean text?

Task: for each of the 5,774 dev questions, find the paragraph it was written
from among all 964 dev paragraphs. Every method uses SQLite FTS5 with its
built-in bm25() ranking and OR-matching of the query terms; only the way
text is split into terms changes.

Methods
  unicode61   FTS5's default tokenizer (splits on spaces and punctuation)
  trigram     FTS5's trigram tokenizer (character 3-grams; substring match)
  morphemes   korean-docs-mcp: Kiwi morpheme lexemes from kohybrid, then unicode61

Usage
  git clone --depth 1 https://github.com/korquad/korquad.github.io
  python benchmarks/korquad.py --data korquad.github.io/dataset/KorQuAD_v1.0_dev.json

KorQuAD 1.0 is licensed CC BY-ND 2.0 KR; it is downloaded, not redistributed.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import tempfile
import time

from kohybrid import KoreanTokenizer

from korean_docs_mcp.index import DocumentIndex, _fts_query


def load(path):
    data = json.load(open(path, encoding="utf-8"))["data"]
    paragraphs, questions = [], []
    for article in data:
        for paragraph in article["paragraphs"]:
            pid = len(paragraphs)
            paragraphs.append(paragraph["context"])
            questions.extend((qa["question"], pid) for qa in paragraph["qas"])
    return paragraphs, questions


def fts_terms(text: str, trigram: bool) -> str:
    """OR query of the raw words, quoted so FTS5 syntax characters are literal."""
    words = [w for w in "".join(c if c.isalnum() else " " for c in text).split()]
    if trigram:
        words = [w for w in words if len(w) >= 3]  # trigram can't match shorter terms
    return " OR ".join('"' + w.replace('"', '""') + '"' for w in dict.fromkeys(words))


def score(ranked_lists, gold):
    hits = {1: 0, 5: 0, 10: 0}
    mrr = 0.0
    for ranked, pid in zip(ranked_lists, gold):
        if pid in ranked:
            rank = ranked.index(pid) + 1
            mrr += 1 / rank
            for k in hits:
                hits[k] += rank <= k
    n = len(gold)
    return {f"R@{k}": round(v / n, 3) for k, v in hits.items()} | {"MRR@10": round(mrr / n, 3)}


def run_raw(paragraphs, questions, tokenizer_spec):
    conn = sqlite3.connect(":memory:")
    conn.execute(f"CREATE VIRTUAL TABLE p USING fts5(body, tokenize = '{tokenizer_spec}')")
    conn.executemany("INSERT INTO p(rowid, body) VALUES (?, ?)", enumerate(paragraphs))
    trigram = tokenizer_spec.startswith("trigram")
    ranked, started = [], time.perf_counter()
    for question, _ in questions:
        query = fts_terms(question, trigram)
        rows = conn.execute(
            "SELECT rowid FROM p WHERE p MATCH ? ORDER BY bm25(p) LIMIT 10", (query,)
        ).fetchall() if query else []
        ranked.append([r[0] for r in rows])
    ms = (time.perf_counter() - started) * 1000 / len(questions)
    return ranked, ms


def run_morphemes(paragraphs, questions):
    """Uses the package's own index code path (minus file parsing)."""
    tokenizer = KoreanTokenizer()
    with tempfile.TemporaryDirectory() as tmp:
        index = DocumentIndex(os.path.join(tmp, "bench.sqlite3"), tokenizer)
        lexemes = index._lexemes(paragraphs)
        with index.conn:
            index.conn.executemany(
                "INSERT INTO chunks_fts(rowid, title, body) VALUES (?, '', ?)", enumerate(lexemes)
            )
        ranked, started = [], time.perf_counter()
        for question, _ in questions:
            terms = tokenizer.tokenize(question)
            rows = index.conn.execute(
                "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts, 2.0, 1.0) LIMIT 10",
                (_fts_query(terms, match_all=False),),
            ).fetchall() if terms else []
            ranked.append([r[0] for r in rows])
        ms = (time.perf_counter() - started) * 1000 / len(questions)
        index.close()
    return ranked, ms


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True)
    args = parser.parse_args()
    paragraphs, questions = load(args.data)
    gold = [pid for _, pid in questions]
    print(f"{len(paragraphs)} paragraphs, {len(questions)} questions, SQLite {sqlite3.sqlite_version}\n")
    print("| Method | R@1 | R@5 | R@10 | MRR@10 | ms/query (incl. query analysis) |")
    print("|---|---|---|---|---|---|")
    for name, spec in [("FTS5 unicode61 (default)", "unicode61"), ("FTS5 trigram", "trigram")]:
        ranked, ms = run_raw(paragraphs, questions, spec)
        m = score(ranked, gold)
        print(f"| {name} | {m['R@1']} | {m['R@5']} | {m['R@10']} | {m['MRR@10']} | {ms:.2f} |")
    ranked, ms = run_morphemes(paragraphs, questions)
    m = score(ranked, gold)
    print(f"| korean-docs-mcp (morphemes) | {m['R@1']} | {m['R@5']} | {m['R@10']} | {m['MRR@10']} | {ms:.2f} |")


if __name__ == "__main__":
    main()
