"""Hash embedding fake: stable, normalized, no model or network."""

from __future__ import annotations

import hashlib
import math


def hash_embedding(text: str, *, dimension: int = 32) -> tuple[float, ...]:
    if dimension < 1:
        raise ValueError("embedding dimension must be positive")
    values = []
    counter = 0
    while len(values) < dimension:
        digest = hashlib.sha256(f"{text}\x00{counter}".encode()).digest()
        values.extend(b / 255.0 for b in digest)
        counter += 1
    vector = tuple(values[:dimension])
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0:
        return vector
    return tuple(v / norm for v in vector)


def cosine_similarity(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    """True cosine similarity; zero vectors and mismatches fail explicitly."""
    if len(a) != len(b):
        raise ValueError("embedding dimensions must match")
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0 or norm_b == 0:
        raise ValueError("cosine similarity is undefined for zero vectors")
    return sum(x * y for x, y in zip(a, b, strict=True)) / (norm_a * norm_b)


class HashEmbeddings:
    """Deterministic, offline EmbeddingModel backed by SHA-256 hash vectors."""

    provider = "synirmos.hash"
    model = "sha256-hash"
    model_revision = "1"

    def __init__(self, *, dimension: int = 32) -> None:
        if type(dimension) is not int or dimension < 1:
            raise ValueError("dimension must be a positive integer")
        self.dimension = dimension

    def embed_documents(self, texts: list[str], /) -> list[list[float]]:
        return [list(hash_embedding(text, dimension=self.dimension)) for text in texts]

    def embed_query(self, text: str, /) -> list[float]:
        return list(hash_embedding(text, dimension=self.dimension))
