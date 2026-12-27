"""Bounded 4-node LangChain/LangGraph agentic loop for extraction, mapping & linking.

Implements the neutral :class:`~synirmos.core.ports.extraction.Extractor` port so
it plugs directly into ``Pipeline``, ``KnowledgeBase.ingest()``, and governed
``PassageJobHandlers`` with zero parallel pipeline.

Graph topology (strictly bounded):
    seed_context -> agent_extract_and_link -> validate_and_check
        -> (done -> END | repair -> agent_extract_and_link | abstain -> END)
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, TypedDict

from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END, StateGraph

from ...core.contracts import ArtifactSpec, json_fingerprint
from ...core.extraction import (
    ClaimPolarity,
    EntityCandidate,
    EvidenceSpan,
    ExtractionCandidates,
    ExtractionOperation,
    RelationCandidate,
)
from ...core.logging import get_logger, log_stage
from ...core.ports.extraction import Extractor
from ...embeddings.hybrid import SearchMode
from ...extraction.ontology_selection import FullOntologySelector, OntologySelector
from ...extraction.prior_context import LinkMatch, LinkSuggestion
from ..ontology.vocabulary import OntologySlice
from .common import AgentCache, cache_key, check_model, parse_json_object
from .evidence_spans import evidence_span_and_quote_for, evidence_spans_and_quotes_for
from .prompts import (
    AGENTIC_LOOP_PROMPT_VERSION,
    feedback_message,
    render_known_entities,
    slice_system_message,
    subject_message,
)
from .search_tools import ExposureAccumulator, build_unified_search_tools

if TYPE_CHECKING:
    from ...retrieval.unified_search import KnowledgeSearchService

OntologyLike = Any

AGENTIC_LOOP_IMPLEMENTATION = "synirmos:processing/agentic-loop"
AGENTIC_LOOP_VERSION = "1"
AGENTIC_LOOP_CACHE_NAMESPACE = "agentic-loop-v1"
_LOGGER = get_logger(__name__)


@dataclass(frozen=True)
class AgenticLoopLimits:
    """Explicit hard bounds preventing runaway tool loops or unbounded prompts."""

    max_tool_steps: int = 8
    max_repairs: int = 2
    max_tool_output_chars: int = 2400
    max_context_chars: int = 8000
    max_known_entities: int = 20
    max_known_chars: int = 1600
    recursion_limit: int = 24
    max_entities: int = 32
    max_relations: int = 64

    def __post_init__(self) -> None:
        if self.max_tool_steps < 0:
            raise ValueError("max_tool_steps must be >= 0")
        if self.max_repairs < 0:
            raise ValueError("max_repairs must be >= 0")
        if self.recursion_limit < 4:
            raise ValueError("recursion_limit must be >= 4")
        if self.max_entities < 1 or self.max_relations < 0:
            raise ValueError("max_entities must be >= 1 and max_relations >= 0")


@dataclass(frozen=True)
class AgenticLoopReport:
    """Auditable outcome of one bounded agentic extraction+mapping+linking run."""

    cached: bool = False
    attempts: int = 0
    repairs: int = 0
    tool_steps: int = 0
    abstained: bool = False
    reason: str | None = None
    seed_slice_fingerprint: str | None = None
    exposure_fingerprint: str | None = None
    tbox_exposed_ids: tuple[str, ...] = ()
    abox_exposed_ids: tuple[str, ...] = ()
    link_suggestions: tuple[LinkSuggestion, ...] = ()
    tool_trace: tuple[dict[str, Any], ...] = ()
    prompt_chars: int = 0
    diagnostics: tuple[str, ...] = ()


class _LoopState(TypedDict, total=False):
    seed_slice: OntologySlice
    system_prompt: str
    user_prompt: str
    feedback: str | None
    attempts: int
    repairs: int
    raw_output: str
    validation_errors: list[str]
    candidates: ExtractionCandidates | None
    link_suggestions: list[LinkSuggestion]
    abstained: bool
    abstain_reason: str | None
    outcome: Literal["done", "repair", "abstain"]


def _extract_final_text(messages: Sequence[Any]) -> str:
    for msg in reversed(messages):
        if isinstance(msg, AIMessage):
            content = msg.content
            if isinstance(content, str) and content.strip():
                return content
            if isinstance(content, list):
                parts = [
                    str(block.get("text", "")) if isinstance(block, dict) else str(block)
                    for block in content
                ]
                joined = "".join(parts).strip()
                if joined:
                    return joined
    return ""


def _normalize_link_suggestions(
    suggestions: Sequence[LinkSuggestion],
    entities: Sequence[EntityCandidate],
) -> list[LinkSuggestion]:
    """Backfill mention_name/mention_class from validated entities and deduplicate by mention_key."""
    ent_by_key = {ent.local_key: ent for ent in entities}
    merged: dict[str, LinkSuggestion] = {}
    order: list[str] = []
    for sug in suggestions:
        ent = ent_by_key.get(sug.mention_key)
        mention_name = sug.mention_name
        if ent is not None and (not mention_name or mention_name == sug.mention_key):
            mention_name = ent.name
        mention_class = sug.mention_class or (ent.class_id if ent is not None else "")
        prev = merged.get(sug.mention_key)
        if prev is None:
            order.append(sug.mention_key)
            merged[sug.mention_key] = LinkSuggestion(
                mention_key=sug.mention_key,
                mention_name=mention_name,
                mention_class=mention_class,
                status=sug.status,
                candidates=sug.candidates,
                exposure_fingerprint=sug.exposure_fingerprint,
            )
            continue
        seen_ids = {m.entity_id for m in prev.candidates}
        combined_cands = list(prev.candidates) + [
            m for m in sug.candidates if m.entity_id not in seen_ids
        ]
        status = (
            "ambiguous"
            if (prev.status == "ambiguous" or sug.status == "ambiguous")
            else prev.status
        )
        merged[sug.mention_key] = LinkSuggestion(
            mention_key=prev.mention_key,
            mention_name=prev.mention_name or mention_name,
            mention_class=prev.mention_class or mention_class,
            status=status,
            candidates=tuple(combined_cands),
            exposure_fingerprint=prev.exposure_fingerprint,
        )
    return [merged[k] for k in order]


class AgenticLoopExtractor(Extractor):
    """Simple, composable 4-node LangChain/LangGraph extractor over unified search tools.

    Agents propose only (``ApprovalStatus.PROPOSED`` downstream); deterministic
    schema validation, exact byte-span grounding, exposure-receipt checks, and
    conservative entity-disambiguation rules enforce fail-closed trust boundaries.
    """

    def __init__(
        self,
        model: BaseChatModel,
        ontology: OntologyLike,
        *,
        search_service: KnowledgeSearchService | None = None,
        ontology_selector: OntologySelector | None = None,
        span_proposer: Extractor | None = None,
        limits: AgenticLoopLimits | None = None,
        ontology_mode: SearchMode = "hybrid",
        graph_mode: SearchMode = "hybrid",
        model_id: str | None = None,
        cache: AgentCache | None = None,
        active_slice: OntologySlice | None = None,
        _parent: AgenticLoopExtractor | None = None,
    ) -> None:
        check_model(model)
        self._model = model
        self._ontology = ontology
        self._schema = ontology.schema
        self._tbox = ontology.tbox
        self._search_service = search_service
        self._selector: OntologySelector = ontology_selector or FullOntologySelector()
        self._span_proposer = span_proposer
        self._limits = limits or AgenticLoopLimits()
        self._ontology_mode: SearchMode = ontology_mode
        self._graph_mode: SearchMode = graph_mode
        self._model_id = model_id or str(
            getattr(model, "model_name", getattr(model, "model", type(model).__qualname__))
        )
        self._cache = cache
        self._active_slice = active_slice
        self._parent = _parent
        self.last_report: AgenticLoopReport = AgenticLoopReport()

    def _set_report(self, report: AgenticLoopReport) -> None:
        self.last_report = report
        if self._parent is not None:
            self._parent._set_report(report)

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def vocabulary_fingerprint(self) -> str | None:
        if self._active_slice is not None:
            return self._active_slice.slice_fingerprint
        return self._selector.selector_spec.fingerprint

    @property
    def task_spec(self) -> ArtifactSpec:
        return ArtifactSpec(
            implementation=f"{AGENTIC_LOOP_IMPLEMENTATION}/task",
            implementation_version=AGENTIC_LOOP_VERSION,
            config_fingerprint=json_fingerprint(
                {
                    "ontology": self._ontology.fingerprint,
                    "selector": self._selector.selector_spec.fingerprint,
                    "limits": self._limits.__dict__,
                }
            ),
        )

    @property
    def model_spec(self) -> ArtifactSpec:
        return ArtifactSpec(
            implementation=f"{AGENTIC_LOOP_IMPLEMENTATION}/model",
            implementation_version=AGENTIC_LOOP_VERSION,
            config_fingerprint=json_fingerprint({"model_id": self._model_id}),
        )

    @property
    def prompt_spec(self) -> ArtifactSpec:
        return ArtifactSpec(
            implementation=f"{AGENTIC_LOOP_IMPLEMENTATION}/prompt",
            implementation_version=AGENTIC_LOOP_PROMPT_VERSION,
            config_fingerprint=json_fingerprint(
                {"version": AGENTIC_LOOP_PROMPT_VERSION, "mode": "compact-slice"}
            ),
        )

    @property
    def tools_spec(self) -> ArtifactSpec:
        tbox_gen = None
        if self._search_service is not None:
            try:
                tbox_gen = self._search_service._require_ontology_index().generation_id
            except Exception:
                tbox_gen = None
        return ArtifactSpec(
            implementation=f"{AGENTIC_LOOP_IMPLEMENTATION}/tools",
            implementation_version=AGENTIC_LOOP_VERSION,
            config_fingerprint=json_fingerprint(
                {
                    "has_search": self._search_service is not None,
                    "tbox_gen": tbox_gen,
                    "has_span_proposer": self._span_proposer is not None,
                    "max_tool_steps": self._limits.max_tool_steps,
                }
            ),
        )

    def with_vocabulary(self, vocabulary_slice: OntologySlice) -> AgenticLoopExtractor:
        """Return a lightweight view bound to ``vocabulary_slice`` sharing model & cache."""
        if vocabulary_slice.parent_schema_fingerprint != self._schema.fingerprint:
            raise ValueError("OntologySlice belongs to a different authoritative ExtractionSchema")
        return AgenticLoopExtractor(
            self._model,
            self._ontology,
            search_service=self._search_service,
            ontology_selector=self._selector,
            span_proposer=self._span_proposer,
            limits=self._limits,
            ontology_mode=self._ontology_mode,
            graph_mode=self._graph_mode,
            model_id=self._model_id,
            cache=self._cache,
            active_slice=vocabulary_slice,
            _parent=self,
        )

    def _resolve_class_id(self, raw: str) -> str:
        raw_s = raw.strip()
        if raw_s in self._tbox.active_classes:
            return raw_s
        by_ext = self._tbox.external_id_to_class_id.get(
            raw_s
        ) or self._tbox.external_id_to_class_id.get(raw_s.casefold())
        if by_ext is not None:
            return by_ext
        by_lbl = self._tbox.native_label_to_id.get(raw_s)
        if by_lbl is not None:
            return by_lbl
        return raw_s

    def _resolve_predicate_id(self, raw: str) -> str:
        raw_s = raw.strip()
        if raw_s in self._tbox.active_object_properties:
            return raw_s
        by_native = self._tbox.native_predicate_to_id.get(raw_s)
        if by_native is not None:
            return by_native
        prefixed = f"onto:{raw_s}"
        if prefixed in self._tbox.active_object_properties:
            return prefixed
        return raw_s

    def _parse_link_suggestions(
        self,
        raw_links: Any,
        accumulator: ExposureAccumulator,
    ) -> tuple[list[LinkSuggestion], set[str]]:
        link_suggestions: list[LinkSuggestion] = []
        ambiguous_keys: set[str] = set()
        if not isinstance(raw_links, list):
            return link_suggestions, ambiguous_keys
        for entry in raw_links:
            if not isinstance(entry, dict):
                continue
            mkey = str(entry.get("mention_key") or "").strip()
            status = str(entry.get("status") or "candidate").strip()
            if status not in ("ambiguous", "candidate", "new"):
                status = "ambiguous"
            if status == "ambiguous" and mkey:
                ambiguous_keys.add(mkey)
            matches: list[LinkMatch] = []
            for cand in entry.get("candidates") or []:
                if not isinstance(cand, dict):
                    continue
                eid = str(cand.get("entity_id") or "").strip()
                if not eid or eid not in accumulator.abox_entity_ids:
                    continue
                matches.append(
                    LinkMatch(
                        entity_id=eid,
                        name=str(cand.get("name") or eid),
                        class_id=self._resolve_class_id(str(cand.get("class_id") or "")),
                        score=float(cand.get("score", 0.5)),
                        features=("agentic-disambiguation",),
                    )
                )
            if mkey:
                link_suggestions.append(
                    LinkSuggestion(
                        mention_key=mkey,
                        mention_name=str(entry.get("mention_name") or mkey),
                        mention_class=self._resolve_class_id(str(entry.get("mention_class") or "")),
                        status=status,  # type: ignore[arg-type]
                        candidates=tuple(matches),
                        exposure_fingerprint=accumulator.fingerprint,
                    )
                )
        return link_suggestions, ambiguous_keys

    def _validate_entities(
        self,
        raw_entities: list[Any],
        operation: ExtractionOperation,
        accumulator: ExposureAccumulator,
        ambiguous_keys: set[str],
        link_suggestions: list[LinkSuggestion],
    ) -> tuple[list[EntityCandidate], dict[str, str], list[str]]:
        entities: list[EntityCandidate] = []
        entity_classes: dict[str, str] = {}
        seen_keys: set[str] = set()
        errors: list[str] = []

        for idx, item in enumerate(raw_entities):
            if not isinstance(item, dict):
                errors.append(f"entity[{idx}] must be a JSON object")
                continue
            key = str(item.get("key") or f"e{idx}").strip()
            name = str(item.get("name") or "").strip()
            raw_cls = str(item.get("class_id") or "").strip()
            quotes = item.get("evidence_quotes") or []
            if not key or key in seen_keys:
                errors.append(f"entity[{idx}] has missing or duplicate key {key!r}")
                continue
            if not name:
                errors.append(f"entity {key!r} is missing a nonblank name")
                continue
            class_id = self._resolve_class_id(raw_cls)
            try:
                self._schema.check_class(class_id)
            except ValueError as exc:
                errors.append(f"entity {key!r} class {raw_cls!r} rejected: {exc}")
                continue
            if class_id not in accumulator.tbox_term_ids:
                errors.append(
                    f"entity {key!r} class {class_id!r} was not in the seed slice or any "
                    "search_ontology/get_ontology_term tool result — call search_ontology first"
                )
                continue
            if not isinstance(quotes, list) or not quotes:
                errors.append(f"entity {key!r} must include at least one verbatim evidence_quote")
                continue
            ev_spans: list[EvidenceSpan] = []
            for quote in quotes:
                try:
                    pairs = evidence_spans_and_quotes_for(
                        operation.subject, str(quote), max_occurrences=1
                    )
                    ev_spans.extend(EvidenceSpan(span=sp, quote=qt) for sp, qt in pairs)
                except LookupError as exc:
                    errors.append(
                        f"entity {key!r} quote {quote!r} not grounded in subject text: {exc}"
                    )
            if not ev_spans:
                continue

            raw_reuse = item.get("reuse") or item.get("reuse_entity_id")
            reuse_id: str | None = None
            if isinstance(raw_reuse, str) and raw_reuse.strip():
                candidate_reuse = raw_reuse.strip()
                if candidate_reuse not in accumulator.abox_entity_ids:
                    errors.append(
                        f"entity {key!r} reuse ID {candidate_reuse!r} was never exposed by "
                        "search_graph/get_graph_entity or prior context"
                    )
                    continue
                if key in ambiguous_keys:
                    reuse_id = None
                elif candidate_reuse in operation.exposure.entity_ids:
                    reuse_id = candidate_reuse
                else:
                    reuse_id = None
                    link_suggestions.append(
                        LinkSuggestion(
                            mention_key=key,
                            mention_name=name,
                            mention_class=class_id,
                            status="candidate",
                            candidates=(
                                LinkMatch(
                                    entity_id=candidate_reuse,
                                    name=name,
                                    class_id=class_id,
                                    score=0.95,
                                    features=("agentic-tool-disambiguated",),
                                ),
                            ),
                            exposure_fingerprint=accumulator.fingerprint,
                        )
                    )

            seen_keys.add(key)
            entity_classes[key] = class_id
            entities.append(
                EntityCandidate(
                    operation_id=operation.operation_id,
                    local_key=key,
                    name=name,
                    class_id=class_id,
                    evidence=tuple(ev_spans),
                    reuse_entity_id=reuse_id,
                )
            )
        return entities, entity_classes, errors

    def _validate_relations(
        self,
        raw_relations: list[Any],
        operation: ExtractionOperation,
        accumulator: ExposureAccumulator,
        entity_classes: dict[str, str],
    ) -> tuple[list[RelationCandidate], list[str]]:
        relations: list[RelationCandidate] = []
        seen_rel_keys: set[str] = set()
        errors: list[str] = []

        for idx, item in enumerate(raw_relations):
            if not isinstance(item, dict):
                errors.append(f"relation[{idx}] must be a JSON object")
                continue
            rkey = str(item.get("key") or f"r{idx}").strip()
            src = str(item.get("source") or "").strip()
            dst = str(item.get("target") or "").strip()
            raw_pred = str(item.get("predicate_id") or "").strip()
            quotes = item.get("evidence_quotes") or []
            if not rkey or rkey in seen_rel_keys:
                errors.append(f"relation[{idx}] has missing or duplicate key {rkey!r}")
                continue
            if src not in entity_classes or dst not in entity_classes:
                errors.append(
                    f"relation {rkey!r} endpoints ({src!r}, {dst!r}) must match declared entity keys"
                )
                continue
            pred_id = self._resolve_predicate_id(raw_pred)
            try:
                self._schema.check_predicate(pred_id, entity_classes[src], entity_classes[dst])
            except ValueError as exc:
                errors.append(f"relation {rkey!r} rejected: {exc}")
                continue
            if pred_id not in accumulator.tbox_term_ids:
                errors.append(
                    f"relation {rkey!r} predicate {pred_id!r} was not exposed in seed slice or tools"
                )
                continue
            if not isinstance(quotes, list) or not quotes:
                errors.append(
                    f"relation {rkey!r} must include at least one verbatim evidence_quote"
                )
                continue
            rel_spans: list[EvidenceSpan] = []
            for quote in quotes:
                try:
                    sp, qt = evidence_span_and_quote_for(operation.subject, str(quote))
                    rel_spans.append(EvidenceSpan(span=sp, quote=qt))
                except LookupError as exc:
                    errors.append(f"relation {rkey!r} quote {quote!r} not grounded: {exc}")
            if not rel_spans:
                continue

            raw_pol = str(item.get("polarity") or "positive").strip().lower()
            polarity = ClaimPolarity.NEGATIVE if raw_pol == "negative" else ClaimPolarity.POSITIVE
            seen_rel_keys.add(rkey)
            relations.append(
                RelationCandidate(
                    operation_id=operation.operation_id,
                    local_key=rkey,
                    subject_key=src,
                    predicate_id=pred_id,
                    object_key=dst,
                    polarity=polarity,
                    evidence=tuple(rel_spans),
                )
            )
        return relations, errors

    def _validate_payload(
        self,
        raw_text: str,
        operation: ExtractionOperation,
        *,
        run_id: str,
        accumulator: ExposureAccumulator,
    ) -> tuple[ExtractionCandidates | None, list[LinkSuggestion], list[str], bool, str | None]:
        """Deterministic trust gate: parse JSON, verify exposure, schema & exact byte spans."""
        payload = parse_json_object(raw_text)
        if not isinstance(payload, dict):
            return None, [], ["response is not a valid JSON object"], False, None

        if payload.get("abstained") is True:
            reason = str(payload.get("rationale") or "agent-abstained")
            empty = ExtractionCandidates(
                operation=operation,
                run_id=run_id,
                entities=(),
                relations=(),
            )
            return empty, [], [], True, reason

        raw_entities = payload.get("entities")
        raw_relations = payload.get("relations", [])
        if not isinstance(raw_entities, list) or not isinstance(raw_relations, list):
            return None, [], ["response must contain 'entities' and 'relations' lists"], False, None
        if len(raw_entities) > min(
            self._limits.max_entities, operation.profile.limits.max_entities
        ):
            return None, [], ["entity count exceeds configured max_entities limit"], False, None
        if len(raw_relations) > min(
            self._limits.max_relations, operation.profile.limits.max_relations
        ):
            return None, [], ["relation count exceeds configured max_relations limit"], False, None

        link_suggestions, ambiguous_keys = self._parse_link_suggestions(
            payload.get("link_suggestions", []), accumulator
        )
        entities, entity_classes, ent_errors = self._validate_entities(
            raw_entities, operation, accumulator, ambiguous_keys, link_suggestions
        )
        relations, rel_errors = self._validate_relations(
            raw_relations, operation, accumulator, entity_classes
        )
        errors = [*ent_errors, *rel_errors]
        if errors:
            return None, link_suggestions, errors, False, None

        normalized_links = _normalize_link_suggestions(link_suggestions, entities)
        candidates = ExtractionCandidates(
            operation=operation,
            run_id=run_id,
            entities=tuple(entities),
            relations=tuple(relations),
        )
        return candidates, normalized_links, [], False, None

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
        """Run the bounded 4-node LangGraph loop and return grounded, schema-checked proposals."""
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("propose requires a nonblank run_id")
        if operation.profile.schema_fingerprint != self._schema.fingerprint:
            raise ValueError("Extraction schema fingerprint mismatch; rebuild the operation")

        # Deterministic cache lookup binding full operation, ontology, selector & search lineage
        ckey = cache_key(
            namespace=AGENTIC_LOOP_CACHE_NAMESPACE,
            model_id=self._model_id,
            prompt_version=AGENTIC_LOOP_PROMPT_VERSION,
            schema_version=self._schema.fingerprint,
            method=f"{AGENTIC_LOOP_IMPLEMENTATION}:{AGENTIC_LOOP_VERSION}",
            context_hash=json_fingerprint(
                {
                    "operation_id": operation.operation_id,
                    "subject_text": operation.subject.text,
                    "selector": self._selector.selector_spec.fingerprint,
                    "active_slice": (
                        self._active_slice.slice_fingerprint
                        if self._active_slice is not None
                        else None
                    ),
                    "tools": self.tools_spec.fingerprint,
                    "limits": self._limits.__dict__,
                }
            ),
        )
        if self._cache is not None:
            cached_raw = self._cache.lookup(ckey)
            if isinstance(cached_raw, dict) and "candidates" in cached_raw:
                restored = ExtractionCandidates.model_validate(cached_raw["candidates"]).model_copy(
                    update={"operation": operation, "run_id": run_id}
                )
                self._set_report(
                    AgenticLoopReport(
                        cached=True,
                        attempts=int(cached_raw.get("attempts", 0)),
                        repairs=int(cached_raw.get("repairs", 0)),
                        tool_steps=int(cached_raw.get("tool_steps", 0)),
                        abstained=bool(cached_raw.get("abstained", False)),
                        reason=cached_raw.get("reason"),
                        seed_slice_fingerprint=cached_raw.get("seed_slice_fingerprint"),
                        exposure_fingerprint=cached_raw.get("exposure_fingerprint"),
                        prompt_chars=int(cached_raw.get("prompt_chars", 0)),
                    )
                )
                return restored

        accumulator = ExposureAccumulator()
        # Pre-seed ABox accumulator from pinned operation.exposure if present
        prior_entities = []
        for ctx_exp in operation.exposure.contexts:
            for item in getattr(ctx_exp, "entities", ()):
                accumulator.add_abox(item.entity_id)
                prior_entities.append(item)

        point = operation.exposure.scope.snapshot.point
        is_synthetic_pin = operation.exposure.scope.snapshot.database_id == "local:extract"
        tool_valid_time = None if is_synthetic_pin else point.valid_time
        tool_info_horizon = None if is_synthetic_pin else point.info_horizon

        # --- Node 1: seed_context ---
        def _seed_context(state: _LoopState) -> _LoopState:
            del state
            seed_slice = (
                self._active_slice
                if self._active_slice is not None
                else self._selector.select(operation.subject.text, self._ontology)
            )
            accumulator.add_tbox(
                *(c.class_id for c in seed_slice.vocabulary.classes),
                *(p.property_id for p in seed_slice.vocabulary.properties),
            )
            tools = build_unified_search_tools(
                operation=operation,
                accumulator=accumulator,
                search_service=self._search_service,
                seed_slice=seed_slice,
                span_proposer=self._span_proposer,
                run_id=run_id,
                ontology_mode=self._ontology_mode,
                graph_mode=self._graph_mode,
                max_tool_steps=self._limits.max_tool_steps,
                max_output_chars=self._limits.max_tool_output_chars,
                valid_time=tool_valid_time,
                info_horizon=tool_info_horizon,
            )
            sys_prompt = slice_system_message(
                seed_slice,
                tools,
                max_entities=min(self._limits.max_entities, operation.profile.limits.max_entities),
                max_relations=min(
                    self._limits.max_relations, operation.profile.limits.max_relations
                ),
                max_tool_steps=self._limits.max_tool_steps,
            )
            known_block = render_known_entities(
                prior_entities,
                max_entities=self._limits.max_known_entities,
                max_chars=self._limits.max_known_chars,
            )
            usr_prompt = subject_message(
                operation.subject,
                max_context_chars=self._limits.max_context_chars,
                known_entities_block=known_block,
            )
            # Store tools reference on closure list for node 2
            bound_tools.clear()
            bound_tools.extend(tools)
            return {
                "seed_slice": seed_slice,
                "system_prompt": sys_prompt,
                "user_prompt": usr_prompt,
                "feedback": None,
                "attempts": 0,
                "repairs": 0,
                "validation_errors": [],
                "candidates": None,
                "link_suggestions": [],
                "abstained": False,
                "abstain_reason": None,
            }

        bound_tools: list[Any] = []

        # --- Node 2: agent_extract_and_link ---
        def _agent_extract_and_link(state: _LoopState) -> _LoopState:
            attempts = state.get("attempts", 0) + 1
            agent = create_agent(
                model=self._model,
                tools=bound_tools,
                system_prompt=state["system_prompt"],
            )
            messages: list[Any] = [HumanMessage(content=state["user_prompt"])]
            if state.get("feedback"):
                messages.append(HumanMessage(content=feedback_message(state["feedback"] or "")))
            response = agent.invoke(
                {"messages": messages},
                config={"recursion_limit": self._limits.recursion_limit},
            )
            out_messages = response.get("messages", ()) if isinstance(response, dict) else ()
            raw_text = _extract_final_text(out_messages)
            return {"attempts": attempts, "raw_output": raw_text}

        # --- Node 3: validate_and_check ---
        def _validate_and_check(state: _LoopState) -> _LoopState:
            candidates, links, errors, abstained, reason = self._validate_payload(
                state.get("raw_output", ""),
                operation,
                run_id=run_id,
                accumulator=accumulator,
            )
            return {
                "candidates": candidates,
                "link_suggestions": links,
                "validation_errors": errors,
                "abstained": abstained,
                "abstain_reason": reason,
            }

        # --- Node 4: repair_or_abstain ---
        def _repair_or_abstain(state: _LoopState) -> _LoopState:
            errors = state.get("validation_errors") or []
            if not errors and state.get("candidates") is not None:
                return {"outcome": "done"}
            repairs = state.get("repairs", 0)
            if repairs < self._limits.max_repairs:
                note = (
                    "Your previous JSON failed deterministic validation:\n- "
                    + "\n- ".join(errors[:6])
                    + "\nFix ONLY these issues and emit a single valid JSON object."
                )
                return {"repairs": repairs + 1, "feedback": note, "outcome": "repair"}
            empty = ExtractionCandidates(
                operation=operation,
                run_id=run_id,
                entities=(),
                relations=(),
            )
            return {
                "candidates": empty,
                "abstained": True,
                "abstain_reason": f"max-repairs-exceeded: {errors[0] if errors else 'invalid-output'}",
                "outcome": "abstain",
            }

        workflow = StateGraph(_LoopState)
        workflow.add_node("seed_context", _seed_context)
        workflow.add_node("agent_extract_and_link", _agent_extract_and_link)
        workflow.add_node("validate_and_check", _validate_and_check)
        workflow.add_node("repair_or_abstain", _repair_or_abstain)
        workflow.set_entry_point("seed_context")
        workflow.add_edge("seed_context", "agent_extract_and_link")
        workflow.add_edge("agent_extract_and_link", "validate_and_check")
        workflow.add_edge("validate_and_check", "repair_or_abstain")
        workflow.add_conditional_edges(
            "repair_or_abstain",
            lambda s: s.get("outcome", "abstain"),
            {"done": END, "repair": "agent_extract_and_link", "abstain": END},
        )
        compiled = workflow.compile()

        with log_stage("agentic.loop_extractor", run_id=run_id):
            final_state = compiled.invoke({})

        result = final_state["candidates"]
        assert result is not None
        seed_slice = final_state["seed_slice"]
        self._set_report(
            AgenticLoopReport(
                cached=False,
                attempts=int(final_state.get("attempts", 1)),
                repairs=int(final_state.get("repairs", 0)),
                tool_steps=accumulator.tool_calls,
                abstained=bool(final_state.get("abstained", False)),
                reason=final_state.get("abstain_reason"),
                seed_slice_fingerprint=seed_slice.slice_fingerprint,
                exposure_fingerprint=accumulator.fingerprint,
                tbox_exposed_ids=tuple(sorted(accumulator.tbox_term_ids)),
                abox_exposed_ids=tuple(sorted(accumulator.abox_entity_ids)),
                link_suggestions=tuple(final_state.get("link_suggestions") or ()),
                tool_trace=tuple(accumulator.tool_trace),
                prompt_chars=len(final_state.get("system_prompt", "")),
                diagnostics=tuple(final_state.get("validation_errors") or ()),
            )
        )
        if self._cache is not None:
            self._cache.store(
                ckey,
                {
                    "candidates": json.loads(result.model_dump_json()),
                    "attempts": self.last_report.attempts,
                    "repairs": self.last_report.repairs,
                    "tool_steps": self.last_report.tool_steps,
                    "abstained": self.last_report.abstained,
                    "reason": self.last_report.reason,
                    "seed_slice_fingerprint": self.last_report.seed_slice_fingerprint,
                    "exposure_fingerprint": self.last_report.exposure_fingerprint,
                    "prompt_chars": self.last_report.prompt_chars,
                },
            )
        _LOGGER.info(
            "AgenticLoopExtractor finished: entities=%d relations=%d attempts=%d repairs=%d "
            "tool_steps=%d abstained=%s prompt_chars=%d",
            len(result.entities),
            len(result.relations),
            self.last_report.attempts,
            self.last_report.repairs,
            self.last_report.tool_steps,
            self.last_report.abstained,
            self.last_report.prompt_chars,
        )
        return result
