"""Hybrid search with a deterministic stand-in for the embedding model."""

from pathlib import Path

import numpy as np
import pytest

from korean_docs_mcp.embeddings import rrf
from korean_docs_mcp.index import DocumentIndex

# Words that mean the same thing share an axis, so the "model" matches
# paraphrases that share no word with the query.
CONCEPTS = {
    "주거": 0, "월세": 0, "집값": 0, "주거비": 0,
    "청년": 1, "젊은": 1,
    "버섯": 2, "배지": 2,
    "선거": 3, "수사": 3,
}


class FakeEmbedder:
    def __init__(self, name="fake-1"):
        self.name = name
        self.calls = 0

    def _vector(self, text):
        v = np.full(len(set(CONCEPTS.values())), 0.01, dtype=np.float32)
        for word, axis in CONCEPTS.items():
            if word in text:
                v[axis] += 1.0
        return v / np.linalg.norm(v)

    def embed_documents(self, texts):
        self.calls += 1
        return np.stack([self._vector(t) for t in texts])

    def embed_query(self, text):
        return self._vector(text)


@pytest.fixture
def folder(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "housing.md").write_text("# 청년 월세 지원\n\n청년에게 월세를 매달 20만 원까지 지원한다.\n", encoding="utf-8")
    (docs / "mushroom.md").write_text("# 버섯 배지\n\n사과 가지를 버섯 배지 원료로 쓴다.\n", encoding="utf-8")
    (docs / "election.md").write_text("# 선거 수사\n\n지방선거 수사를 마무리했다.\n", encoding="utf-8")
    return docs


def names(hits):
    return [Path(h.path).name for h in hits]


def test_rrf_orders_by_fused_rank():
    fused = rrf([[1, 2, 3], [3, 1]])
    assert [item for item, _ in fused] == [1, 3, 2]


def test_vector_search_finds_paraphrases(tmp_path, folder):
    index = DocumentIndex(tmp_path / "i.sqlite3", embedder=FakeEmbedder())
    index.index_folder(folder)
    # No shared word with the documents: keyword search finds nothing.
    assert index.search("젊은 사람 집값 부담", mode="keyword") == []
    assert names(index.search("젊은 사람 집값 부담", mode="vector"))[0] == "housing.md"
    hybrid = index.search("젊은 사람 집값 부담")
    assert names(hybrid)[0] == "housing.md"
    assert hybrid[0].vector_rank == 1 and hybrid[0].keyword_rank is None


def test_hybrid_keeps_keyword_matches_on_top(tmp_path, folder):
    index = DocumentIndex(tmp_path / "i.sqlite3", embedder=FakeEmbedder())
    index.index_folder(folder)
    top = index.search("버섯 배지 원료")[0]
    assert names([top]) == ["mushroom.md"]
    assert top.keyword_rank == 1 and top.vector_rank == 1


def test_vector_search_respects_folder_filter(tmp_path, folder):
    other = tmp_path / "other"
    other.mkdir()
    (other / "rent.md").write_text("주거비 지원 안내", encoding="utf-8")
    index = DocumentIndex(tmp_path / "i.sqlite3", embedder=FakeEmbedder())
    index.index_folder(folder)
    index.index_folder(other)
    assert names(index.search("집값", mode="vector", path_prefix=str(other))) == ["rent.md"]


def test_turning_embeddings_on_embeds_existing_chunks(tmp_path, folder):
    db = tmp_path / "i.sqlite3"
    plain = DocumentIndex(db)
    plain.index_folder(folder)
    with pytest.raises(ValueError):
        plain.search("집값", mode="vector")
    plain.close()

    embedder = FakeEmbedder()
    index = DocumentIndex(db, embedder=embedder)
    report = index.index_folder(folder)
    assert report.unchanged == 3  # documents are not re-parsed...
    assert embedder.calls >= 1  # ...but their chunks get vectors
    assert names(index.search("집값", mode="vector"))[0] == "housing.md"


def test_changing_the_model_recomputes_vectors(tmp_path, folder):
    db = tmp_path / "i.sqlite3"
    first = DocumentIndex(db, embedder=FakeEmbedder("fake-1"))
    first.index_folder(folder)
    first.close()
    second_model = FakeEmbedder("fake-2")
    second = DocumentIndex(db, embedder=second_model)
    assert second.conn.execute("SELECT COUNT(*) FROM chunk_vectors").fetchone()[0] == 0
    second.index_folder(folder)
    assert second.conn.execute("SELECT COUNT(*) FROM chunk_vectors").fetchone()[0] > 0


def test_deleting_a_document_drops_its_vectors(tmp_path, folder):
    index = DocumentIndex(tmp_path / "i.sqlite3", embedder=FakeEmbedder())
    index.index_folder(folder)
    before = index.conn.execute("SELECT COUNT(*) FROM chunk_vectors").fetchone()[0]
    (folder / "housing.md").unlink()
    index.index_folder(folder)
    after = index.conn.execute("SELECT COUNT(*) FROM chunk_vectors").fetchone()[0]
    assert after < before
    assert "housing.md" not in names(index.search("집값", mode="vector"))


def test_reserve_fusion_keeps_keyword_order_and_reserves_a_quarter():
    from korean_docs_mcp.index import reserve_fusion

    keyword = list(range(1, 11))
    vector = [99, 3, 98, 1]
    out = reserve_fusion(keyword, vector, 8)
    assert out[:6] == [1, 2, 3, 4, 5, 6]  # keyword order untouched
    assert out[6:] == [99, 98]  # vector hits the keyword side missed
    # Too few keyword hits: vectors fill the rest.
    assert reserve_fusion([5], [7, 5, 8], 4) == [5, 7, 8]
    # No vector hits: plain keyword ranking.
    assert reserve_fusion(keyword, [], 8) == keyword[:8]
    # Vector side adds nothing new: keyword hits refill the reserved slots.
    assert reserve_fusion(keyword, [1, 2], 8) == keyword[:8]
