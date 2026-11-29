"""Bounded brute-force embedding scan; the small-corpus oracle, not large-scale ANN."""

from __future__ import annotations

from dataclasses import dataclass, field

from .hash import cosine_similarity


@dataclass(frozen=True)
class SearchOutcome:
    """Explicit admission outcome; a truncated prefix is never ordinary top-k."""

    hits: tuple[tuple[str, float], ...]
    admitted: int
    complete: bool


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
    ) -> SearchOutcome:
        """Score an explicitly admitted prefix; report whether admission was whole-corpus."""
        if type(top_k) is not int or top_k < 1:
            raise ValueError("top_k must be a positive integer")
        if len(query) != self.dimension:
            raise ValueError("query dimension mismatch")
        if budget is None:
            admitted = len(self._ids)
        else:
            if type(budget) is not int or budget < 0:
                raise ValueError("budget must be a nonnegative integer")
            admitted = min(len(self._ids), budget)
        scored = [
            (self._ids[i], cosine_similarity(query, self._vectors[i])) for i in range(admitted)
        ]
        scored.sort(key=lambda item: (-item[1], item[0]))
        return SearchOutcome(
            hits=tuple(scored[:top_k]), admitted=admitted, complete=admitted == len(self._ids)
        )
