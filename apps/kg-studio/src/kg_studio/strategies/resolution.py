"""Review-only entity resolution strategies for the studio preview.

These are *visual analysis* groupings, not canonical identity decisions. The
library's resolution layer decides merges through qualified mentions and
reviewed pointer moves; the studio simply shows what a chosen name-similarity
strategy would cluster so the difference is observable. No merge here is
persisted, approved or reused as identity.
"""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable
from typing import Any

from ..fields import field

ResolutionFn = Callable[[list[dict[str, Any]], dict[str, Any]], "ResolutionResult"]


class ResolutionResult:
    """Clusters plus the audit trail of why each cluster formed."""

    __slots__ = ("clusters", "stats", "warnings")

    def __init__(self) -> None:
        self.clusters: list[dict[str, Any]] = []
        self.stats: dict[str, Any] = {}
        self.warnings: list[str] = []


_NONE_FIELDS: list[dict[str, Any]] = []

_NORMALIZED_FIELDS = [
    field(
        "strip_punctuation",
        "Ignore punctuation",
        "boolean",
        True,
        help="Remove punctuation before comparing names.",
    ),
    field(
        "fold_accents",
        "Fold accents",
        "boolean",
        True,
        help="Normalise Unicode so café and cafe compare equal.",
    ),
    field(
        "squash_whitespace",
        "Collapse whitespace",
        "boolean",
        True,
        help="Treat repeated spaces and line breaks as one space.",
    ),
]

_FUZZY_FIELDS = [
    field(
        "threshold",
        "Similarity threshold",
        "slider",
        0.86,
        min=0.5,
        max=1.0,
        step=0.01,
        help="Higher values merge less aggressively.",
    ),
    field(
        "strip_punctuation",
        "Ignore punctuation",
        "boolean",
        True,
    ),
    field(
        "fold_accents",
        "Fold accents",
        "boolean",
        True,
    ),
]

_TFIDF_FIELDS = [
    field(
        "threshold",
        "Cosine threshold",
        "slider",
        0.55,
        min=0.1,
        max=0.95,
        step=0.01,
        help="Minimum character n-gram cosine to share a cluster.",
    ),
    field(
        "ngram_size",
        "Character n-gram size",
        "slider",
        3,
        min=2,
        max=5,
        step=1,
        integer=True,
    ),
    field(
        "use_idf",
        "Weight rare n-grams",
        "boolean",
        True,
        help="Down-weight n-grams that appear in many names.",
    ),
    field(
        "strip_punctuation",
        "Ignore punctuation",
        "boolean",
        True,
    ),
    field(
        "fold_accents",
        "Fold accents",
        "boolean",
        True,
    ),
]

_WORD_RE = re.compile(r"[a-z0-9]+")


def descriptors() -> list[dict[str, Any]]:
    return [
        {
            "id": "none",
            "name": "No resolution",
            "kind": "resolution",
            "status": "ready",
            "summary": "Every distinct extracted mention group stays separate.",
            "details": [
                "Useful for spotting duplicates a strategy would have merged.",
                "Identity is exactly the extractor's (class, surface) grouping.",
            ],
            "fields": _NONE_FIELDS,
            "capabilities": {"merges": False, "explainable": True},
            "tag": "baseline",
        },
        {
            "id": "exact",
            "name": "Exact surface",
            "kind": "resolution",
            "status": "ready",
            "summary": "Merge only identical, case-sensitive surfaces in a class.",
            "details": [
                "The safest option: no spelling variants are combined.",
                "Class boundaries are always preserved by every strategy.",
            ],
            "fields": _NONE_FIELDS,
            "capabilities": {"merges": True, "explainable": True},
            "tag": "conservative",
        },
        {
            "id": "normalized",
            "name": "Normalised surface",
            "kind": "resolution",
            "status": "ready",
            "summary": "Merge case, spacing, punctuation and accent variants.",
            "details": [
                "Applies Unicode NFKC folding and optional punctuation stripping.",
                "Good default for prose where casing drifts mid-sentence.",
            ],
            "fields": _NORMALIZED_FIELDS,
            "capabilities": {"merges": True, "explainable": True},
            "tag": "recommended",
        },
        {
            "id": "fuzzy",
            "name": "Fuzzy string match",
            "kind": "resolution",
            "status": "ready",
            "summary": "Greedy clustering by edit similarity and token overlap.",
            "details": [
                "Compares each candidate with current cluster representatives.",
                "Useful for typos and abbreviations; threshold controls recall.",
            ],
            "fields": _FUZZY_FIELDS,
            "capabilities": {"merges": True, "explainable": True},
            "tag": "heuristic",
        },
        {
            "id": "tfidf",
            "name": "TF-IDF n-gram sketch",
            "kind": "resolution",
            "status": "ready",
            "summary": "Cluster names by character n-gram cosine similarity.",
            "details": [
                "Builds a per-run TF-IDF vector over character n-grams.",
                "Handles word reordering and shared morphology without a model.",
            ],
            "fields": _TFIDF_FIELDS,
            "capabilities": {"merges": True, "explainable": True},
            "tag": "vector",
        },
    ]


def _stable(prefix: str, *parts: str) -> str:
    digest = hashlib.blake2s("\x1f".join(parts).encode("utf-8"), digest_size=8).hexdigest()
    return f"{prefix}-{digest}"


def _normalized(name: str, config: dict[str, Any]) -> str:
    text = name.strip()
    if config.get("fold_accents", True):
        text = unicodedata.normalize("NFKD", text)
        text = "".join(char for char in text if not unicodedata.combining(char))
    if config.get("strip_punctuation", True):
        text = re.sub(r"[^0-9A-Za-z\s]", " ", text)
    if config.get("squash_whitespace", True):
        text = " ".join(text.split())
    return text.casefold()


def _tokens(normalized: str) -> set[str]:
    return set(_WORD_RE.findall(normalized))


def _token_overlap(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _sequence_ratio(left: str, right: str) -> float:
    from difflib import SequenceMatcher

    if not left or not right:
        return 0.0
    return SequenceMatcher(None, left, right).ratio()


def _ngrams(name: str, size: int) -> Counter[str]:
    padded = f" {name} "
    if len(padded) <= size:
        return Counter({padded: 1})
    return Counter(padded[index : index + size] for index in range(len(padded) - size + 1))


def _build_clusters(
    entities: list[dict[str, Any]],
    *,
    key_fn: Callable[[dict[str, Any]], str],
    similarity: Callable[[dict[str, Any], dict[str, Any]], float | None],
    threshold: float,
    reason: Callable[[dict[str, Any], dict[str, Any], float | None], str],
) -> list[dict[str, Any]]:
    """Greedy, deterministic clustering inside each class.

    Representatives are chosen in sorted order so the same input and config
    always produce the same clusters. A candidate joins the first cluster whose
    representative clears the threshold; otherwise it starts a new cluster.
    """

    by_class: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for entity in entities:
        by_class[entity["class_id"]].append(entity)
    clusters: list[dict[str, Any]] = []
    for class_id in sorted(by_class):
        members = sorted(by_class[class_id], key=lambda item: (item["name"].casefold(), item["id"]))
        local: list[dict[str, Any]] = []
        for entity in members:
            key = key_fn(entity)
            placed = False
            for cluster in local:
                if cluster["_key"] == key:
                    similarity_score: float | None = 1.0
                else:
                    similarity_score = similarity(cluster["_representative"], entity)
                if similarity_score is None or similarity_score < threshold:
                    continue
                cluster["members"].append(entity)
                cluster["_scores"].append(round(similarity_score, 3))
                cluster["_reasons"].append(
                    reason(cluster["_representative"], entity, similarity_score)
                )
                placed = True
                break
            if not placed:
                local.append(
                    {
                        "class_id": class_id,
                        "members": [entity],
                        "_key": key,
                        "_representative": entity,
                        "_scores": [1.0],
                        "_reasons": ["first occurrence"],
                    }
                )
        clusters.extend(local)
    return clusters


def _finalize(
    clusters: list[dict[str, Any]],
    entities: list[dict[str, Any]],
    *,
    strategy: str,
    config: dict[str, Any],
) -> ResolutionResult:
    result = ResolutionResult()
    total_members = 0
    for cluster in clusters:
        members: list[dict[str, Any]] = cluster["members"]
        total_members += len(members)
        aliases = sorted({member["name"] for member in members})
        mentions: list[dict[str, Any]] = []
        for member in members:
            mentions.extend(member.get("mentions", []))
        mentions.sort(key=lambda item: (item["char_start"], item["char_end"], item["id"]))
        confidence = max((float(member.get("confidence", 0.0)) for member in members), default=0.0)
        member_ids = sorted(member["id"] for member in members)
        result.clusters.append(
            {
                "id": _stable("res", strategy, cluster["class_id"], *member_ids),
                "name": cluster["_representative"]["name"],
                "class_id": cluster["class_id"],
                "aliases": aliases,
                "member_ids": member_ids,
                "mentions": mentions,
                "confidence": round(confidence, 3),
                "strategy": strategy,
                "merge_reasons": cluster["_reasons"],
            }
        )
    result.clusters.sort(key=lambda item: (item["class_id"], item["name"].casefold(), item["id"]))
    result.stats = {
        "strategy": strategy,
        "input_entities": len(entities),
        "output_entities": len(result.clusters),
        "merged_entities": len(entities) - len(result.clusters),
        "multi_member_clusters": sum(1 for item in result.clusters if len(item["member_ids"]) > 1),
        "config": config,
    }
    if not entities:
        result.warnings.append("no extracted entities to resolve")
    return result


# -- strategies --------------------------------------------------------------


def _resolve_none(entities: list[dict[str, Any]], config: dict[str, Any]) -> ResolutionResult:
    clusters = [
        {
            "class_id": entity["class_id"],
            "members": [entity],
            "_key": entity["id"],
            "_representative": entity,
            "_scores": [1.0],
            "_reasons": ["no resolution"],
        }
        for entity in entities
    ]
    return _finalize(clusters, entities, strategy="none", config=config)


def _resolve_exact(entities: list[dict[str, Any]], config: dict[str, Any]) -> ResolutionResult:
    clusters = _build_clusters(
        entities,
        key_fn=lambda entity: entity["name"],
        similarity=lambda left, right: 1.0 if left["name"] == right["name"] else 0.0,
        threshold=1.0,
        reason=lambda _left, _right, _score: "identical surface",
    )
    return _finalize(clusters, entities, strategy="exact", config=config)


def _resolve_normalized(entities: list[dict[str, Any]], config: dict[str, Any]) -> ResolutionResult:
    def key(entity: dict[str, Any]) -> str:
        return _normalized(entity["name"], config)

    clusters = _build_clusters(
        entities,
        key_fn=key,
        similarity=lambda left, right: 1.0
        if _normalized(left["name"], config) == _normalized(right["name"], config)
        else 0.0,
        threshold=1.0,
        reason=lambda left, right, _score: (
            f"normalised match: {_normalized(left['name'], config)!r}"
        ),
    )
    return _finalize(clusters, entities, strategy="normalized", config=config)


def _resolve_fuzzy(entities: list[dict[str, Any]], config: dict[str, Any]) -> ResolutionResult:
    threshold = float(config.get("threshold", 0.86))

    def score(left: dict[str, Any], right: dict[str, Any]) -> float:
        left_name = _normalized(left["name"], config)
        right_name = _normalized(right["name"], config)
        if not left_name or not right_name:
            return 0.0
        ratio = _sequence_ratio(left_name, right_name)
        overlap = _token_overlap(_tokens(left_name), _tokens(right_name))
        return max(ratio, overlap)

    clusters = _build_clusters(
        entities,
        key_fn=lambda entity: _normalized(entity["name"], config),
        similarity=score,
        threshold=threshold,
        reason=lambda left, right, value: (
            f"fuzzy {value:.2f}: {left['name']!r} ~ {right['name']!r}"
        ),
    )
    return _finalize(clusters, entities, strategy="fuzzy", config=config)


def _resolve_tfidf(entities: list[dict[str, Any]], config: dict[str, Any]) -> ResolutionResult:
    threshold = float(config.get("threshold", 0.55))
    size = int(config.get("ngram_size", 3))
    use_idf = bool(config.get("use_idf", True))
    documents = {
        entity["id"]: _ngrams(_normalized(entity["name"], config), max(2, size))
        for entity in entities
    }
    document_count = max(1, len(documents))
    frequency: Counter[str] = Counter()
    for grams in documents.values():
        frequency.update(grams.keys())
    idf = {
        gram: (math.log((1 + document_count) / (1 + count)) + 1.0 if use_idf else 1.0)
        for gram, count in frequency.items()
    }

    vectors: dict[str, dict[str, float]] = {}
    for entity_id, grams in documents.items():
        weights = {gram: count * idf[gram] for gram, count in grams.items()}
        norm = math.sqrt(sum(value * value for value in weights.values())) or 1.0
        vectors[entity_id] = {gram: value / norm for gram, value in weights.items()}

    def cosine(left: dict[str, Any], right: dict[str, Any]) -> float:
        left_vector = vectors[left["id"]]
        right_vector = vectors[right["id"]]
        if len(left_vector) > len(right_vector):
            left_vector, right_vector = right_vector, left_vector
        return sum(weight * right_vector.get(gram, 0.0) for gram, weight in left_vector.items())

    clusters = _build_clusters(
        entities,
        key_fn=lambda entity: _normalized(entity["name"], config),
        similarity=cosine,
        threshold=threshold,
        reason=lambda left, right, value: (
            f"n-gram cosine {value:.2f}: {left['name']!r} ~ {right['name']!r}"
        ),
    )
    return _finalize(clusters, entities, strategy="tfidf", config=config)


_STRATEGIES: dict[str, ResolutionFn] = {
    "none": _resolve_none,
    "exact": _resolve_exact,
    "normalized": _resolve_normalized,
    "fuzzy": _resolve_fuzzy,
    "tfidf": _resolve_tfidf,
}

DEFAULT_RESOLUTION = "normalized"


def fields_for(strategy_id: str) -> list[dict[str, Any]]:
    for descriptor in descriptors():
        if descriptor["id"] == strategy_id:
            return list(descriptor["fields"])
    raise ValueError(f"unknown resolution strategy {strategy_id!r}")


def resolve(
    strategy_id: str,
    entities: list[dict[str, Any]],
    config: dict[str, Any],
) -> ResolutionResult:
    try:
        strategy = _STRATEGIES[strategy_id]
    except KeyError as exc:
        raise ValueError(f"unknown resolution strategy {strategy_id!r}") from exc
    return strategy(entities, config)


__all__ = [
    "DEFAULT_RESOLUTION",
    "ResolutionResult",
    "descriptors",
    "fields_for",
    "resolve",
]
