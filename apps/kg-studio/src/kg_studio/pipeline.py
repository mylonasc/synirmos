"""Run one review-only extraction + resolution preview over a captured document.

The pipeline is deliberately explicit: each chunk becomes a neutral
``ExtractionOperation``, proposals pass the library's schema/byte-verification
boundary, mentions are mapped back to browser characters, and the selected
resolution strategy only *visualises* clusters. Nothing is approved, persisted
as canonical or published.
"""

from __future__ import annotations

import hashlib
import time
from datetime import UTC, datetime
from typing import Any

from synirmos.core.extraction import EvidenceSpan
from synirmos.extraction.profiles import propose_and_validate
from synirmos.extraction.schema import ExtractionSchema

from .config import APP_VERSION
from .documents import StudioDocument, annotation_to_dict
from .models import RunConfig
from .neutral import build_operation, build_schema, limits_for, release_for
from .strategies import (
    StrategyUnavailable,
    create_extractor,
    normalize_ner_config,
    normalize_resolution_config,
    resolution_fields_for,
)
from .strategies import resolution as resolution_strategy

STUDIO_ANALYSIS = "studio-analysis"
DISCLAIMER = (
    "Review-only studio preview. Proposals stay unapproved; resolution clusters "
    "are visual aids, not canonical identity decisions."
)

_ENTITY_LIMIT = 2000
_RELATION_LIMIT = 4000


class PipelineError(RuntimeError):
    """A run could not complete; the message is safe to show in the UI."""

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(message)
        self.hint = hint


def _stable_id(prefix: str, *parts: str) -> str:
    digest = hashlib.blake2s("\x1f".join(parts).encode("utf-8"), digest_size=8).hexdigest()
    return f"{prefix}-{digest}"


def _mention_id(class_id: str, name: str, char_start: int, char_end: int, source: str) -> str:
    return _stable_id("men", class_id, name, str(char_start), str(char_end), source)


def _entity_id(class_id: str, name: str) -> str:
    return _stable_id("ent", class_id, name)


def _relation_id(subject_id: str, predicate_id: str, object_id: str) -> str:
    return _stable_id("rel", subject_id, predicate_id, object_id)


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def _evidence_payload(
    document: StudioDocument, evidence: tuple[EvidenceSpan, ...]
) -> list[dict[str, Any]]:
    payload: list[dict[str, Any]] = []
    seen: set[tuple[int, int]] = set()
    for item in evidence:
        char_start, char_end = document.char_range(item.span.start, item.span.end)
        if char_start >= char_end or (char_start, char_end) in seen:
            continue
        seen.add((char_start, char_end))
        payload.append(
            {
                "char_start": char_start,
                "char_end": char_end,
                "quote": item.quote,
            }
        )
    return payload


def _chunk_ids_for(document: StudioDocument, char_start: int, char_end: int) -> list[str]:
    """Every chunk that contains the mention centre (overlaps included)."""

    centre = (char_start + char_end) // 2
    matches = [chunk.id for chunk in document.chunks if chunk.char_start <= centre < chunk.char_end]
    if matches:
        return matches
    chunk = document.chunk_for_char(char_start)
    return [chunk.id] if chunk else []


def _extraction_payload(
    entry: dict[str, Any], mentions: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    member_mentions = [
        mentions[mention_id]
        for mention_id in sorted(set(entry["mention_ids"]))
        if mention_id in mentions
    ]
    member_mentions.sort(key=lambda item: (item["char_start"], item["char_end"], item["id"]))
    return {
        "id": entry["id"],
        "name": entry["name"],
        "class_id": entry["class_id"],
        "confidence": round(float(entry["confidence"]), 3),
        "aliases": sorted(entry["aliases"]),
        "mentions": member_mentions,
        "mention_count": len(member_mentions),
        "chunk_ids": sorted(entry["chunk_ids"]),
    }


def _class_label(config: RunConfig) -> dict[str, str]:
    return {item.id: item.name or item.id for item in config.classes}


def _predicate_label(config: RunConfig) -> dict[str, str]:
    return {item.id: item.name or item.id for item in config.predicates}


def run_pipeline(
    document: StudioDocument,
    config: RunConfig,
    *,
    run_id: str,
) -> dict[str, Any]:
    started = time.perf_counter()
    if not config.classes:
        raise PipelineError("add at least one entity class before running a strategy")

    schema = build_schema(config.classes, config.predicates)
    release = release_for(schema)
    ner_config, ner_warnings = normalize_ner_config(config.ner_strategy, config.ner_config)
    resolution_config, resolution_warnings = normalize_resolution_config(
        config.resolution_strategy, config.resolution_config
    )
    warnings: list[str] = [*ner_warnings, *resolution_warnings]

    try:
        extractor = create_extractor(
            config.ner_strategy, schema, config.classes, config.predicates, ner_config
        )
    except StrategyUnavailable as exc:
        raise PipelineError(str(exc), hint=exc.hint) from exc
    limits = limits_for(max_entities=_ENTITY_LIMIT, max_relations=_RELATION_LIMIT)

    mentions: dict[str, dict[str, Any]] = {}
    extraction: dict[str, dict[str, Any]] = {}
    relations: dict[str, dict[str, Any]] = {}
    coverage: list[dict[str, Any]] = []
    chunk_reports: list[dict[str, Any]] = []
    chunk_entity_counts: dict[str, set[str]] = {chunk.id: set() for chunk in document.chunks}
    chunk_relation_counts: dict[str, int] = {chunk.id: 0 for chunk in document.chunks}

    for chunk in document.chunks:
        try:
            operation = build_operation(
                document,
                chunk,
                schema,
                task=extractor.task_spec,
                model=extractor.model_spec,
                prompt=extractor.prompt_spec,
                tools=extractor.tools_spec,
                limits=limits,
            )
            candidates, gaps = propose_and_validate(
                operation,
                extractor,
                schema,
                document.data,
                run_id=run_id,
                source=f"kg-studio:{config.ner_strategy}",
            )
        except Exception as exc:  # adapters surface actionable messages
            raise PipelineError(
                f"chunk {chunk.id} failed: {exc}",
                hint=getattr(exc, "hint", None),
            ) from exc

        outcome = extractor.outcome
        coverage.extend(gap.model_dump(mode="json") for gap in gaps)
        chunk_warnings = list(outcome.warnings)
        warnings.extend(f"{chunk.id}: {message}" for message in chunk_warnings)
        local_entities: dict[str, str] = {}

        for candidate in candidates.entities:
            confidence = float(outcome.confidence.get(f"entity:{candidate.local_key}", 0.0))
            entity_id = _entity_id(candidate.class_id, candidate.name)
            local_entities[candidate.local_key] = entity_id
            entry = extraction.get(entity_id)
            if entry is None:
                entry = {
                    "id": entity_id,
                    "name": candidate.name,
                    "class_id": candidate.class_id,
                    "confidence": confidence,
                    "mention_ids": [],
                    "aliases": {candidate.name},
                    "chunk_ids": set(),
                }
                extraction[entity_id] = entry
            entry["confidence"] = max(entry["confidence"], confidence)
            entry["aliases"].add(candidate.name)
            evidence_payload = _evidence_payload(document, candidate.evidence)
            if not evidence_payload:
                warnings.append(
                    f"{chunk.id}: entity {candidate.name!r} had no renderable evidence span"
                )
                continue
            for item in evidence_payload:
                char_start, char_end = item["char_start"], item["char_end"]
                mention_id = _mention_id(
                    candidate.class_id, candidate.name, char_start, char_end, "extracted"
                )
                if mention_id not in mentions:
                    mentions[mention_id] = {
                        "id": mention_id,
                        "name": candidate.name,
                        "quote": item["quote"],
                        "class_id": candidate.class_id,
                        "char_start": char_start,
                        "char_end": char_end,
                        "confidence": round(confidence, 3),
                        "source": "extracted",
                        "chunk_ids": _chunk_ids_for(document, char_start, char_end),
                        "entity_id": entity_id,
                        "annotation_ids": [],
                    }
                else:
                    mentions[mention_id]["confidence"] = max(
                        mentions[mention_id]["confidence"], round(confidence, 3)
                    )
                entry["mention_ids"].append(mention_id)
                for chunk_id in mentions[mention_id]["chunk_ids"]:
                    chunk_entity_counts[chunk_id].add(entity_id)
            entry["chunk_ids"].add(chunk.id)

        for relation in candidates.relations:
            subject_entity = local_entities.get(relation.subject_key)
            object_entity = local_entities.get(relation.object_key)
            if subject_entity is None or object_entity is None or subject_entity == object_entity:
                continue
            evidence_payload = _evidence_payload(document, relation.evidence)
            if not evidence_payload:
                continue
            confidence = float(outcome.confidence.get(f"relation:{relation.local_key}", 0.0))
            relation_id = _relation_id(subject_entity, relation.predicate_id, object_entity)
            entry = relations.get(relation_id)
            if entry is None:
                entry = {
                    "id": relation_id,
                    "subject_id": subject_entity,
                    "predicate_id": relation.predicate_id,
                    "object_id": object_entity,
                    "confidence": confidence,
                    "source": "extracted",
                    "evidence": [],
                }
                relations[relation_id] = entry
            entry["confidence"] = max(entry["confidence"], confidence)
            seen = {(item["char_start"], item["char_end"]) for item in entry["evidence"]}
            for item in evidence_payload:
                if (item["char_start"], item["char_end"]) in seen:
                    continue
                entry["evidence"].append(
                    {
                        **item,
                        "chunk_ids": _chunk_ids_for(document, item["char_start"], item["char_end"]),
                    }
                )
                for chunk_id in _chunk_ids_for(document, item["char_start"], item["char_end"]):
                    chunk_relation_counts[chunk_id] += 1

        chunk_reports.append(
            {
                "chunk_id": chunk.id,
                "index": chunk.index,
                "char_start": chunk.char_start,
                "char_end": chunk.char_end,
                "entities": len(candidates.entities),
                "relations": len(candidates.relations),
                "coverage_gaps": len(gaps),
                "warnings": chunk_warnings,
                "diagnostics": outcome.diagnostics,
            }
        )

    manual_mentions = _apply_manual_mentions(
        document, config, mentions, extraction, chunk_entity_counts, warnings
    )
    if manual_mentions:
        warnings.append(f"added {manual_mentions} manual mention annotation(s) to the preview")

    extraction_payloads = [_extraction_payload(entry, mentions) for entry in extraction.values()]
    extraction_payloads.sort(key=lambda item: (item["class_id"], item["name"].casefold()))

    resolution_result = resolution_strategy.resolve(
        config.resolution_strategy, extraction_payloads, resolution_config
    )
    warnings.extend(resolution_result.warnings)

    resolved_entities = _enrich_resolved(resolution_result.clusters, config, mentions)
    resolved_by_extraction = {
        member_id: entity["id"]
        for entity in resolved_entities
        for member_id in entity["member_ids"]
    }
    _apply_manual_relations(
        document,
        config,
        relations,
        extraction,
        mentions,
        resolved_by_extraction,
        warnings,
    )

    final_relations, self_relations = _finalize_relations(
        relations, resolved_by_extraction, resolved_entities, config
    )
    edges = _aggregate_edges(final_relations, resolved_entities, config)

    for chunk in document.chunks:
        chunk_relation_counts[chunk.id] = sum(
            1
            for relation in final_relations
            for evidence in relation["evidence"]
            if chunk.id in evidence.get("chunk_ids", [])
        )

    duration_ms = round((time.perf_counter() - started) * 1000, 1)
    chunk_summaries = [
        {
            "id": chunk.id,
            "index": chunk.index,
            "char_start": chunk.char_start,
            "char_end": chunk.char_end,
            "heading": chunk.heading,
            "slug": chunk.slug,
            "entity_count": len(chunk_entity_counts[chunk.id]),
            "relation_count": chunk_relation_counts[chunk.id],
        }
        for chunk in document.chunks
    ]
    manual_count = sum(1 for mention in mentions.values() if "manual" in mention["source"])
    result = {
        "run_id": run_id,
        "document_id": document.id,
        "created_at": datetime.now(UTC).isoformat(),
        "duration_ms": duration_ms,
        "analysis": STUDIO_ANALYSIS,
        "disclaimer": DISCLAIMER,
        "config": {
            "ner_strategy": config.ner_strategy,
            "ner_config": ner_config,
            "resolution_strategy": config.resolution_strategy,
            "resolution_config": resolution_config,
            "resolution_fields": resolution_fields_for(config.resolution_strategy),
            "chunking": config.chunking.model_dump(mode="json"),
            "preset_id": config.preset_id,
        },
        "schema": {
            "fingerprint": schema.fingerprint,
            "release": release,
            "classes": [item.model_dump(mode="json") for item in config.classes],
            "predicates": [item.model_dump(mode="json") for item in config.predicates],
        },
        "entities": resolved_entities,
        "extraction_entities": extraction_payloads,
        "mentions": sorted(
            mentions.values(), key=lambda item: (item["char_start"], item["char_end"], item["id"])
        ),
        "relations": final_relations,
        "graph": {"nodes": _graph_nodes(resolved_entities), "edges": edges},
        "chunks": chunk_summaries,
        "annotations": [annotation_to_dict(item) for item in document.annotations],
        "diagnostics": {
            "strategy": config.ner_strategy,
            "resolution_strategy": config.resolution_strategy,
            "duration_ms": duration_ms,
            "chunk_count": len(document.chunks),
            "mention_count": len(mentions),
            "manual_mention_count": manual_count,
            "extraction_entity_count": len(extraction_payloads),
            "entity_count": len(resolved_entities),
            "relation_count": len(final_relations),
            "self_relations_dropped": self_relations,
            "coverage_gap_count": len(coverage),
            "coverage_gaps": coverage[:50],
            "chunk_reports": chunk_reports,
            "resolution": resolution_result.stats,
            "limits": limits.model_dump(mode="json"),
            "schema_fingerprint": schema.fingerprint,
            "app_version": APP_VERSION,
        },
        "warnings": _unique(warnings),
        "coverage": coverage,
    }
    return result


# -- manual annotations ------------------------------------------------------


def _apply_manual_mentions(
    document: StudioDocument,
    config: RunConfig,
    mentions: dict[str, dict[str, Any]],
    extraction: dict[str, dict[str, Any]],
    chunk_entity_counts: dict[str, set[str]],
    warnings: list[str],
) -> int:
    known_classes = {item.id for item in config.classes}
    added = 0
    for annotation in document.annotations:
        if annotation.action != "add_mention":
            continue
        payload = annotation.payload
        class_id = payload["class_id"]
        if class_id not in known_classes:
            warnings.append(
                f"manual annotation {annotation.id} uses unknown class {class_id!r}; skipped"
            )
            continue
        char_start = int(payload["char_start"])
        char_end = int(payload["char_end"])
        if not 0 <= char_start < char_end <= len(document.text):
            warnings.append(f"manual annotation {annotation.id} is outside the document; skipped")
            continue
        name = str(payload["name"])
        quote = document.text[char_start:char_end]
        entity_id = _entity_id(class_id, name)
        entry = extraction.get(entity_id)
        if entry is None:
            entry = {
                "id": entity_id,
                "name": name,
                "class_id": class_id,
                "confidence": 1.0,
                "mention_ids": [],
                "aliases": {name},
                "chunk_ids": set(),
            }
            extraction[entity_id] = entry
        entry["aliases"].add(name)
        existing = next(
            (
                mention
                for mention in mentions.values()
                if mention["class_id"] == class_id
                and mention["char_start"] == char_start
                and mention["char_end"] == char_end
            ),
            None,
        )
        if existing is not None:
            existing["annotation_ids"] = _unique([*existing["annotation_ids"], annotation.id])
            if "manual" not in existing["source"]:
                existing["source"] = f"{existing['source']}+manual"
            entry["mention_ids"].append(existing["id"])
            continue
        mention_id = _mention_id(class_id, name, char_start, char_end, "manual")
        mentions[mention_id] = {
            "id": mention_id,
            "name": name,
            "quote": quote,
            "class_id": class_id,
            "char_start": char_start,
            "char_end": char_end,
            "confidence": 1.0,
            "source": "manual",
            "chunk_ids": _chunk_ids_for(document, char_start, char_end),
            "entity_id": entity_id,
            "annotation_ids": [annotation.id],
        }
        entry["mention_ids"].append(mention_id)
        for chunk_id in mentions[mention_id]["chunk_ids"]:
            chunk_entity_counts[chunk_id].add(entity_id)
        added += 1
    return added


def _apply_manual_relations(
    document: StudioDocument,
    config: RunConfig,
    relations: dict[str, dict[str, Any]],
    extraction: dict[str, dict[str, Any]],
    mentions: dict[str, dict[str, Any]],
    resolved_by_extraction: dict[str, str],
    warnings: list[str],
) -> None:
    known_predicates = {item.id for item in config.predicates}
    resolved_by_id = {
        resolved_id: resolved_id for resolved_id in set(resolved_by_extraction.values())
    }
    for annotation in document.annotations:
        if annotation.action != "add_relation":
            continue
        payload = annotation.payload
        predicate_id = payload["predicate_id"]
        if predicate_id not in known_predicates:
            warnings.append(
                f"manual relation {annotation.id} uses unknown predicate {predicate_id!r}; skipped"
            )
            continue
        subject_entity = _resolve_endpoint(
            payload["subject_id"], extraction, mentions, resolved_by_extraction, resolved_by_id
        )
        object_entity = _resolve_endpoint(
            payload["object_id"], extraction, mentions, resolved_by_extraction, resolved_by_id
        )
        if subject_entity is None or object_entity is None:
            warnings.append(
                f"manual relation {annotation.id} references an entity missing from this run; skipped"
            )
            continue
        if subject_entity == object_entity:
            warnings.append(f"manual relation {annotation.id} has identical endpoints; skipped")
            continue
        relation_id = _relation_id(subject_entity, predicate_id, object_entity)
        entry = relations.get(relation_id)
        if entry is None:
            entry = {
                "id": relation_id,
                "subject_id": subject_entity,
                "predicate_id": predicate_id,
                "object_id": object_entity,
                "confidence": 1.0,
                "source": "manual",
                "evidence": [],
            }
            relations[relation_id] = entry
        elif "manual" not in entry["source"]:
            entry["source"] = f"{entry['source']}+manual"
        entry["annotation_ids"] = _unique([*entry.get("annotation_ids", []), annotation.id])
        quote = str(payload.get("quote") or "").strip()
        if quote:
            index = document.text.find(quote)
            if index >= 0:
                char_start, char_end = index, index + len(quote)
                if not any(
                    item["char_start"] == char_start and item["char_end"] == char_end
                    for item in entry["evidence"]
                ):
                    entry["evidence"].append(
                        {
                            "char_start": char_start,
                            "char_end": char_end,
                            "quote": quote,
                            "chunk_ids": _chunk_ids_for(document, char_start, char_end),
                        }
                    )


def _resolve_endpoint(
    raw_id: str,
    extraction: dict[str, dict[str, Any]],
    mentions: dict[str, dict[str, Any]],
    resolved_by_extraction: dict[str, str],
    resolved_by_id: dict[str, str],
) -> str | None:
    if raw_id in extraction:
        return raw_id
    mention = mentions.get(raw_id)
    if mention is not None and mention["entity_id"] in extraction:
        return mention["entity_id"]
    if raw_id in resolved_by_id:
        members = [
            member_id
            for member_id, resolved_id in resolved_by_extraction.items()
            if resolved_id == raw_id
        ]
        for member_id in sorted(members):
            if member_id in extraction:
                return member_id
    return None


# -- resolution/relations output --------------------------------------------


def _enrich_resolved(
    clusters: list[dict[str, Any]],
    config: RunConfig,
    mentions: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    classes = _class_label(config)
    entities: list[dict[str, Any]] = []
    for cluster in clusters:
        member_mentions = []
        for mention in cluster["mentions"]:
            stored = mentions.get(mention["id"])
            if stored is not None:
                member_mentions.append(stored)
        member_mentions.sort(key=lambda item: (item["char_start"], item["char_end"], item["id"]))
        first = member_mentions[0] if member_mentions else None
        entities.append(
            {
                "id": cluster["id"],
                "name": cluster["name"],
                "class_id": cluster["class_id"],
                "class_name": classes.get(cluster["class_id"], cluster["class_id"]),
                "aliases": cluster["aliases"],
                "member_ids": cluster["member_ids"],
                "mention_ids": [item["id"] for item in member_mentions],
                "mentions": member_mentions,
                "mention_count": len(member_mentions),
                "first_char": first["char_start"] if first else 0,
                "confidence": cluster["confidence"],
                "strategy": cluster["strategy"],
                "merge_reasons": cluster["merge_reasons"],
                "source": (
                    "manual"
                    if member_mentions
                    and all(item["source"] == "manual" for item in member_mentions)
                    else "extracted"
                ),
            }
        )
    return entities


def _finalize_relations(
    relations: dict[str, dict[str, Any]],
    resolved_by_extraction: dict[str, str],
    resolved_entities: list[dict[str, Any]],
    config: RunConfig,
) -> tuple[list[dict[str, Any]], int]:
    predicates = _predicate_label(config)
    names = {item["id"]: item["name"] for item in resolved_entities}
    classes = {item["id"]: item["class_id"] for item in resolved_entities}
    final: list[dict[str, Any]] = []
    dropped = 0
    for relation in relations.values():
        subject_resolved = resolved_by_extraction.get(relation["subject_id"])
        object_resolved = resolved_by_extraction.get(relation["object_id"])
        if subject_resolved is None or object_resolved is None:
            dropped += 1
            continue
        # Two mentions that the chosen resolution strategy merges into one node
        # cannot form a self-loop in the preview graph.
        if subject_resolved == object_resolved:
            dropped += 1
            continue
        payload = {
            "id": relation["id"],
            "subject_id": relation["subject_id"],
            "object_id": relation["object_id"],
            "resolved_subject_id": subject_resolved,
            "resolved_object_id": object_resolved,
            "subject_name": names.get(subject_resolved, subject_resolved),
            "object_name": names.get(object_resolved, object_resolved),
            "subject_class_id": classes.get(subject_resolved, ""),
            "object_class_id": classes.get(object_resolved, ""),
            "predicate_id": relation["predicate_id"],
            "predicate_name": predicates.get(relation["predicate_id"], relation["predicate_id"]),
            "confidence": round(float(relation["confidence"]), 3),
            "source": relation["source"],
            "evidence": sorted(
                relation["evidence"], key=lambda item: (item["char_start"], item["char_end"])
            ),
            "annotation_ids": relation.get("annotation_ids", []),
        }
        payload["evidence_count"] = len(payload["evidence"])
        final.append(payload)
    final.sort(
        key=lambda item: (
            item["predicate_id"],
            item["resolved_subject_id"],
            item["resolved_object_id"],
        )
    )
    return final, dropped


def _aggregate_edges(
    relations: list[dict[str, Any]],
    entities: list[dict[str, Any]],
    config: RunConfig,
) -> list[dict[str, Any]]:
    names = {item["id"]: item["name"] for item in entities}
    edges: dict[str, dict[str, Any]] = {}
    for relation in relations:
        key = (
            f"{relation['resolved_subject_id']}|{relation['predicate_id']}|"
            + relation["resolved_object_id"]
        )
        edge = edges.get(key)
        if edge is None:
            edge = {
                "id": _stable_id("edge", key),
                "source": relation["resolved_subject_id"],
                "target": relation["resolved_object_id"],
                "predicate_id": relation["predicate_id"],
                "predicate_name": relation["predicate_name"],
                "source_name": names.get(relation["resolved_subject_id"], "?"),
                "target_name": names.get(relation["resolved_object_id"], "?"),
                "relation_ids": [],
                "evidence_count": 0,
                "confidence": 0.0,
            }
            edges[key] = edge
        edge["relation_ids"].append(relation["id"])
        edge["evidence_count"] += relation["evidence_count"]
        edge["confidence"] = max(edge["confidence"], relation["confidence"])
    result = sorted(edges.values(), key=lambda item: (-item["evidence_count"], item["id"]))
    predicates = _predicate_label(config)
    for edge in result:
        edge["predicate_name"] = predicates.get(edge["predicate_id"], edge["predicate_id"])
        edge["confidence"] = round(edge["confidence"], 3)
    return result


def _graph_nodes(entities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": item["id"],
            "name": item["name"],
            "class_id": item["class_id"],
            "class_name": item["class_name"],
            "mention_count": item["mention_count"],
            "confidence": item["confidence"],
            "source": item["source"],
        }
        for item in entities
    ]


__all__ = [
    "DISCLAIMER",
    "STUDIO_ANALYSIS",
    "PipelineError",
    "run_pipeline",
]


def build_schema_for(config: RunConfig) -> ExtractionSchema:
    """Exposed for tests and diagnostics without running an extraction."""

    return build_schema(config.classes, config.predicates)
