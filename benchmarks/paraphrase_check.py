"""A small check of questions worded differently from the documents.

KorQuAD questions share most of their words with the answer paragraph, so it
cannot show what an embedding model adds. These twelve questions were written
by hand for 50 government press releases (HWP/HWPX from korea.kr, collected by
hwp-parser-bench) and avoid the documents' own key terms where possible. It
is an illustration, not a benchmark: the set is small and written by one
person.

    python benchmarks/paraphrase_check.py --folder corpus/public/files --embeddings e5-large
"""

from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

from korean_docs_mcp.embeddings import FastEmbedEmbedder
from korean_docs_mcp.index import DocumentIndex

# (question, a phrase from the title of the document that answers it)
QUESTIONS = [
    ("쌀 농사 소득 보장 상품 언제부터 들 수 있나", "농업수입안정보험"),
    ("유전자를 바꾼 식품을 모두 알리도록 하는 제도 시작일", "GMO 완전표시제"),
    ("무술 특기로 뽑힌 마약 단속 요원", "마약수사관"),
    ("병원에 간 적 없는 영유아 전수 점검 결과", "6세 이하 아동"),
    ("나들이철 흑염소와 오리 산지 허위 표기 단속", "원산지 표시"),
    ("실험용 동물 처우를 개선할 인력 교육", "실험동물 복지"),
    ("과수 가지치기 부산물을 버섯 키우는 데 재활용", "버섯 배지"),
    ("날씨 변화가 은행에 주는 위험에 함께 대응", "기후리스크"),
    ("방송국 면허 갱신 제도가 어떻게 달라지나", "재허가"),
    ("세종 행정도시 건설 내년 나랏돈 규모", "행복청"),
    ("동남아 나라에 재활 치료 기술을 전해 준 사업", "캄보디아"),
    ("외국인 노동자를 착취하는 알선업자를 막는 협의체", "브로커"),
]


def doc_rank(hits, needle):
    seen = []
    for hit in hits:
        if hit.title not in seen:
            seen.append(hit.title)
    for rank, title in enumerate(seen, start=1):
        if needle in title:
            return rank
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--folder", required=True)
    parser.add_argument("--embeddings", default="minilm")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        index = DocumentIndex(Path(tmp) / "p.sqlite3", embedder=FastEmbedEmbedder(args.embeddings))
        index.index_folder(Path(args.folder))
        rows = []
        for question, needle in QUESTIONS:
            ranks = {mode: doc_rank(index.search(question, k=8, mode=mode), needle)
                     for mode in ("keyword", "vector", "hybrid")}
            rows.append((question, ranks))
        index.close()
    print(f"model: {index.embedder.name}\n")
    print("| Question | keyword | vector | hybrid |")
    print("|---|---|---|---|")
    for question, ranks in rows:
        cells = [str(ranks[m]) if ranks[m] else "-" for m in ("keyword", "vector", "hybrid")]
        print(f"| {question} | " + " | ".join(cells) + " |")
    for mode in ("keyword", "vector", "hybrid"):
        found = [r[mode] for _, r in rows]
        top1 = sum(1 for r in found if r == 1)
        top8 = sum(1 for r in found if r)
        print(f"\n{mode}: document ranked first {top1}/{len(rows)}, in the 8 hits {top8}/{len(rows)}", end="")
    print()


if __name__ == "__main__":
    main()
