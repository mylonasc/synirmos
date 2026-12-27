"""Scoped, paginated subgraph read API for large KnowledgeBases and UI views.

Replaces unscoped whole-graph Cypher dumps (``MATCH (n) ... LIMIT 1000``) with
bounded, deterministic, cursor-paginated subgraph queries filterable by:
- document or revision (``document_id`` / ``revision_id``),
- metadata / entity types / labels / predicates,
- k-hop entity neighborhood (``seed_entity_ids``, ``hops``, ``fanout``), or
- retrieval seed (``query``, ``query_mode``, ``top_k``).

Continuation cursors bind to ``(commit_horizon, query_fingerprint, offset)`` and
fail closed with :class:`StaleSubgraphCursorError` if the workspace changes or the
query parameters differ between pages. Historical ``as_of`` / ``valid_time`` /
``info_horizon`` queries always read from an authenticated pinned temporal
session rather than falling back to current data.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from time import perf_counter
from typing import Any

from ..core.context import ContextRequest
from ..core.contracts import json_fingerprint
from ..core.graph import EntityRecord
from ..core.logging import get_logger, log_stage
from ..core.temporal import ReadPoint
from ..embeddings.hybrid import EmbeddingModel
from ..processing.ontology.models import OntologyRelease
from ..storage.backends.gestaltdb import GestaltGraphStore
from ..storage.mappings.ontology_bundle import OntologyBundleMapper
from ..storage.readers import GestaltReadSessionFactory, current_commit
from ..storage.write_policy import WritePolicy
from .common import positive_edge
from .context import RetrievalMode
from .filters import CompiledFilter, compile_filter
from .local import (
    resolve_read_point,
    retrieve_local,
    scope_for_pin,
)
from .reasoning import resolve_entity_types

_LOGGER = get_logger(__name__)

_INTERNAL_LABELS: frozenset[str] = frozenset(
    {
        "Evidence",
        "EnrichmentObservation",
        "LocalOntologyDefinition",
        "OntologyRelease",
        "OntologyClass",
        "OntologyProperty",
        "OntologyArtifact",
        "OntologyBundle",
        "OntologyBundleChunk",
        "RulePack",
        "WorldAccessibility",
    }
)
_STRUCTURAL_LABELS: frozenset[str] = frozenset(
    {"Document", "Section", "Chunk", "Note", "Table", "Figure"}
)
_NON_DOMAIN_LABELS: frozenset[str] = (
    _INTERNAL_LABELS | _STRUCTURAL_LABELS | frozenset({"ReviewedSameAs", "ReviewedSynthesis"})
)
_STRUCTURAL_REL_TYPES: frozenset[str] = frozenset(
    {"PART_OF", "NEXT_CHUNK", "MENTIONS", "HAS_SECTION", "HAS_TABLE", "HAS_FIGURE"}
)
_PROVENANCE_PREFIX = "prov_"

__all__ = [
    "StaleSubgraphCursorError",
    "SubgraphEdge",
    "SubgraphEvidence",
    "SubgraphNode",
    "SubgraphPage",
    "read_local_subgraph",
]


class StaleSubgraphCursorError(ValueError):
    """Raised when a subgraph pagination cursor is invalid, mismatched, or stale."""


@dataclass(frozen=True)
class SubgraphNode:
    id: str
    labels: tuple[str, ...]
    name: str
    class_id: str
    status: str
    degree: int
    is_seed: bool
    evidence_ids: tuple[str, ...]
    properties: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "labels": list(self.labels),
            "name": self.name,
            "class_id": self.class_id,
            "status": self.status,
            "degree": self.degree,
            "is_seed": self.is_seed,
            "evidence_ids": list(self.evidence_ids),
            "properties": self.properties,
        }


@dataclass(frozen=True)
class SubgraphEdge:
    id: str
    source_id: str
    target_id: str
    predicate: str
    status: str
    evidence_ids: tuple[str, ...]
    properties: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source_id": self.source_id,
            "target_id": self.target_id,
            "predicate": self.predicate,
            "status": self.status,
            "evidence_ids": list(self.evidence_ids),
            "properties": self.properties,
        }


@dataclass(frozen=True)
class SubgraphEvidence:
    evidence_id: str
    quote: str | None
    locator: str | None
    span: dict[str, Any] | None
    source_instance: str | None
    properties: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "quote": self.quote,
            "locator": self.locator,
            "span": self.span,
            "source_instance": self.source_instance,
            "properties": self.properties,
        }


@dataclass(frozen=True)
class SubgraphPage:
    """Bounded, paginated subgraph slice suitable for agents and KB Construction UIs."""

    nodes: tuple[SubgraphNode, ...]
    edges: tuple[SubgraphEdge, ...]
    evidence: tuple[SubgraphEvidence, ...]
    structure_nodes: tuple[dict[str, Any], ...]
    structure_edges: tuple[tuple[str, str, str], ...]
    structure_mentions: tuple[tuple[str, str], ...]
    structure_mention_evidence: dict[str, tuple[str, ...]]
    total_matched_nodes: int
    total_matched_edges: int
    returned_nodes: int
    returned_edges: int
    truncated: bool
    truncation_reasons: tuple[str, ...]
    next_cursor: str | None
    commit_horizon: int
    elapsed_ms: float
    scope_summary: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "nodes": [n.to_dict() for n in self.nodes],
            "edges": [e.to_dict() for e in self.edges],
            "evidence": [ev.to_dict() for ev in self.evidence],
            "structure": {
                "nodes": list(self.structure_nodes),
                "edges": [list(edge) for edge in self.structure_edges],
                "mentions": [list(pair) for pair in self.structure_mentions],
                "mention_evidence": {
                    k: list(v) for k, v in self.structure_mention_evidence.items()
                },
            },
            "page": {
                "total_matched_nodes": self.total_matched_nodes,
                "total_matched_edges": self.total_matched_edges,
                "returned_nodes": self.returned_nodes,
                "returned_edges": self.returned_edges,
                "truncated": self.truncated,
                "truncation_reasons": list(self.truncation_reasons),
                "next_cursor": self.next_cursor,
                "commit_horizon": self.commit_horizon,
                "elapsed_ms": round(self.elapsed_ms, 2),
                "scope": self.scope_summary,
            },
        }


def _encode_cursor(*, commit_horizon: int, query_fp: str, offset: int) -> str:
    payload = json.dumps(
        {"v": 1, "c": commit_horizon, "q": query_fp, "o": offset},
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    return base64.urlsafe_b64encode(payload).decode("ascii")


def _decode_cursor(cursor: str, *, commit_horizon: int, query_fp: str) -> int:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise StaleSubgraphCursorError("Malformed subgraph pagination cursor") from exc
    if not isinstance(data, dict) or data.get("v") != 1:
        raise StaleSubgraphCursorError("Unsupported subgraph pagination cursor version")
    if data.get("c") != commit_horizon:
        raise StaleSubgraphCursorError(
            "Subgraph cursor is stale because the workspace commit horizon changed; "
            "restart pagination without cursor"
        )
    if data.get("q") != query_fp:
        raise StaleSubgraphCursorError(
            "Subgraph cursor does not match the active subgraph query parameters"
        )
    offset = data.get("o")
    if type(offset) is not int or offset < 0:
        raise StaleSubgraphCursorError("Invalid offset in subgraph pagination cursor")
    return offset


def _is_domain_labels(labels: Iterable[str]) -> bool:
    lbls = tuple(labels)
    return bool(lbls) and not any(lbl in _NON_DOMAIN_LABELS for lbl in lbls)


def _clean_props(props: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in props.items() if not k.startswith(_PROVENANCE_PREFIX)}


def _display_name_from_props(nid: str, props: Mapping[str, Any]) -> str:
    for key in ("name", "qualname", "path", "heading", "title", "source_key"):
        val = props.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return nid


def _node_approval(props: Mapping[str, Any]) -> str:
    vis = props.get("prov_visibility")
    if isinstance(vis, Mapping) and isinstance(vis.get("approval"), str):
        return vis["approval"]
    return "proposed"


def _is_positive_raw_edge(props: Mapping[str, Any]) -> bool:
    return (
        props.get("polarity", "positive") == "positive"
        and props.get("epistemic_world", "world") == "world"
        and props.get("holder_agent_id") is None
        and props.get("prov_operation", "assert") != "retract"
    )


def _is_active_raw_node(props: Mapping[str, Any]) -> bool:
    return props.get("prov_operation", "assert") != "retract"


def _evidence_meta_from_raw(raw_props: Mapping[str, Any]) -> dict[str, Any]:
    ev_props = raw_props.get("evidence_properties")
    if isinstance(ev_props, Mapping):
        return dict(ev_props)
    return _clean_props(raw_props)


def _raw_evidence_record(eid: str, raw_props: Mapping[str, Any]) -> SubgraphEvidence:
    ev_props = _evidence_meta_from_raw(raw_props)
    span_raw = raw_props.get("source_span")
    normalized_span: dict[str, Any] | None = None
    if isinstance(span_raw, Mapping) and span_raw.get("revision_id"):
        normalized_span = {
            "revision_id": str(span_raw["revision_id"]),
            "start": int(span_raw.get("start", 0)),
            "end": int(span_raw.get("end", 0)),
        }
    quote = ev_props.get("quote")
    locator = ev_props.get("locator")
    source_inst = ev_props.get("source_instance")
    if not isinstance(source_inst, str):
        vis = raw_props.get("prov_visibility")
        if isinstance(vis, Mapping) and isinstance(vis.get("source_instance"), str):
            source_inst = vis["source_instance"]
    return SubgraphEvidence(
        evidence_id=eid,
        quote=quote if isinstance(quote, str) else None,
        locator=locator if isinstance(locator, str) else None,
        span=normalized_span,
        source_instance=source_inst if isinstance(source_inst, str) else None,
        properties=ev_props,
    )


def _matches_compiled_filter(
    compiled: CompiledFilter,
    node_props: Mapping[str, Any],
    ev_props_list: list[dict[str, Any]],
) -> bool:
    if compiled.is_empty:
        return True
    merged: dict[str, Any] = {}
    for src in (*ev_props_list, node_props):
        for k, v in src.items():
            if k.startswith(_PROVENANCE_PREFIX):
                continue
            if k in {"project", "repository"}:
                existing = merged.setdefault(k, [])
                if isinstance(v, list):
                    for item in v:
                        if item not in existing:
                            existing.append(item)
                elif isinstance(v, str) and v not in existing:
                    existing.append(v)
            else:
                merged[k] = v
    return compiled.matches(merged)


def _resolve_document_scope_current(
    graph: GestaltGraphStore,
    *,
    document_id: str | None,
    revision_id: str | None,
) -> tuple[set[str], set[str], set[str]]:
    """Return ``(doc_ids, revision_ids, mentioned_entity_ids)`` for a document/revision filter."""
    doc_ids: set[str] = set()
    rev_ids: set[str] = set()
    doc_keys: set[str] = set()
    if revision_id is not None:
        rev_ids.add(revision_id)

    def _record_doc(nid: str, props: Mapping[str, Any]) -> None:
        doc_ids.add(nid)
        rev = props.get("revision_id")
        if isinstance(rev, str) and rev:
            rev_ids.add(rev)
        for field in ("title", "source_key", "key", "filename"):
            val = props.get(field)
            if isinstance(val, str) and val:
                doc_keys.add(val)

    if document_id is not None:
        doc_keys.add(document_id)
        found = graph.get_nodes_batch([document_id])
        if document_id in found:
            _record_doc(document_id, found[document_id][1])
        else:
            for nid, _, props in graph.nodes_with_label("Document"):
                if (
                    props.get("title") == document_id
                    or props.get("source_key") == document_id
                    or props.get("key") == document_id
                    or props.get("filename") == document_id
                ):
                    _record_doc(nid, props)
    elif revision_id is not None:
        for nid, _, props in graph.nodes_with_label("Document"):
            if props.get("revision_id") == revision_id:
                _record_doc(nid, props)

    # Walk Document -> HAS_SECTION/HAS_TABLE/HAS_FIGURE and <-PART_OF- Section/Table/Figure/Chunk
    # to collect all structural containers and MENTIONS targets (covers both text and Docling PDFs).
    struct_ids: set[str] = set(doc_ids)
    frontier = set(doc_ids)
    for _ in range(4):
        if not frontier:
            break
        next_f: set[str] = set()
        for sid in frontier:
            for child in graph.neighbors(sid, "PART_OF", "in"):
                if child not in struct_ids:
                    struct_ids.add(child)
                    next_f.add(child)
            for rel in ("HAS_SECTION", "HAS_TABLE", "HAS_FIGURE"):
                for child in graph.neighbors(sid, rel, "out"):
                    if child not in struct_ids:
                        struct_ids.add(child)
                        next_f.add(child)
        frontier = next_f

    if rev_ids or doc_keys:
        for lbl in ("Note", "Chunk", "Section", "Table", "Figure"):
            for nid, _, props in graph.nodes_with_label(lbl):
                if props.get("revision_id") in rev_ids or props.get("key") in doc_keys:
                    struct_ids.add(nid)

    mentioned: set[str] = set()
    for sid in struct_ids:
        for target in graph.neighbors(sid, "MENTIONS", "out"):
            mentioned.add(target)
    return doc_ids, rev_ids, mentioned


_MAX_STRUCTURE_NODES = 250
_MAX_PASSAGE_TEXT_CHARS = 12_000


def _doc_matches_scope(
    nid: str,
    props: Mapping[str, Any],
    *,
    document_id: str | None,
    revision_id: str | None,
    rev_ids: set[str],
) -> bool:
    if document_id is not None:
        return (
            nid == document_id
            or props.get("title") == document_id
            or props.get("source_key") == document_id
            or props.get("key") == document_id
            or props.get("filename") == document_id
        )
    if revision_id is not None:
        rev = props.get("revision_id")
        return rev == revision_id
    if rev_ids:
        rev = props.get("revision_id")
        return rev in rev_ids or any(
            isinstance(r, str) and r.startswith(f"{rev}:") for r in rev_ids if rev
        )
    return True


def _collect_docling_structure(
    graph: GestaltGraphStore,
    doc_id: str,
    doc: dict[str, Any],
    *,
    page_node_ids: set[str],
    container_nodes: dict[str, dict[str, Any]],
    chunk_nodes: dict[str, dict[str, Any]],
    struct_edges: list[tuple[str, str, str]],
    mentions: list[tuple[str, str]],
    seen_mentions: set[tuple[str, str]],
    budget_remaining: int,
) -> int:
    """Walk Docling Document -> HAS_SECTION/HAS_TABLE/HAS_FIGURE <- PART_OF <- Chunk -> MENTIONS."""
    rel_kind_map = (
        ("HAS_SECTION", "Section"),
        ("HAS_TABLE", "Table"),
        ("HAS_FIGURE", "Figure"),
    )
    remaining = budget_remaining
    for rel_type, expected_kind in rel_kind_map:
        if remaining <= 0:
            break
        child_ids = graph.neighbors(doc_id, rel_type, "out")
        if not child_ids:
            continue
        batch = graph.get_nodes_batch(child_ids)
        for cid in child_ids:
            if remaining <= 0:
                break
            entry = batch.get(cid)
            if entry is None:
                continue
            clabels, cprops = entry
            kind = (
                expected_kind
                if expected_kind in clabels
                else (clabels[0] if clabels else expected_kind)
            )
            if cid not in container_nodes:
                container_nodes[cid] = {
                    "id": cid,
                    "kind": kind,
                    "heading": cprops.get("heading"),
                    "title": cprops.get("heading")
                    or cprops.get("caption")
                    or cprops.get("label")
                    or cprops.get("key")
                    or kind,
                    "key": cprops.get("key"),
                    "source_key": cprops.get("source_key"),
                    "pages": cprops.get("pages"),
                    "document_title": doc.get("title"),
                    "revision_id": doc.get("revision_id"),
                }
                remaining -= 1
            struct_edges.append((doc_id, rel_type, cid))
            for target in graph.neighbors(cid, "MENTIONS", "out"):
                if target in page_node_ids and (cid, target) not in seen_mentions:
                    seen_mentions.add((cid, target))
                    mentions.append((cid, target))

            # Collect native-passage Chunk children linked via PART_OF (deduped by text)
            chk_ids = graph.neighbors(cid, "PART_OF", "in")
            if not chk_ids or remaining <= 0:
                continue
            chk_batch = graph.get_nodes_batch(chk_ids)
            seen_texts: set[str] = set()
            for chk_id in chk_ids:
                if remaining <= 0:
                    break
                c_entry = chk_batch.get(chk_id)
                if c_entry is None:
                    continue
                chk_labels, chk_props = c_entry
                if "Chunk" not in chk_labels:
                    continue
                raw_text = str(chk_props.get("text") or "")
                if raw_text and not container_nodes[cid].get("text"):
                    container_nodes[cid]["text"] = raw_text[:_MAX_PASSAGE_TEXT_CHARS]
                if raw_text in seen_texts:
                    continue
                seen_texts.add(raw_text)
                if chk_id not in chunk_nodes:
                    chunk_nodes[chk_id] = {
                        "id": chk_id,
                        "kind": "Chunk",
                        "owner_id": cid,
                        "heading": container_nodes[cid].get("heading"),
                        "title": (raw_text[:48] + "…")
                        if len(raw_text) > 48
                        else (raw_text or "Chunk"),
                        "text": raw_text[:_MAX_PASSAGE_TEXT_CHARS],
                        "pages": cprops.get("pages"),
                        "source_key": cprops.get("source_key"),
                        "document_title": doc.get("title"),
                        "span_start": chk_props.get("span_start", 0),
                        "span_end": chk_props.get("span_end", 0),
                        "revision_id": doc.get("revision_id"),
                    }
                    remaining -= 1
                struct_edges.append((chk_id, "PART_OF", cid))
                for target in graph.neighbors(chk_id, "MENTIONS", "out"):
                    if target in page_node_ids and (chk_id, target) not in seen_mentions:
                        seen_mentions.add((chk_id, target))
                        mentions.append((chk_id, target))
    return remaining


def _docling_doc_mentions_page(
    graph: GestaltGraphStore, doc_nid: str, page_node_ids: set[str]
) -> bool:
    for rel_type in ("HAS_SECTION", "HAS_TABLE", "HAS_FIGURE"):
        for cid in graph.neighbors(doc_nid, rel_type, "out"):
            for target in graph.neighbors(cid, "MENTIONS", "out"):
                if target in page_node_ids:
                    return True
    return False


def _collect_text_structure(
    graph: GestaltGraphStore,
    doc_id: str,
    doc: dict[str, Any],
    *,
    page_node_ids: set[str],
    section_nodes: dict[str, dict[str, Any]],
    chunk_nodes: dict[str, dict[str, Any]],
    struct_edges: list[tuple[str, str, str]],
    mentions: list[tuple[str, str]],
    seen_mentions: set[tuple[str, str]],
    budget_remaining: int,
) -> int:
    """Walk Text/Markdown Document <-PART_OF- Section <-PART_OF- Chunk(occurrence:...)."""
    remaining = budget_remaining
    for sec_id in graph.neighbors(doc_id, "PART_OF", "in"):
        if remaining <= 0:
            break
        sec_found = graph.get_nodes_batch([sec_id])
        if sec_id not in sec_found:
            continue
        sec_labels, sec_props = sec_found[sec_id]
        if "Section" not in sec_labels:
            continue
        section_nodes[sec_id] = {
            "id": sec_id,
            "kind": "Section",
            "heading": sec_props.get("heading"),
            "title": sec_props.get("heading") or doc.get("title"),
            "ordinal": sec_props.get("ordinal", 0),
            "span_start": sec_props.get("span_start"),
            "span_end": sec_props.get("span_end"),
            "document_title": doc.get("title"),
            "revision_id": doc.get("revision_id"),
        }
        remaining -= 1
        struct_edges.append((sec_id, "PART_OF", doc_id))

        for chk_id in graph.neighbors(sec_id, "PART_OF", "in"):
            if remaining <= 0 or not chk_id.startswith("occurrence:"):
                continue
            chk_found = graph.get_nodes_batch([chk_id])
            if chk_id not in chk_found:
                continue
            chk_labels, chk_props = chk_found[chk_id]
            if "Chunk" not in chk_labels:
                continue
            raw_text = str(chk_props.get("text") or "")
            chunk_nodes[chk_id] = {
                "id": chk_id,
                "kind": "Chunk",
                "owner_id": sec_id,
                "heading": sec_props.get("heading"),
                "title": f"Chunk {chk_props.get('span_start', 0)}..{chk_props.get('span_end', 0)}",
                "text": raw_text[:_MAX_PASSAGE_TEXT_CHARS],
                "document_title": doc.get("title"),
                "span_start": chk_props.get("span_start", 0),
                "span_end": chk_props.get("span_end", 0),
                "revision_id": doc.get("revision_id"),
            }
            remaining -= 1
            struct_edges.append((chk_id, "PART_OF", sec_id))
            for target in graph.neighbors(chk_id, "MENTIONS", "out"):
                if target in page_node_ids and (chk_id, target) not in seen_mentions:
                    seen_mentions.add((chk_id, target))
                    mentions.append((chk_id, target))
    return remaining


def _load_structure_for_page_current(
    graph: GestaltGraphStore,
    page_nodes: list[SubgraphNode],
    evidence_map: dict[str, SubgraphEvidence],
    *,
    document_id: str | None = None,
    revision_id: str | None = None,
) -> tuple[
    tuple[dict[str, Any], ...],
    tuple[tuple[str, str, str], ...],
    tuple[tuple[str, str], ...],
    dict[str, tuple[str, ...]],
]:
    """Build bounded Document/Section/Table/Figure/Chunk structure for the current view."""
    rev_ids: set[str] = set()
    for ev in evidence_map.values():
        if ev.span and ev.span.get("revision_id"):
            rev_ids.add(str(ev.span["revision_id"]))
        prop_rev = ev.properties.get("revision_id")
        if isinstance(prop_rev, str) and prop_rev:
            rev_ids.add(prop_rev)

    doc_nodes: dict[str, dict[str, Any]] = {}
    section_nodes: dict[str, dict[str, Any]] = {}
    chunk_nodes: dict[str, dict[str, Any]] = {}
    page_node_ids = {n.id for n in page_nodes}

    for nid, _, props in graph.nodes_with_label("Document"):
        matched = _doc_matches_scope(
            nid,
            props,
            document_id=document_id,
            revision_id=revision_id,
            rev_ids=rev_ids
            if (document_id is None and revision_id is None and page_nodes)
            else set(),
        )
        if (
            not matched
            and document_id is None
            and revision_id is None
            and not props.get("revision_id")
            and page_node_ids
            and _docling_doc_mentions_page(graph, nid, page_node_ids)
        ):
            matched = True
        if not matched:
            continue
        doc_nodes[nid] = {
            "id": nid,
            "kind": "Document",
            "title": props.get("title") or props.get("filename") or props.get("key") or nid,
            "revision_id": props.get("revision_id"),
            "filename": props.get("filename"),
            "page_count": props.get("page_count"),
        }

    struct_edges: list[tuple[str, str, str]] = []
    mentions: list[tuple[str, str]] = []
    mention_evidence: dict[str, list[str]] = {}
    seen_mentions: set[tuple[str, str]] = set()
    budget = max(0, _MAX_STRUCTURE_NODES - len(doc_nodes))

    for doc_id, doc in doc_nodes.items():
        if budget <= 0:
            break
        budget = _collect_text_structure(
            graph,
            doc_id,
            doc,
            page_node_ids=page_node_ids,
            section_nodes=section_nodes,
            chunk_nodes=chunk_nodes,
            struct_edges=struct_edges,
            mentions=mentions,
            seen_mentions=seen_mentions,
            budget_remaining=budget,
        )
        budget = _collect_docling_structure(
            graph,
            doc_id,
            doc,
            page_node_ids=page_node_ids,
            container_nodes=section_nodes,
            chunk_nodes=chunk_nodes,
            struct_edges=struct_edges,
            mentions=mentions,
            seen_mentions=seen_mentions,
            budget_remaining=budget,
        )

    chunks_by_rev: dict[str, list[dict[str, Any]]] = {}
    for chk in chunk_nodes.values():
        if chk.get("revision_id") and chk["id"].startswith("occurrence:"):
            chunks_by_rev.setdefault(str(chk["revision_id"]), []).append(chk)
    for bucket in chunks_by_rev.values():
        bucket.sort(key=lambda item: (item.get("span_start") or 0, item.get("span_end") or 0))
        for prev_chk, next_chk in zip(bucket, bucket[1:], strict=False):
            struct_edges.append((prev_chk["id"], "NEXT_CHUNK", next_chk["id"]))

    for node in page_nodes:
        for eid in node.evidence_ids:
            ev = evidence_map.get(eid)
            if ev is None or not ev.span or not ev.span.get("revision_id"):
                continue
            candidates = chunks_by_rev.get(str(ev.span["revision_id"])) or []
            if not candidates:
                continue
            start = int(ev.span.get("start", 0))
            chosen = next(
                (
                    chk
                    for chk in candidates
                    if (chk.get("span_start") or 0) <= start < (chk.get("span_end") or 0)
                ),
                candidates[0],
            )
            pair = (chosen["id"], node.id)
            if pair not in seen_mentions:
                seen_mentions.add(pair)
                mentions.append(pair)
            mkey = f"{chosen['id']}|{node.id}"
            bucket = mention_evidence.setdefault(mkey, [])
            if eid not in bucket:
                bucket.append(eid)

    all_struct = (*doc_nodes.values(), *section_nodes.values(), *chunk_nodes.values())
    return (
        all_struct,
        tuple(struct_edges),
        tuple(mentions),
        {k: tuple(v) for k, v in mention_evidence.items()},
    )


def _read_historical_subgraph(
    graph: GestaltGraphStore,
    policy: WritePolicy,
    point: ReadPoint,
    *,
    document_id: str | None,
    revision_id: str | None,
    compiled_filter: CompiledFilter,
    resolved_types: Any,
    label_set: set[str] | None,
    pred_set: set[str] | None,
    seed_ids: set[str],
    hops: int,
    fanout: int,
) -> tuple[
    dict[str, tuple[tuple[str, ...], dict[str, Any], tuple[str, ...]]],
    list[tuple[str, str, str, str, dict[str, Any], tuple[str, ...]]],
    dict[str, SubgraphEvidence],
    bool,
]:
    """Read an authenticated historical subgraph at ``point`` without falling back to current data."""
    profile = OntologyBundleMapper().profile
    with GestaltReadSessionFactory(graph).open_pinned(
        point=point,
        graph_profile_fingerprint=profile.fingerprint,
        scope_builder=lambda pin: scope_for_pin(policy, pin),
    ) as session:
        full = session.reader.read(
            ContextRequest(subject_id="subgraph:historical", scope=session.scope)
        )

    ev_by_id: dict[str, SubgraphEvidence] = {}
    ev_props_map: dict[str, dict[str, Any]] = {}
    for ev in full.evidence:
        ep = ev.properties.to_dict()
        ev_props_map[ev.evidence_id] = ep
        span_dict = None
        if ev.span is not None:
            span_dict = {
                "revision_id": ev.span.revision_id,
                "start": ev.span.start,
                "end": ev.span.end,
            }
        ev_by_id[ev.evidence_id] = SubgraphEvidence(
            evidence_id=ev.evidence_id,
            quote=ep.get("quote") if isinstance(ep.get("quote"), str) else None,
            locator=ep.get("locator") if isinstance(ep.get("locator"), str) else None,
            span=span_dict,
            source_instance=ev.visibility.source_instance,
            properties=ep,
        )

    all_entities: dict[str, EntityRecord] = {e.entity_id: e for e in full.entities}
    doc_rev_filter: set[str] = set()
    if revision_id is not None:
        doc_rev_filter.add(revision_id)
    if document_id is not None:
        for ent in full.entities:
            if "Document" in ent.labels and (
                ent.entity_id == document_id or ent.properties.to_dict().get("title") == document_id
            ):
                rev = ent.properties.to_dict().get("revision_id")
                if isinstance(rev, str) and rev:
                    doc_rev_filter.add(rev)

    # Filter candidate domain entities.
    domain_nodes: dict[str, tuple[tuple[str, ...], dict[str, Any], tuple[str, ...]]] = {}
    for ent in full.entities:
        if not _is_domain_labels(ent.labels):
            continue
        props = ent.properties.to_dict()
        if label_set is not None and not label_set.intersection(ent.labels):
            continue
        if resolved_types is not None:
            ont_cls = props.get("ontology_class") or props.get("class_id")
            if not (
                (isinstance(ont_cls, str) and ont_cls in resolved_types.class_ids)
                or bool(set(ent.labels).intersection(resolved_types.labels))
            ):
                continue
        ev_props_list = [ev_props_map[eid] for eid in ent.evidence_ids if eid in ev_props_map]
        if doc_rev_filter:
            has_doc_ev = any(
                (ev_by_id[eid].span or {}).get("revision_id") in doc_rev_filter
                or ev_props_map.get(eid, {}).get("revision_id") in doc_rev_filter
                for eid in ent.evidence_ids
                if eid in ev_by_id
            )
            if not has_doc_ev:
                continue
        if not _matches_compiled_filter(compiled_filter, props, ev_props_list):
            continue
        domain_nodes[ent.entity_id] = (ent.labels, props, ent.evidence_ids)

    # Positive domain edges.
    domain_edges: list[tuple[str, str, str, str, dict[str, Any], tuple[str, ...]]] = []
    adj: dict[str, list[tuple[str, str, str, str, dict[str, Any], tuple[str, ...]]]] = {}
    for rel in full.relationships:
        if rel.predicate_id in _STRUCTURAL_REL_TYPES or not positive_edge(rel):
            continue
        if pred_set is not None and rel.predicate_id not in pred_set:
            continue
        if rel.source_id not in domain_nodes or rel.target_id not in domain_nodes:
            continue
        r_props = rel.properties.to_dict()
        ev_props_list = [ev_props_map[eid] for eid in rel.evidence_ids if eid in ev_props_map]
        if not _matches_compiled_filter(compiled_filter, r_props, ev_props_list):
            continue
        item = (
            rel.relationship_id,
            rel.source_id,
            rel.predicate_id,
            rel.target_id,
            r_props,
            rel.evidence_ids,
        )
        domain_edges.append(item)
        adj.setdefault(rel.source_id, []).append(item)
        adj.setdefault(rel.target_id, []).append(item)

    fanout_truncated = False
    if seed_ids:
        selected_ids = {sid for sid in seed_ids if sid in domain_nodes}
        frontier = set(selected_ids)
        kept_edge_ids: set[str] = set()
        for _ in range(hops):
            if not frontier:
                break
            next_f: set[str] = set()
            for nid in sorted(frontier):
                incident = sorted(adj.get(nid, ()), key=lambda x: x[0])
                if len(incident) > fanout:
                    fanout_truncated = True
                    incident = incident[:fanout]
                for edge in incident:
                    kept_edge_ids.add(edge[0])
                    peer = edge[3] if edge[1] == nid else edge[1]
                    if peer not in selected_ids:
                        selected_ids.add(peer)
                        next_f.add(peer)
            frontier = next_f
        domain_nodes = {k: v for k, v in domain_nodes.items() if k in selected_ids}
        domain_edges = [
            e
            for e in domain_edges
            if e[1] in selected_ids
            and e[3] in selected_ids
            and (hops == 0 or e[0] in kept_edge_ids)
        ]

    del all_entities
    return domain_nodes, domain_edges, ev_by_id, fanout_truncated


def read_local_subgraph(
    graph: GestaltGraphStore,
    policy: WritePolicy,
    index_dir: Path,
    *,
    embedder: EmbeddingModel | None = None,
    ontology_fingerprint: str | None = None,
    ontology_release: OntologyRelease | None = None,
    document_id: str | None = None,
    revision_id: str | None = None,
    filters: Mapping[str, Any] | None = None,
    entity_types: Iterable[str] | None = None,
    include_subclasses: bool = True,
    labels: Iterable[str] | None = None,
    predicates: Iterable[str] | None = None,
    seed_entity_ids: Iterable[str] | None = None,
    query: str | None = None,
    query_mode: RetrievalMode = "graph",
    top_k: int = 10,
    hops: int = 1,
    fanout: int = 25,
    include_structure: bool = False,
    include_evidence: bool = True,
    limit: int = 100,
    max_edges: int = 250,
    cursor: str | None = None,
    as_of: datetime | None = None,
    valid_time: datetime | None = None,
    info_horizon: datetime | None = None,
) -> SubgraphPage:
    """Read a bounded, deterministically paginated subgraph slice."""
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("limit must be an integer between 1 and 1000")
    if type(max_edges) is not int or not 1 <= max_edges <= 2000:
        raise ValueError("max_edges must be an integer between 1 and 2000")
    if type(hops) is not int or not 0 <= hops <= 4:
        raise ValueError("hops must be an integer between 0 and 4")
    if type(fanout) is not int or not 1 <= fanout <= 500:
        raise ValueError("fanout must be an integer between 1 and 500")
    if type(top_k) is not int or top_k < 1:
        raise ValueError("top_k must be a positive integer")

    t_start = perf_counter()
    local_pin = resolve_read_point(as_of=as_of, valid_time=valid_time, info_horizon=info_horizon)
    profile = OntologyBundleMapper().profile
    commit_horizon = current_commit(graph, local_pin.point, profile.fingerprint)

    label_tuple = tuple(sorted(set(labels))) if labels is not None else None
    pred_tuple = tuple(sorted(set(predicates))) if predicates is not None else None
    type_tuple = tuple(sorted(set(entity_types))) if entity_types is not None else None
    explicit_seeds = tuple(sorted(set(seed_entity_ids))) if seed_entity_ids is not None else ()
    clean_query = query.strip() if isinstance(query, str) and query.strip() else None

    compiled_filter = compile_filter(filters)
    resolved_types = (
        resolve_entity_types(type_tuple, ontology_release, include_subclasses=include_subclasses)
        if type_tuple is not None
        else None
    )

    scope_summary = {
        "document_id": document_id,
        "revision_id": revision_id,
        "filters": dict(filters) if filters else None,
        "entity_types": list(type_tuple) if type_tuple is not None else None,
        "labels": list(label_tuple) if label_tuple is not None else None,
        "predicates": list(pred_tuple) if pred_tuple is not None else None,
        "seed_entity_ids": list(explicit_seeds) if explicit_seeds else None,
        "query": clean_query,
        "query_mode": query_mode if clean_query is not None else None,
        "hops": hops,
        "fanout": fanout,
        "limit": limit,
        "max_edges": max_edges,
        "historical": local_pin.is_historical,
    }
    query_fp = json_fingerprint(
        {
            **scope_summary,
            "include_subclasses": include_subclasses,
            "top_k": top_k,
            "valid_time": local_pin.point.valid_time.isoformat()
            if local_pin.is_historical
            else None,
            "info_horizon": (
                local_pin.point.info_horizon.isoformat() if local_pin.is_historical else None
            ),
        }
    )
    offset = (
        _decode_cursor(cursor, commit_horizon=commit_horizon, query_fp=query_fp)
        if cursor is not None
        else 0
    )

    with log_stage(
        "kb.subgraph",
        limit=limit,
        max_edges=max_edges,
        hops=hops,
        fanout=fanout,
        historical=local_pin.is_historical,
    ):
        # Resolve optional retrieval seeds via kb.retrieve() (preserving scope/index guarantees).
        seed_set: set[str] = set(explicit_seeds)
        if clean_query is not None:
            ret = retrieve_local(
                graph,
                policy,
                index_dir,
                clean_query,
                mode=query_mode,
                embedder=embedder,
                ontology_fingerprint=ontology_fingerprint,
                ontology_release=ontology_release,
                top_k=top_k,
                hops=0,
                filters=filters,
                entity_types=type_tuple,
                include_subclasses=include_subclasses,
                labels=label_tuple,
                predicates=pred_tuple,
                as_of=as_of,
                valid_time=valid_time,
                info_horizon=info_horizon,
            )
            seed_set.update(e.id for e in ret.entities)

        label_set = set(label_tuple) if label_tuple is not None else None
        pred_set = set(pred_tuple) if pred_tuple is not None else None
        has_seed_scope = bool(explicit_seeds) or clean_query is not None
        fanout_truncated = False

        if local_pin.is_historical:
            raw_nodes, raw_edges, hist_ev_map, fanout_truncated = _read_historical_subgraph(
                graph,
                policy,
                local_pin.point,
                document_id=document_id,
                revision_id=revision_id,
                compiled_filter=compiled_filter,
                resolved_types=resolved_types,
                label_set=label_set,
                pred_set=pred_set,
                seed_ids=seed_set if has_seed_scope else set(),
                hops=hops,
                fanout=fanout,
            )
            ev_cache: dict[str, SubgraphEvidence] = hist_ev_map
        else:
            raw_nodes, raw_edges, ev_cache, fanout_truncated = _read_current_subgraph(
                graph,
                document_id=document_id,
                revision_id=revision_id,
                compiled_filter=compiled_filter,
                resolved_types=resolved_types,
                label_set=label_set,
                pred_set=pred_set,
                seed_ids=seed_set,
                has_seed_scope=has_seed_scope,
                hops=hops,
                fanout=fanout,
            )

        # Compute degree within matched subgraph & sort deterministically for stable pagination.
        degree_map: dict[str, int] = {nid: 0 for nid in raw_nodes}
        for _, src, _, tgt, _, _ in raw_edges:
            if src in degree_map and tgt in degree_map:
                degree_map[src] += 1
                degree_map[tgt] += 1

        ordered_node_ids = sorted(
            raw_nodes,
            key=lambda nid: (0 if nid in seed_set else 1, -degree_map.get(nid, 0), nid),
        )
        total_matched_nodes = len(ordered_node_ids)
        page_node_ids = ordered_node_ids[offset : offset + limit]
        page_node_set = set(page_node_ids)

        # Filter edges to endpoints within this page (never emit dangling edges!).
        matched_page_edges = [
            e for e in raw_edges if e[1] in page_node_set and e[3] in page_node_set
        ]
        matched_page_edges.sort(key=lambda e: (e[2], e[1], e[3], e[0]))
        total_matched_edges = len(raw_edges)
        edges_capped = len(matched_page_edges) > max_edges
        page_raw_edges = matched_page_edges[:max_edges]

        # Hydrate evidence ONLY for returned page nodes and edges.
        referenced_eids: set[str] = set()
        for nid in page_node_ids:
            referenced_eids.update(raw_nodes[nid][2])
        for edge in page_raw_edges:
            referenced_eids.update(edge[5])

        missing_eids = [eid for eid in sorted(referenced_eids) if eid not in ev_cache]
        if missing_eids and not local_pin.is_historical:
            fetched_ev = graph.get_nodes_batch(missing_eids)
            for eid, (_, eprops) in fetched_ev.items():
                ev_cache[eid] = _raw_evidence_record(eid, eprops)

        page_nodes: list[SubgraphNode] = []
        for nid in page_node_ids:
            nlbls, nprops, neids = raw_nodes[nid]
            page_nodes.append(
                SubgraphNode(
                    id=nid,
                    labels=nlbls,
                    name=_display_name_from_props(nid, nprops),
                    class_id=nlbls[0] if nlbls else "",
                    status=_node_approval(nprops),
                    degree=degree_map.get(nid, 0),
                    is_seed=nid in seed_set,
                    evidence_ids=neids,
                    properties=_clean_props(nprops),
                )
            )

        page_edges: list[SubgraphEdge] = []
        for rid, src, pred, tgt, eprops, eeids in page_raw_edges:
            page_edges.append(
                SubgraphEdge(
                    id=rid,
                    source_id=src,
                    target_id=tgt,
                    predicate=pred,
                    status=_node_approval(eprops),
                    evidence_ids=eeids,
                    properties=_clean_props(eprops),
                )
            )

        page_ev_map = {eid: ev_cache[eid] for eid in sorted(referenced_eids) if eid in ev_cache}
        page_evidence = tuple(page_ev_map.values()) if include_evidence else ()

        struct_nodes: tuple[dict[str, Any], ...] = ()
        struct_edges: tuple[tuple[str, str, str], ...] = ()
        struct_mentions: tuple[tuple[str, str], ...] = ()
        struct_mention_ev: dict[str, tuple[str, ...]] = {}
        if include_structure and not local_pin.is_historical:
            struct_nodes, struct_edges, struct_mentions, struct_mention_ev = (
                _load_structure_for_page_current(
                    graph,
                    page_nodes,
                    page_ev_map,
                    document_id=document_id,
                    revision_id=revision_id,
                )
            )

        next_offset = offset + len(page_node_ids)
        has_more_nodes = next_offset < total_matched_nodes
        next_cursor = (
            _encode_cursor(commit_horizon=commit_horizon, query_fp=query_fp, offset=next_offset)
            if has_more_nodes
            else None
        )
        reasons: list[str] = []
        if has_more_nodes:
            reasons.append("node-page-limit")
        if edges_capped:
            reasons.append("edge-page-limit")
        if fanout_truncated:
            reasons.append("hop-fanout-limit")
        truncated = bool(reasons)
        elapsed_ms = (perf_counter() - t_start) * 1000.0
        _LOGGER.info(
            "Subgraph read finished in %.1fms: nodes=%d/%d edges=%d/%d evidence=%d "
            "truncated=%s reasons=%s",
            elapsed_ms,
            len(page_nodes),
            total_matched_nodes,
            len(page_edges),
            total_matched_edges,
            len(page_evidence),
            truncated,
            reasons,
        )
        return SubgraphPage(
            nodes=tuple(page_nodes),
            edges=tuple(page_edges),
            evidence=page_evidence,
            structure_nodes=struct_nodes,
            structure_edges=struct_edges,
            structure_mentions=struct_mentions,
            structure_mention_evidence=struct_mention_ev,
            total_matched_nodes=total_matched_nodes,
            total_matched_edges=total_matched_edges,
            returned_nodes=len(page_nodes),
            returned_edges=len(page_edges),
            truncated=truncated,
            truncation_reasons=tuple(reasons),
            next_cursor=next_cursor,
            commit_horizon=commit_horizon,
            elapsed_ms=elapsed_ms,
            scope_summary=scope_summary,
        )


_RawNodeMap = dict[str, tuple[tuple[str, ...], dict[str, Any], tuple[str, ...]]]
_RawEdgeItem = tuple[str, str, str, str, dict[str, Any], tuple[str, ...]]


def _collect_edges_between(
    graph: GestaltGraphStore,
    node_ids: set[str],
    domain_preds: list[str],
    *,
    compiled_filter: CompiledFilter,
    get_ev_props,
    via_incident: bool,
) -> list[_RawEdgeItem]:
    edges_by_id: dict[str, _RawEdgeItem] = {}
    if not node_ids or not domain_preds:
        return []
    if via_incident:
        edge_ids = [
            rid
            for nid in sorted(node_ids)
            for pred in domain_preds
            for rid in graph.incident_edge_ids(nid, pred, "out")
        ]
    else:
        edge_ids = [rid for pred in domain_preds for rid in graph.edge_ids_by_type(pred)]
    for rid in dict.fromkeys(edge_ids):
        rec = graph.get_edge_record(rid)
        if rec is None:
            continue
        src, pred, tgt, eprops = rec
        if src not in node_ids or tgt not in node_ids or not _is_positive_raw_edge(eprops):
            continue
        eeids = tuple(dict.fromkeys(eprops.get("prov_evidence_ids") or ()))
        if not compiled_filter.is_empty and not _matches_compiled_filter(
            compiled_filter, eprops, get_ev_props(eeids)
        ):
            continue
        edges_by_id[rid] = (rid, src, pred, tgt, eprops, eeids)
    return list(edges_by_id.values())


def _expand_seed_neighborhood_current(
    graph: GestaltGraphStore,
    seed_ids: set[str],
    domain_preds: list[str],
    *,
    doc_entity_allow: set[str] | None,
    admits_node,
    compiled_filter: CompiledFilter,
    get_ev_props,
    hops: int,
    fanout: int,
) -> tuple[_RawNodeMap, list[_RawEdgeItem], bool]:
    if not seed_ids:
        return {}, [], False
    nodes: _RawNodeMap = {}
    for nid, (nlbls, nprops) in graph.get_nodes_batch(sorted(seed_ids)).items():
        eids = tuple(dict.fromkeys(nprops.get("prov_evidence_ids") or ()))
        if doc_entity_allow is not None and nid not in doc_entity_allow:
            continue
        if admits_node(nlbls, nprops, eids):
            nodes[nid] = (nlbls, nprops, eids)

    edges_by_id: dict[str, _RawEdgeItem] = {}
    fanout_truncated = False
    frontier = set(nodes)
    for _ in range(hops):
        if not frontier or not domain_preds:
            break
        next_frontier: set[str] = set()
        for nid in sorted(frontier):
            inc_eids = [
                rid
                for pred in domain_preds
                for direction in ("out", "in")
                for rid in graph.incident_edge_ids(nid, pred, direction)
            ]
            unique_inc = sorted(dict.fromkeys(inc_eids))
            if len(unique_inc) > fanout:
                fanout_truncated = True
                unique_inc = unique_inc[:fanout]

            cand_peers: set[str] = set()
            parsed_edges: list[_RawEdgeItem] = []
            for rid in unique_inc:
                rec = graph.get_edge_record(rid)
                if rec is None:
                    continue
                src, pred, tgt, eprops = rec
                if not _is_positive_raw_edge(eprops):
                    continue
                eeids = tuple(dict.fromkeys(eprops.get("prov_evidence_ids") or ()))
                if not compiled_filter.is_empty and not _matches_compiled_filter(
                    compiled_filter, eprops, get_ev_props(eeids)
                ):
                    continue
                parsed_edges.append((rid, src, pred, tgt, eprops, eeids))
                peer = tgt if src == nid else src
                if peer not in nodes:
                    cand_peers.add(peer)

            if cand_peers:
                for pid, (plbls, pprops) in graph.get_nodes_batch(sorted(cand_peers)).items():
                    peids = tuple(dict.fromkeys(pprops.get("prov_evidence_ids") or ()))
                    if doc_entity_allow is not None and pid not in doc_entity_allow:
                        continue
                    if admits_node(plbls, pprops, peids):
                        nodes[pid] = (plbls, pprops, peids)
                        next_frontier.add(pid)

            for edge in parsed_edges:
                if edge[1] in nodes and edge[3] in nodes:
                    edges_by_id[edge[0]] = edge
        frontier = next_frontier

    if hops == 0 and len(nodes) > 1:
        for edge in _collect_edges_between(
            graph,
            set(nodes),
            domain_preds,
            compiled_filter=compiled_filter,
            get_ev_props=get_ev_props,
            via_incident=True,
        ):
            edges_by_id[edge[0]] = edge
    return nodes, list(edges_by_id.values()), fanout_truncated


def _read_current_subgraph(
    graph: GestaltGraphStore,
    *,
    document_id: str | None,
    revision_id: str | None,
    compiled_filter: CompiledFilter,
    resolved_types: Any,
    label_set: set[str] | None,
    pred_set: set[str] | None,
    seed_ids: set[str],
    has_seed_scope: bool,
    hops: int,
    fanout: int,
) -> tuple[_RawNodeMap, list[_RawEdgeItem], dict[str, SubgraphEvidence], bool]:
    """Bounded current-view subgraph read using GestaltDB native label/edge indexes."""
    all_rels = graph.all_relation_counts()
    domain_preds = sorted(
        p
        for p, cnt in all_rels.items()
        if cnt > 0 and p not in _STRUCTURAL_REL_TYPES and (pred_set is None or p in pred_set)
    )
    ev_cache: dict[str, SubgraphEvidence] = {}

    def _get_ev_props(eids: tuple[str, ...]) -> list[dict[str, Any]]:
        missing = [eid for eid in eids if eid not in ev_cache]
        if missing:
            for eid, (_, eprops) in graph.get_nodes_batch(missing).items():
                ev_cache[eid] = _raw_evidence_record(eid, eprops)
        return [ev_cache[eid].properties for eid in eids if eid in ev_cache]

    def _admits_node(
        labels: tuple[str, ...], props: Mapping[str, Any], eids: tuple[str, ...]
    ) -> bool:
        if not _is_domain_labels(labels) or not _is_active_raw_node(props):
            return False
        if label_set is not None and not label_set.intersection(labels):
            return False
        if resolved_types is not None:
            ont_cls = props.get("ontology_class") or props.get("class_id")
            if not (
                (isinstance(ont_cls, str) and ont_cls in resolved_types.class_ids)
                or bool(set(labels).intersection(resolved_types.labels))
            ):
                return False
        return compiled_filter.is_empty or _matches_compiled_filter(
            compiled_filter, props, _get_ev_props(eids)
        )

    doc_entity_allow: set[str] | None = None
    if document_id is not None or revision_id is not None:
        _, _, doc_entity_allow = _resolve_document_scope_current(
            graph, document_id=document_id, revision_id=revision_id
        )

    if has_seed_scope:
        nodes, edges, truncated = _expand_seed_neighborhood_current(
            graph,
            seed_ids,
            domain_preds,
            doc_entity_allow=doc_entity_allow,
            admits_node=_admits_node,
            compiled_filter=compiled_filter,
            get_ev_props=_get_ev_props,
            hops=hops,
            fanout=fanout,
        )
        return nodes, edges, ev_cache, truncated

    nodes: _RawNodeMap = {}
    if doc_entity_allow is not None:
        for nid, (nlbls, nprops) in graph.get_nodes_batch(sorted(doc_entity_allow)).items():
            eids = tuple(dict.fromkeys(nprops.get("prov_evidence_ids") or ()))
            if _admits_node(nlbls, nprops, eids):
                nodes[nid] = (nlbls, nprops, eids)
        edges = _collect_edges_between(
            graph,
            set(nodes),
            domain_preds,
            compiled_filter=compiled_filter,
            get_ev_props=_get_ev_props,
            via_incident=True,
        )
        return nodes, edges, ev_cache, False

    all_lbl_counts = graph.all_label_counts()
    target_labels = sorted(
        lbl
        for lbl, cnt in all_lbl_counts.items()
        if cnt > 0
        and lbl not in _NON_DOMAIN_LABELS
        and (label_set is None or lbl in label_set)
        and (resolved_types is None or lbl in resolved_types.labels or not resolved_types.labels)
    )
    if resolved_types is not None and resolved_types.class_ids and not target_labels:
        target_labels = sorted(
            lbl for lbl, cnt in all_lbl_counts.items() if cnt > 0 and lbl not in _NON_DOMAIN_LABELS
        )
    for lbl in target_labels:
        for nid, nlbls, nprops in graph.nodes_with_label(lbl):
            if nid not in nodes:
                eids = tuple(dict.fromkeys(nprops.get("prov_evidence_ids") or ()))
                if _admits_node(nlbls, nprops, eids):
                    nodes[nid] = (nlbls, nprops, eids)
    edges = _collect_edges_between(
        graph,
        set(nodes),
        domain_preds,
        compiled_filter=compiled_filter,
        get_ev_props=_get_ev_props,
        via_incident=False,
    )
    return nodes, edges, ev_cache, False
