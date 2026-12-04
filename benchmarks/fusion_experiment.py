"""Compare ways of combining morpheme BM25 with an embedding model on KorQuAD 1.0 dev.

Each question's keyword ranking and vector ranking (top 50 each) are computed
once; the fusion variants are then scored from those lists.

    python benchmarks/fusion_experiment.py --data KorQuAD_v1.0_dev.json --embeddings e5-large
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(__file__))

from korquad import load, score  # noqa: E402

from kohybrid import KoreanTokenizer  # noqa: E402

from korean_docs_mcp.embeddings import FastEmbedEmbedder, rrf, to_blob  # noqa: E402
from korean_docs_mcp.index import DocumentIndex  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True)
    parser.add_argument("--embeddings", required=True)
    args = parser.parse_args()
    paragraphs, questions = load(args.data)
    gold = [pid for _, pid in questions]
    embedder = FastEmbedEmbedder(args.embeddings)
    with tempfile.TemporaryDirectory() as tmp:
        index = DocumentIndex(os.path.join(tmp, "x.sqlite3"), KoreanTokenizer(), embedder=embedder)
        started = time.perf_counter()
        vectors = embedder.embed_documents(paragraphs)
        embed_s = time.perf_counter() - started
        lexemes = index._lexemes(paragraphs)
        with index.conn:
            index.conn.execute(
                "INSERT INTO documents VALUES (1, '/b', '', 0, 0, '', 0, '', 0)"
            )
            index.conn.executemany(
                "INSERT INTO chunks VALUES (?, 1, ?, NULL, 0, ?)", [(i, i, t) for i, t in enumerate(paragraphs)]
            )
            index.conn.executemany("INSERT INTO chunks_fts(rowid, title, body) VALUES (?, '', ?)", enumerate(lexemes))
            index.conn.executemany(
                "INSERT INTO chunk_vectors VALUES (?, ?)", [(i, to_blob(v)) for i, v in enumerate(vectors)]
            )
        kw, vec = [], []
        started = time.perf_counter()
        for question, _ in questions:
            kw.append([cid for cid, _ in index._keyword_ranking(index.tokenizer.tokenize(question), 50, None, False)])
            vec.append([cid for cid, _ in index._vector_ranking(question, 50, None)])
        query_ms = (time.perf_counter() - started) * 1000 / len(questions)
        index.close()

    variants = {
        "keyword only": [k[:10] for k in kw],
        "vector only": [v[:10] for v in vec],
    }
    for w in (1.0, 0.5, 0.3, 0.2, 0.1):
        variants[f"RRF vector weight {w}"] = [
            [i for i, _ in rrf([k, v], weights=(1.0, w))][:10] for k, v in zip(kw, vec)
        ]
    # Vectors only fill in when the keyword side runs out of hits.
    variants["keyword, vector fills gaps"] = [
        (k + [i for i in v if i not in k])[:10] for k, v in zip(kw, vec)
    ]
    # What the server does: keyword ranking kept, last quarter of the slots
    # for semantic matches the keyword side missed.
    from korean_docs_mcp.index import reserve_fusion

    variants["keyword + reserved vector slots (server default)"] = [
        reserve_fusion(k, v, 10) for k, v in zip(kw, vec)
    ]
    print(f"model {embedder.name}: embedding {len(paragraphs)} paragraphs {embed_s:.1f} s, "
          f"{query_ms:.1f} ms/query for both rankings\n")
    print("| Variant | R@1 | R@5 | R@10 | MRR@10 |")
    print("|---|---|---|---|---|")
    for name, ranked in variants.items():
        m = score(ranked, gold)
        print(f"| {name} | {m['R@1']} | {m['R@5']} | {m['R@10']} | {m['MRR@10']} |")


if __name__ == "__main__":
    main()
