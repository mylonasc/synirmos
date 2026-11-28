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
    if len(a) != len(b):
        raise ValueError("embedding dimensions must match")
    return sum(x * y for x, y in zip(a, b, strict=True))
