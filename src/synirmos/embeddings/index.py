"""Bounded brute-force embedding scan; the small-corpus oracle, not large-scale ANN."""

from __future__ import annotations

from dataclasses import dataclass, field

from .hash import cosine_similarity


@dataclass
class BruteForceEmbeddingIndex:
    dimension: int
    model_id: str = "hash-v1"
    _ids: list[str] = field(default_factory=list)
    _vectors: list[tuple[float, ...]] = field(default_factory=list)

    def add(self, chunk_id: str, vector: tuple[float, ...]) -> None:
        if len(vector) != self.dimension:
            raise ValueError("embedding dimension mismatch")
        if chunk_id in self._ids:
            raise ValueError(f"duplicate chunk {chunk_id!r} in index")
        self._ids.append(chunk_id)
        self._vectors.append(tuple(vector))

    def search(
        self, query: tuple[float, ...], *, top_k: int, budget: int | None = None
    ) -> list[tuple[str, float]]:
        if top_k < 1:
            raise ValueError("top_k must be positive")
        if len(query) != self.dimension:
            raise ValueError("query dimension mismatch")
        limit = len(self._ids) if budget is None else min(len(self._ids), budget)
        if budget is not None and budget < 0:
            raise ValueError("budget must be nonnegative")
        scored = [(self._ids[i], cosine_similarity(query, self._vectors[i])) for i in range(limit)]
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored[:top_k]
