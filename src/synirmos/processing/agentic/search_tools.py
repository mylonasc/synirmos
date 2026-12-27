"""Bounded read-only LangChain StructuredTools over KnowledgeSearchService.

Wraps unified TBox + ABox hybrid+graph search, subject grounding, and optional
weight-sharing GLiNER span hints for bounded LangChain/LangGraph extraction loops.
Every tool enforces output caps and step budgets and appends exact exposed IDs
to an ``ExposureAccumulator`` for downstream trust-gate verification.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from threading import Lock
from typing import TYPE_CHECKING, Any

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from ...core.contracts import json_fingerprint
from ...core.extraction import ExtractionOperation
from ...core.ports.extraction import Extractor
from ...embeddings.hybrid import SearchMode
from ...processing.ontology.vocabulary import OntologySlice

if TYPE_CHECKING:
    from ...retrieval.unified_search import KnowledgeSearchService


@dataclass
class ExposureAccumulator:
    """Thread-safe per-run tracker of every TBox and ABox ID exposed to the agent."""

    tbox_term_ids: set[str] = field(default_factory=set)
    abox_entity_ids: set[str] = field(default_factory=set)
    tool_trace: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: int = 0
    _lock: Lock = field(default_factory=Lock, repr=False, compare=False)

    def add_tbox(self, *term_ids: str) -> None:
        with self._lock:
            for tid in term_ids:
                if tid:
                    self.tbox_term_ids.add(tid)

    def add_abox(self, *entity_ids: str) -> None:
        with self._lock:
            for eid in entity_ids:
                if eid:
                    self.abox_entity_ids.add(eid)

    def try_consume_step(self, max_steps: int, tool_name: str, args: dict[str, Any]) -> bool:
        with self._lock:
            if self.tool_calls >= max_steps:
                self.tool_trace.append(
                    {"tool": tool_name, "args": args, "status": "budget_exhausted"}
                )
                return False
            self.tool_calls += 1
            return True

    def record_trace(self, tool_name: str, args: dict[str, Any], summary: dict[str, Any]) -> None:
        with self._lock:
            self.tool_trace.append(
                {"tool": tool_name, "args": args, "status": "ok", "summary": summary}
            )

    @property
    def fingerprint(self) -> str:
        with self._lock:
            return json_fingerprint(
                {
                    "tbox": sorted(self.tbox_term_ids),
                    "abox": sorted(self.abox_entity_ids),
                }
            )


class _SearchOntologyArgs(BaseModel):
    query: str = Field(
        description="Natural-language term, synonym, or CURIE to map in the ontology"
    )
    top_k: int = Field(default=8, ge=1, le=20)
    branch: str | None = Field(
        default=None, description="Optional ancestor class ID or CURIE filter"
    )
    kind: str | None = Field(
        default=None, description="Optional 'ontology_class' or 'ontology_property'"
    )


class _GetOntologyTermArgs(BaseModel):
    identifier: str = Field(description="Canonical ontology ID, CURIE (e.g. PO:0009032), or label")


class _SearchGraphArgs(BaseModel):
    query: str = Field(
        description="Entity name, description, or phrase to search in the existing KG"
    )
    top_k: int = Field(default=5, ge=1, le=15)
    entity_types: list[str] | None = Field(
        default=None, description="Optional ontology class IDs/CURIEs to restrict KG entity types"
    )


class _GetGraphEntityArgs(BaseModel):
    entity_id: str = Field(description="Existing KG entity ID returned by search_graph")
    hops: int = Field(default=1, ge=0, le=2)


class _SearchSubjectArgs(BaseModel):
    query: str = Field(description="Exact or case-insensitive phrase to locate in the subject text")
    max_matches: int = Field(default=5, ge=1, le=10)


class _SubjectExcerptArgs(BaseModel):
    start: int = Field(default=0, ge=0)
    length: int = Field(default=300, ge=1, le=2000)


class _ProposeSpansArgs(BaseModel):
    max_hints: int = Field(default=20, ge=1, le=50)


def _cap_json(payload: Any, max_chars: int) -> str:
    rendered = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    if len(rendered) <= max_chars:
        return rendered
    return rendered[: max(0, max_chars - 32)] + '..." [truncated]'


def _budget_exceeded(max_steps: int) -> str:
    return json.dumps(
        {
            "error": "tool_budget_exhausted",
            "message": f"Reached max_tool_steps={max_steps}; emit final extraction JSON now.",
        }
    )


def build_unified_search_tools(
    *,
    operation: ExtractionOperation,
    accumulator: ExposureAccumulator,
    search_service: KnowledgeSearchService | None = None,
    seed_slice: OntologySlice | None = None,
    span_proposer: Extractor | None = None,
    run_id: str = "agentic-loop",
    ontology_mode: SearchMode = "hybrid",
    graph_mode: SearchMode = "hybrid",
    max_tool_steps: int = 8,
    max_output_chars: int = 2400,
    as_of: datetime | None = None,
    valid_time: datetime | None = None,
    info_horizon: datetime | None = None,
) -> list[StructuredTool]:
    """Build bounded read-only LangChain StructuredTools over TBox, ABox, and subject text."""
    tools: list[StructuredTool] = []
    subject_text = operation.subject.text

    if search_service is not None:
        has_tbox = False
        try:
            search_service._require_ontology_index()
            has_tbox = True
        except Exception:
            has_tbox = False

        if has_tbox:

            def _search_ontology(
                query: str,
                top_k: int = 8,
                branch: str | None = None,
                kind: str | None = None,
            ) -> str:
                args = {"query": query, "top_k": top_k, "branch": branch, "kind": kind}
                if not accumulator.try_consume_step(max_tool_steps, "search_ontology", args):
                    return _budget_exceeded(max_tool_steps)
                norm_kind = kind if kind in ("ontology_class", "ontology_property") else None
                hits, _, receipt = search_service.search_ontology(
                    query,
                    top_k=top_k,
                    mode=ontology_mode,
                    kind=norm_kind,  # type: ignore[arg-type]
                    branch=branch,
                )
                accumulator.add_tbox(*receipt.term_ids)
                compact = [
                    {
                        "id": h.term_id,
                        "external_id": h.external_id,
                        "name": h.name,
                        "kind": h.term_kind,
                        "definition": h.definition[:180],
                        "parents": list(h.parents[:3]),
                    }
                    for h in hits
                ]
                accumulator.record_trace(
                    "search_ontology",
                    args,
                    {"hits": len(compact), "receipt": receipt.fingerprint[:16]},
                )
                return _cap_json(
                    {"terms": compact, "receipt": receipt.fingerprint}, max_output_chars
                )

            def _get_ontology_term(identifier: str) -> str:
                args = {"identifier": identifier}
                if not accumulator.try_consume_step(max_tool_steps, "get_ontology_term", args):
                    return _budget_exceeded(max_tool_steps)
                card, receipt = search_service.get_ontology_term(identifier)
                accumulator.add_tbox(*receipt.term_ids)
                if card is None:
                    accumulator.record_trace("get_ontology_term", args, {"found": False})
                    return json.dumps({"found": False, "identifier": identifier})
                # Also expose parents, direct children, and relation targets returned in the card
                accumulator.add_tbox(
                    *(pid for pid, _ in card.parents),
                    *(cid for cid, _ in card.children[:10]),
                    *(tid for _, tid, _ in card.relations_out),
                )
                accumulator.record_trace(
                    "get_ontology_term",
                    args,
                    {"found": True, "term_id": card.term_id},
                )
                return _cap_json({"found": True, "term": card.to_dict()}, max_output_chars)

            tools.extend(
                [
                    StructuredTool.from_function(
                        func=_search_ontology,
                        name="search_ontology",
                        description=(
                            "Search the ontology (BM25+Dense hybrid) to map mentions to exact "
                            "canonical class/property IDs and CURIEs."
                        ),
                        args_schema=_SearchOntologyArgs,
                    ),
                    StructuredTool.from_function(
                        func=_get_ontology_term,
                        name="get_ontology_term",
                        description=(
                            "Inspect one ontology term's definition, synonyms, parents, children, "
                            "and domain/range constraints by canonical ID or CURIE."
                        ),
                        args_schema=_GetOntologyTermArgs,
                    ),
                ]
            )

        if search_service._kb is not None:

            def _search_graph(
                query: str,
                top_k: int = 5,
                entity_types: list[str] | None = None,
            ) -> str:
                args = {"query": query, "top_k": top_k, "entity_types": entity_types}
                if not accumulator.try_consume_step(max_tool_steps, "search_graph", args):
                    return _budget_exceeded(max_tool_steps)
                try:
                    ctx = search_service.search_graph(
                        query,
                        mode=graph_mode,
                        top_k=top_k,
                        hops=1,
                        entity_types=entity_types,
                        include_subclasses=True,
                        as_of=as_of,
                        valid_time=valid_time,
                        info_horizon=info_horizon,
                    )
                    visible_entities = list(ctx.entities[:top_k])
                except Exception:
                    try:
                        ctx = search_service.search_graph(
                            query,
                            mode=graph_mode,
                            top_k=top_k,
                            hops=1,
                            entity_types=entity_types,
                            include_subclasses=True,
                        )
                        visible_entities = [
                            ent
                            for ent in ctx.entities[:top_k]
                            if (
                                (as_of is None and valid_time is None and info_horizon is None)
                                or search_service.get_graph_entity(
                                    ent.id,
                                    hops=0,
                                    as_of=as_of,
                                    valid_time=valid_time,
                                    info_horizon=info_horizon,
                                )
                                is not None
                            )
                        ]
                    except Exception as exc:
                        accumulator.record_trace(
                            "search_graph", args, {"error": type(exc).__name__}
                        )
                        return json.dumps(
                            {"entities": [], "note": f"graph search unavailable: {exc}"}
                        )
                entities_out = []
                for ent in visible_entities:
                    accumulator.add_abox(ent.id)
                    entities_out.append(
                        {
                            "entity_id": ent.id,
                            "name": ent.name,
                            "labels": list(ent.labels),
                            "ontology_class": ent.properties.get("ontology_class"),
                            "score": round(ent.score, 4) if ent.score is not None else None,
                        }
                    )
                accumulator.record_trace("search_graph", args, {"entities": len(entities_out)})
                return _cap_json({"entities": entities_out}, max_output_chars)

            def _get_graph_entity(entity_id: str, hops: int = 1) -> str:
                args = {"entity_id": entity_id, "hops": hops}
                if not accumulator.try_consume_step(max_tool_steps, "get_graph_entity", args):
                    return _budget_exceeded(max_tool_steps)
                card = search_service.get_graph_entity(
                    entity_id,
                    hops=hops,
                    as_of=as_of,
                    valid_time=valid_time,
                    info_horizon=info_horizon,
                )
                if card is None:
                    accumulator.record_trace("get_graph_entity", args, {"found": False})
                    return json.dumps({"found": False, "entity_id": entity_id})
                accumulator.add_abox(card.entity_id, *(n["peer_id"] for n in card.neighbors))
                accumulator.record_trace(
                    "get_graph_entity",
                    args,
                    {"found": True, "neighbors": len(card.neighbors)},
                )
                return _cap_json({"found": True, "entity": card.to_dict()}, max_output_chars)

            tools.extend(
                [
                    StructuredTool.from_function(
                        func=_search_graph,
                        name="search_graph",
                        description=(
                            "Search existing KG entities for disambiguation and linking. "
                            "Never auto-merge on name similarity alone; inspect neighbors if unsure."
                        ),
                        args_schema=_SearchGraphArgs,
                    ),
                    StructuredTool.from_function(
                        func=_get_graph_entity,
                        name="get_graph_entity",
                        description=(
                            "Inspect an existing KG entity's properties, neighborhood, and citations "
                            "to confirm unambiguous disambiguation before reusing its ID."
                        ),
                        args_schema=_GetGraphEntityArgs,
                    ),
                ]
            )

    def _search_subject_text(query: str, max_matches: int = 5) -> str:
        args = {"query": query, "max_matches": max_matches}
        if not accumulator.try_consume_step(max_tool_steps, "search_subject_text", args):
            return _budget_exceeded(max_tool_steps)
        needle = query.strip()
        if not needle:
            return json.dumps({"matches": []})
        low_text = subject_text.casefold()
        low_needle = needle.casefold()
        matches: list[dict[str, Any]] = []
        pos = 0
        while len(matches) < max_matches:
            idx = low_text.find(low_needle, pos)
            if idx < 0:
                break
            lo = max(0, idx - 40)
            hi = min(len(subject_text), idx + len(needle) + 40)
            matches.append(
                {
                    "start": idx,
                    "end": idx + len(needle),
                    "exact": subject_text[idx : idx + len(needle)],
                    "snippet": subject_text[lo:hi],
                }
            )
            pos = idx + max(1, len(needle))
        accumulator.record_trace("search_subject_text", args, {"matches": len(matches)})
        return _cap_json({"matches": matches}, max_output_chars)

    def _get_subject_excerpt(start: int = 0, length: int = 300) -> str:
        args = {"start": start, "length": length}
        if not accumulator.try_consume_step(max_tool_steps, "get_subject_excerpt", args):
            return _budget_exceeded(max_tool_steps)
        excerpt = subject_text[start : start + length]
        accumulator.record_trace("get_subject_excerpt", args, {"chars": len(excerpt)})
        return _cap_json(
            {"start": start, "end": start + len(excerpt), "text": excerpt}, max_output_chars
        )

    tools.extend(
        [
            StructuredTool.from_function(
                func=_search_subject_text,
                name="search_subject_text",
                description="Locate exact verbatim quotes in the subject text for byte grounding.",
                args_schema=_SearchSubjectArgs,
            ),
            StructuredTool.from_function(
                func=_get_subject_excerpt,
                name="get_subject_excerpt",
                description="Read a bounded character slice of the subject text.",
                args_schema=_SubjectExcerptArgs,
            ),
        ]
    )

    if span_proposer is not None:

        def _propose_spans_gliner(max_hints: int = 20) -> str:
            args = {"max_hints": max_hints}
            if not accumulator.try_consume_step(max_tool_steps, "propose_spans_gliner", args):
                return _budget_exceeded(max_tool_steps)
            active = span_proposer
            sub_op = operation
            if seed_slice is not None and callable(getattr(span_proposer, "with_vocabulary", None)):
                active = span_proposer.with_vocabulary(seed_slice)  # type: ignore[attr-defined]
                sub_op = operation.model_copy(
                    update={
                        "profile": operation.profile.model_copy(
                            update={"vocabulary_fingerprint": seed_slice.slice_fingerprint}
                        )
                    }
                )
            proposed = active.propose(sub_op, run_id=f"{run_id}:span-hint")
            hints = [
                {
                    "text": e.name,
                    "suggested_class": e.class_id,
                    "quote": e.evidence[0].quote if e.evidence else e.name,
                }
                for e in proposed.entities[:max_hints]
            ]
            accumulator.record_trace("propose_spans_gliner", args, {"hints": len(hints)})
            return _cap_json(
                {
                    "note": "Unverified local span hints; verify quotes and map classes via search_ontology.",
                    "hints": hints,
                },
                max_output_chars,
            )

        tools.append(
            StructuredTool.from_function(
                func=_propose_spans_gliner,
                name="propose_spans_gliner",
                description=(
                    "Run fast local GLiNER/Relex span detection to get unverified candidate spans "
                    "and rough class hints for the current passage."
                ),
                args_schema=_ProposeSpansArgs,
            )
        )

    return tools
