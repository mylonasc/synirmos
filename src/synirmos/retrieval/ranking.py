"""Relevance scoring, graph-corroboration ranking, and term humanization for retrieval."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from ..core.graph import EntityRecord, RelationshipRecord

__all__ = [
    "build_ranked_results",
    "humanize_term",
    "normalize_channel_score",
    "token_overlap_score",
]

_CAMEL_BOUNDARY = re.compile(r"([a-z0-9])([A-Z])")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_KIND_PRIORITY = {"relation": 0, "chunk": 1, "entity": 2, "derived": 3}
_RRF_MAX = 2.0 / 61.0  # k=60 reciprocal-rank fusion ceiling for 2 legs at rank 1


def humanize_term(term: str) -> str:
    """Convert an ontology IRI, CURIE, or snake/camel identifier into readable words.

    Args:
        term: Raw identifier such as ``onto:works_for`` or
            ``https://example.org/onto#ValidatedIn``.

    Returns:
        Lowercase space-separated words suitable for BM25, embeddings, and display.
    """
    local = term.strip()
    for sep in ("#", "/", ":"):
        if sep in local:
            local = local.rsplit(sep, 1)[-1]
    spaced = _CAMEL_BOUNDARY.sub(r"\1 \2", local).replace("_", " ").replace("-", " ")
    return " ".join(spaced.split()).lower()


def normalize_channel_score(raw_score: float, *, mode: str) -> float:
    """Normalize a backend channel score into ``[0.0, 1.0]`` for cross-channel ranking."""
    value = float(raw_score)
    if mode in ("vector", "reference"):
        return max(0.0, min(1.0, value))
    if mode == "hybrid":
        return max(0.0, min(1.0, value / _RRF_MAX))
    positive = max(0.0, value)
    return positive / (positive + 2.0)


def token_overlap_score(query_text: str, text: str) -> float:
    """Compute a lightweight lexical token-overlap score in ``[0.0, 1.0]``."""
    q_tokens = set(_TOKEN_RE.findall(query_text.casefold()))
    if not q_tokens:
        return 0.0
    t_tokens = set(_TOKEN_RE.findall(text.casefold()))
    if not t_tokens:
        return 0.0
    overlap = len(q_tokens & t_tokens) / len(q_tokens)
    phrase_bonus = 0.15 if query_text.strip().casefold() in text.casefold() else 0.0
    return min(1.0, overlap * 0.85 + phrase_bonus)


def _entity_name(entity: EntityRecord | None, fallback: str) -> str:
    if entity is None:
        return fallback
    name = entity.properties.to_dict().get("name")
    return name.strip() if isinstance(name, str) and name.strip() else fallback


def _chunk_snippet(entity: EntityRecord, *, limit: int = 160) -> str:
    raw = str(entity.properties.to_dict().get("text", "")).strip()
    compact = " ".join(raw.split())
    return compact if len(compact) <= limit else f"{compact[: limit - 1].rstrip()}…"


def _item_citations(
    evidence_ids: Sequence[str],
    by_evidence: Mapping[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for eid in evidence_ids:
        if eid not in seen and eid in by_evidence:
            seen.add(eid)
            items.append(by_evidence[eid])
    return items


def _best_entity_scores(
    edges: Mapping[str, RelationshipRecord],
    norm_chunks: Mapping[str, float],
    norm_entities: Mapping[str, float],
    norm_relations: Mapping[str, float],
    chunk_to_entities: Mapping[str, set[str]],
) -> dict[str, float]:
    scores = dict(norm_entities)
    for chunk_id, c_score in norm_chunks.items():
        for eid in chunk_to_entities.get(chunk_id, ()):
            scores[eid] = max(scores.get(eid, 0.0), c_score * 0.92)
    for rel_id, r_score in norm_relations.items():
        edge = edges.get(rel_id)
        if edge is not None:
            for eid in (edge.source_id, edge.target_id):
                scores[eid] = max(scores.get(eid, 0.0), r_score * 0.95)
    return scores


def _rank_relations(
    *,
    entities: Mapping[str, EntityRecord],
    edges: Mapping[str, RelationshipRecord],
    by_evidence: Mapping[str, dict[str, Any]],
    relation_scores: Mapping[str, float],
    norm_relations: Mapping[str, float],
    traversed_ids: Sequence[str],
    hop_by_edge: Mapping[str, int],
    corroborated_entities: set[str],
    best_entity_score: Mapping[str, float],
) -> tuple[list[dict[str, Any]], dict[str, float]]:
    grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
    edge_final_scores: dict[str, float] = {}
    for rel_id in dict.fromkeys((*norm_relations.keys(), *traversed_ids)):
        edge = edges.get(rel_id)
        if edge is None:
            continue
        src_name = _entity_name(entities.get(edge.source_id), edge.source_id)
        dst_name = _entity_name(entities.get(edge.target_id), edge.target_id)
        pred_label = humanize_term(edge.predicate_id) or edge.predicate_id
        if rel_id in norm_relations:
            hits = int(edge.source_id in corroborated_entities) + int(
                edge.target_id in corroborated_entities
            )
            score = min(1.0, norm_relations[rel_id] + 0.10 * hits)
            hop, corroborated = 0, hits > 0
            raw_score: float | None = round(float(relation_scores[rel_id]), 4)
            match_source = "direct:relation"
        else:
            hop = max(1, hop_by_edge.get(rel_id, 1))
            seed = max(
                best_entity_score.get(edge.source_id, 0.0),
                best_entity_score.get(edge.target_id, 0.0),
                0.45,
            )
            score, corroborated, raw_score = min(0.88, seed * (0.65**hop)), False, None
            match_source = f"graph:hop-{hop}"
        edge_final_scores[rel_id] = score
        triple = (edge.source_id, edge.predicate_id, edge.target_id)
        existing = grouped.get(triple)
        if existing is None:
            grouped[triple] = {
                "kind": "relation",
                "record_id": rel_id,
                "title": f"{src_name} — {pred_label} → {dst_name}",
                "subtitle": f"{edge.predicate_id} · observed",
                "score": round(score, 4),
                "raw_score": raw_score,
                "hop": hop,
                "match_source": match_source,
                "corroborated": corroborated,
                "evidence_ids": list(edge.evidence_ids),
                "citations": _item_citations(edge.evidence_ids, by_evidence),
                "details": {
                    "source_id": edge.source_id,
                    "source_name": src_name,
                    "predicate_id": edge.predicate_id,
                    "target_id": edge.target_id,
                    "target_name": dst_name,
                    "support_ids": [rel_id],
                },
            }
        else:
            details = existing["details"]
            details["support_ids"].append(rel_id)
            count = len(details["support_ids"])
            existing["subtitle"] = f"{edge.predicate_id} · observed · {count} supports"
            existing["score"] = round(min(1.0, max(existing["score"], score) + 0.03), 4)
            if raw_score is not None and (
                existing["raw_score"] is None or raw_score > existing["raw_score"]
            ):
                existing["raw_score"] = raw_score
            existing["hop"] = min(existing["hop"], hop)
            existing["corroborated"] = True
            combined_eids = list(dict.fromkeys((*existing["evidence_ids"], *edge.evidence_ids)))
            existing["evidence_ids"] = combined_eids
            existing["citations"] = _item_citations(combined_eids, by_evidence)
    return list(grouped.values()), edge_final_scores


def _rank_chunks(
    *,
    entities: Mapping[str, EntityRecord],
    by_evidence: Mapping[str, dict[str, Any]],
    chunk_scores: Mapping[str, float],
    norm_chunks: Mapping[str, float],
    chunk_to_entities: Mapping[str, set[str]],
    corroborating_targets: set[str],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for chunk_id, base in norm_chunks.items():
        chunk = entities.get(chunk_id)
        if chunk is None:
            continue
        mentioned = chunk_to_entities.get(chunk_id, set())
        corroborated = bool(mentioned & corroborating_targets)
        score = min(1.0, base + (0.08 if corroborated else 0.0))
        items.append(
            {
                "kind": "chunk",
                "record_id": chunk_id,
                "title": _chunk_snippet(chunk) or chunk_id,
                "subtitle": f"Passage · {len(mentioned)} mentioned individual(s)",
                "score": round(score, 4),
                "raw_score": round(float(chunk_scores[chunk_id]), 4),
                "hop": 0,
                "match_source": "direct:chunk",
                "corroborated": corroborated,
                "evidence_ids": list(chunk.evidence_ids),
                "citations": _item_citations(chunk.evidence_ids, by_evidence),
                "details": {
                    "text": str(chunk.properties.to_dict().get("text", "")),
                    "mentioned_entity_ids": sorted(mentioned),
                },
            }
        )
    return items


def _rank_entities(
    *,
    entities: Mapping[str, EntityRecord],
    by_evidence: Mapping[str, dict[str, Any]],
    entity_scores: Mapping[str, float],
    norm_entities: Mapping[str, float],
    equivalent_peers: set[str],
    corroborating_entities: set[str],
    best_entity_score: Mapping[str, float],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for entity_id in dict.fromkeys((*norm_entities.keys(), *sorted(equivalent_peers))):
        entity = entities.get(entity_id)
        if entity is None or "Chunk" in entity.labels:
            continue
        name = _entity_name(entity, entity_id)
        class_id = str(entity.properties.to_dict().get("class_id", ""))
        class_label = humanize_term(class_id).title() if class_id else "Entity"
        if entity_id in norm_entities:
            corroborated = entity_id in corroborating_entities
            score = min(1.0, norm_entities[entity_id] + (0.06 if corroborated else 0.0))
            raw_score: float | None = round(float(entity_scores[entity_id]), 4)
            hop, match_source = 0, "direct:entity"
        else:
            score = min(0.80, max(best_entity_score.values(), default=0.5) * 0.7)
            corroborated, raw_score, hop, match_source = False, None, 1, "inferred:same_as"
        items.append(
            {
                "kind": "entity",
                "record_id": entity_id,
                "title": name,
                "subtitle": f"{class_label} · {class_id}" if class_id else class_label,
                "score": round(score, 4),
                "raw_score": raw_score,
                "hop": hop,
                "match_source": match_source,
                "corroborated": corroborated,
                "evidence_ids": list(entity.evidence_ids),
                "citations": _item_citations(entity.evidence_ids, by_evidence),
                "details": {"class_id": class_id, "class_label": class_label},
            }
        )
    return items


def _rank_derived(
    *,
    entities: Mapping[str, EntityRecord],
    edges: Mapping[str, RelationshipRecord],
    by_evidence: Mapping[str, dict[str, Any]],
    derived: Mapping[tuple[str, str, str, str], set[str]],
    edge_final_scores: Mapping[str, float],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for fact, bases in sorted(derived.items(), key=lambda item: item[0]):
        derivation, src_id, pred_id, dst_id = fact
        src_name = _entity_name(entities.get(src_id), src_id)
        dst_name = _entity_name(entities.get(dst_id), dst_id)
        pred_label = humanize_term(pred_id) or pred_id
        base_score = max((edge_final_scores.get(b, 0.5) for b in bases), default=0.5)
        ev_ids = [
            eid
            for base_id in sorted(bases)
            if (base_edge := edges.get(base_id)) is not None
            for eid in base_edge.evidence_ids
        ]
        items.append(
            {
                "kind": "derived",
                "record_id": f"derived:{derivation}:{src_id}:{pred_id}:{dst_id}",
                "title": f"{src_name} — {pred_label} → {dst_name}",
                "subtitle": f"{pred_id} · derived ({derivation})",
                "score": round(min(0.85, base_score * 0.72), 4),
                "raw_score": None,
                "hop": 1,
                "match_source": f"inferred:{derivation}",
                "corroborated": False,
                "evidence_ids": list(dict.fromkeys(ev_ids)),
                "citations": _item_citations(ev_ids, by_evidence),
                "details": {
                    "derivation": derivation,
                    "source_id": src_id,
                    "predicate_id": pred_id,
                    "target_id": dst_id,
                    "base_relationship_ids": sorted(bases),
                },
            }
        )
    return items


def _order_citations(
    citations: Sequence[dict[str, Any]],
    ranked: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    best_rank: dict[str, tuple[float, int]] = {}
    for idx, item in enumerate(ranked):
        candidate = (-item["score"], idx)
        for eid in item["evidence_ids"]:
            if eid not in best_rank or candidate < best_rank[eid]:
                best_rank[eid] = candidate
    return sorted(
        citations,
        key=lambda c: (best_rank.get(c["evidence_id"], (1.0, len(ranked))), c["evidence_id"]),
    )


def build_ranked_results(
    *,
    mode: str,
    entities: Mapping[str, EntityRecord],
    edges: Mapping[str, RelationshipRecord],
    citations: Sequence[dict[str, Any]],
    chunk_scores: Mapping[str, float],
    entity_scores: Mapping[str, float],
    relation_scores: Mapping[str, float],
    mentions: Sequence[tuple[str, str]],
    traversed_ids: Sequence[str],
    hop_by_edge: Mapping[str, int],
    derived: Mapping[tuple[str, str, str, str], set[str]],
    equivalent_peers: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build unified relevance-scored results and reorder citations by top item relevance."""
    by_evidence = {item["evidence_id"]: item for item in citations}
    norm_chunks = {k: normalize_channel_score(v, mode=mode) for k, v in chunk_scores.items()}
    norm_entities = {k: normalize_channel_score(v, mode=mode) for k, v in entity_scores.items()}
    norm_relations = {k: normalize_channel_score(v, mode=mode) for k, v in relation_scores.items()}

    chunk_to_entities: dict[str, set[str]] = {}
    for chunk_id, entity_id in mentions:
        chunk_to_entities.setdefault(chunk_id, set()).add(entity_id)

    direct_rel_endpoints = {
        eid
        for rel_id in norm_relations
        if (edge := edges.get(rel_id)) is not None
        for eid in (edge.source_id, edge.target_id)
    }
    mentioned_by_matched_chunk = {
        eid for cid in norm_chunks for eid in chunk_to_entities.get(cid, ())
    }
    best_entity_score = _best_entity_scores(
        edges, norm_chunks, norm_entities, norm_relations, chunk_to_entities
    )

    rel_items, edge_final_scores = _rank_relations(
        entities=entities,
        edges=edges,
        by_evidence=by_evidence,
        relation_scores=relation_scores,
        norm_relations=norm_relations,
        traversed_ids=traversed_ids,
        hop_by_edge=hop_by_edge,
        corroborated_entities=set(norm_entities) | mentioned_by_matched_chunk,
        best_entity_score=best_entity_score,
    )
    chunk_items = _rank_chunks(
        entities=entities,
        by_evidence=by_evidence,
        chunk_scores=chunk_scores,
        norm_chunks=norm_chunks,
        chunk_to_entities=chunk_to_entities,
        corroborating_targets=set(norm_entities) | direct_rel_endpoints,
    )
    entity_items = _rank_entities(
        entities=entities,
        by_evidence=by_evidence,
        entity_scores=entity_scores,
        norm_entities=norm_entities,
        equivalent_peers=equivalent_peers or set(),
        corroborating_entities=direct_rel_endpoints | mentioned_by_matched_chunk,
        best_entity_score=best_entity_score,
    )
    derived_items = _rank_derived(
        entities=entities,
        edges=edges,
        by_evidence=by_evidence,
        derived=derived,
        edge_final_scores=edge_final_scores,
    )
    ranked = [*rel_items, *chunk_items, *entity_items, *derived_items]
    ranked.sort(
        key=lambda item: (
            -item["score"],
            item["hop"],
            _KIND_PRIORITY.get(item["kind"], 99),
            item["record_id"],
        )
    )
    return ranked, _order_citations(citations, ranked)
