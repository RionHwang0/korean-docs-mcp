"""Optional dense embeddings for hybrid search.

Off by default. Install with ``pip install 'korean-docs-mcp[embeddings]'`` and
start the server with ``--embeddings`` (or ``KOREAN_DOCS_EMBEDDINGS=1``). The
model runs locally through fastembed (ONNX Runtime, no PyTorch) and is
downloaded once on first use.
"""

from __future__ import annotations

from typing import List, Protocol, Sequence

import numpy as np

DEFAULT_MODEL = "intfloat/multilingual-e5-large"

# Short names accepted by --embeddings.
MODEL_ALIASES = {
    "e5-large": DEFAULT_MODEL,
    "minilm": "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
    "mpnet": "sentence-transformers/paraphrase-multilingual-mpnet-base-v2",
}


class Embedder(Protocol):
    name: str

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray: ...

    def embed_query(self, text: str) -> np.ndarray: ...


def _normalize(matrix: np.ndarray) -> np.ndarray:
    matrix = np.asarray(matrix, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=-1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


class FastEmbedEmbedder:
    """Local multilingual sentence embeddings through fastembed."""

    def __init__(self, model: str = DEFAULT_MODEL, batch_size: int = 32) -> None:
        try:
            from fastembed import TextEmbedding
        except ImportError as exc:  # pragma: no cover - depends on the extra
            raise RuntimeError(
                "Embeddings need the optional dependency: pip install 'korean-docs-mcp[embeddings]'"
            ) from exc
        self.name = MODEL_ALIASES.get(model, model)
        self._model = TextEmbedding(model_name=self.name)
        self._batch_size = batch_size
        # E5 models are trained with these prefixes.
        self._e5 = "e5" in self.name.lower()

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        inputs: List[str] = [f"passage: {t}" if self._e5 else t for t in texts]
        return _normalize(np.stack(list(self._model.embed(inputs, batch_size=self._batch_size))))

    def embed_query(self, text: str) -> np.ndarray:
        query = f"query: {text}" if self._e5 else text
        return _normalize(np.stack(list(self._model.query_embed(query)))[0])


def to_blob(vector: np.ndarray) -> bytes:
    return np.asarray(vector, dtype=np.float32).tobytes()


def from_blobs(blobs: Sequence[bytes], dim: int) -> np.ndarray:
    if not blobs:
        return np.zeros((0, dim), dtype=np.float32)
    return np.frombuffer(b"".join(blobs), dtype=np.float32).reshape(len(blobs), dim)


def rrf(rankings: Sequence[Sequence[int]], k: int = 60, weights: Sequence[float] = ()) -> List[tuple]:
    """Weighted reciprocal rank fusion of id lists; returns (id, score) best first."""
    scores: dict = {}
    for index, ranking in enumerate(rankings):
        weight = weights[index] if index < len(weights) else 1.0
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + weight / (k + rank)
    return sorted(scores.items(), key=lambda pair: pair[1], reverse=True)
