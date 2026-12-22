"""Neutral joint entity-and-relation extraction over a tool context.

A bounded LangChain agent proposes entities and relations jointly for one
:class:`~synirmos.core.extraction.ExtractionOperation`. The provider
implements the neutral :class:`~synirmos.core.ports.extraction.Extractor`
port: proposals carry caller-local keys, closed-vocabulary classes/predicates,
polarity, and byte-verified evidence spans. It mints **no canonical IDs**,
performs **no domain/range inference**, and folds no predicate into another:
admissibility, resolution, and approval stay downstream. Unknown
classes/predicates, ungrounded endpoints, and unverifiable quotes fail the
attempt; the model gets feedback and retries, then the provider abstains with
an empty candidate set instead of inventing output.

The tool loop is LangChain's ``create_agent`` over caller-supplied
``StructuredTool`` definitions. The loop is bounded (attempts, tool steps,
context and candidate caps) and abstains instead of inventing output;
validation of the final proposal stays here so failures carry
domain-specific feedback. The model is injected and may live anywhere —
in-process, sidecar, or remote service. Cost, privacy, and transport
concerns belong to the deploying layer, not to this provider.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from ...core.contracts import ArtifactSpec, json_fingerprint
from ...core.documents import ContentMismatchError
from ...core.extraction import (
    ClaimPolarity,
    EntityCandidate,
    EvidenceSpan,
    ExtractionCandidates,
    ExtractionOperation,
    ExtractionSubject,
    RelationCandidate,
)
from ...core.graph import EntityRecord, RelationshipRecord
from ...core.models import LLMSettings
from .common import (
    AgentCache,
    cache_key,
    check_model,
    parse_json_object,
)
from .discourse import DiscourseWindow
from .evidence_spans import evidence_span_for
from .limits import JereLimits
from .parsing_context import ExposureParsingContext
from .prompts import (
    JERE_PROMPT_VERSION,
    feedback_message,
    subject_message,
    system_message,
    tool_specs,
)
from .vocabulary import ProposerVocabulary

JERE_METHOD = "jere-basic"
JERE_METHOD_VERSION = "3"
JERE_CACHE_NAMESPACE = "jere-neutral-v5"


@dataclass(frozen=True)
class ProposalReport:
    """Diagnostic outcome of the last proposal."""

    cached: bool = False
    tool_steps: int = 0
    abstained: bool = False
    reason: str | None = None


class _SearchArgs(BaseModel):
    query: str = ""
    limit: int = Field(default=20, ge=1, le=50)


class _GetArgs(BaseModel):
    entity_id: str


class _ListRelationsArgs(BaseModel):
    entity_id: str | None = None
    limit: int = Field(default=50, ge=1, le=50)


class _NeighborsArgs(BaseModel):
    entity_id: str
    relation: str | None = None


class _ExcerptArgs(BaseModel):
    start: int = Field(default=0, ge=0)
    length: int = Field(default=200, ge=1, le=4000)


class _SearchTextArgs(BaseModel):
    query: str = Field(min_length=1)
    context_chars: int = Field(default=80, ge=0, le=1000)
    limit: int = Field(default=10, ge=1, le=50)


class _FindRelationsArgs(BaseModel):
    source_id: str | None = None
    target_id: str | None = None
    predicate: str | None = None
    limit: int = Field(default=50, ge=1, le=50)


def _merge_discourse(rolling: tuple, explicit: Sequence, identity: str) -> tuple:
    """Rolling state first; explicit known records never duplicate an admitted ID."""
    seen, merged = set(), []
    for record in (*rolling, *explicit):
        key = getattr(record, identity)
        if key not in seen:
            seen.add(key)
            merged.append(record)
    return tuple(merged)


class JereExtractor:
    """Run a bounded, cached, grounded JERE proposal for one neutral operation."""

    name = "jere-basic"
    version = "3"

    def __init__(
        self,
        model: BaseChatModel,
        settings: LLMSettings,
        *,
        cache: AgentCache,
        vocabulary: ProposerVocabulary,
        known_entities: Sequence[EntityRecord] = (),
        known_relationships: Sequence[RelationshipRecord] = (),
        discourse: DiscourseWindow | None = None,
        limits: JereLimits | None = None,
    ) -> None:
        self.model_id = (
            f"{settings.provider}:{check_model(model)}" if settings.provider else check_model(model)
        )
        self._model = model
        self._settings = settings
        self._cache = cache
        self._vocabulary = vocabulary
        if discourse is not None:
            discourse = DiscourseWindow.model_validate(discourse)
        self._discourse = discourse
        self._known_entities = _merge_discourse(
            discourse.entities if discourse else (), known_entities, "entity_id"
        )
        self._known_relationships = _merge_discourse(
            discourse.relationships if discourse else (), known_relationships, "relationship_id"
        )
        self._limits = limits or JereLimits()
        self._report = ProposalReport()
        self._invocations = 0

    @property
    def invocations(self) -> int:
        return self._invocations

    @property
    def report(self) -> ProposalReport:
        return self._report

    @property
    def vocabulary(self) -> ProposerVocabulary:
        return self._vocabulary

    @property
    def limits(self) -> JereLimits:
        return self._limits

    @property
    def prompt_version(self) -> str:
        """Prompt identity bound into cache keys and attempt fingerprints."""

        return f"{self._settings.prompt_version}:{JERE_PROMPT_VERSION}"

    @property
    def max_attempts(self) -> int:
        """Retry allowance bound into cache keys and attempt fingerprints."""

        return self._settings.max_attempts

    @property
    def task_spec(self) -> ArtifactSpec:
        return ArtifactSpec(
            implementation="synirmos.processing.agentic.jere_extractor:JereExtractor",
            implementation_version=self.version,
            config_fingerprint=json_fingerprint(
                {
                    "limits": self._limits.model_dump(mode="json"),
                    "max_attempts": self.max_attempts,
                    "vocabulary": self._vocabulary.fingerprint,
                }
            ),
        )

    @property
    def model_spec(self) -> ArtifactSpec:
        return ArtifactSpec(
            implementation=f"jere-chat:{self.model_id}",
            implementation_version="1",
            config_fingerprint=json_fingerprint({"model_id": self.model_id}),
        )

    @property
    def prompt_spec(self) -> ArtifactSpec:
        return ArtifactSpec(
            implementation="synirmos.processing.agentic.prompts:system_message",
            implementation_version=self.prompt_version,
            config_fingerprint=json_fingerprint({"prompt_version": self.prompt_version}),
        )

    @property
    def tools_spec(self) -> ArtifactSpec:
        return ArtifactSpec(
            implementation="synirmos.processing.agentic.prompts:tool_specs",
            implementation_version=self.prompt_version,
            config_fingerprint=json_fingerprint(
                {"tools": [spec.model_dump(mode="json") for spec in tool_specs()]}
            ),
        )

    # -- neutral entry point --------------------------------------------------

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
        """Propose grounded candidates for ``operation``; empty means abstained."""
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("propose requires a nonblank run_id")
        subject = operation.subject
        if self._discourse is not None:
            self._discourse.verify_for(operation)
        self._report = ProposalReport()
        if not subject.text.strip():
            self._report = ProposalReport(abstained=True, reason="empty subject text")
            return ExtractionCandidates(operation=operation, run_id=run_id)
        if len(subject.text) > self._limits.max_context_chars:
            self._report = ProposalReport(abstained=True, reason="subject exceeds context limit")
            return ExtractionCandidates(operation=operation, run_id=run_id)
        context = ExposureParsingContext(
            subject, operation.exposure, self._known_entities, self._known_relationships
        )
        key = cache_key(
            namespace=JERE_CACHE_NAMESPACE,
            model_id=self.model_id,
            prompt_version=self.prompt_version,
            schema_version=self._vocabulary.fingerprint,
            method="propose",
            context_hash=json_fingerprint(
                {
                    "operation": operation.operation_id,
                    "entities": [item.entity_id for item in self._known_entities],
                    "relationships": [item.relationship_id for item in self._known_relationships],
                    "discourse": None if self._discourse is None else self._discourse.context_id,
                    "limits": self._limits.model_dump(mode="json"),
                    "max_attempts": self._settings.max_attempts,
                }
            ),
        )
        candidates = self._cached_proposal(key, operation, run_id)
        if candidates is not None:
            self._report = ProposalReport(cached=True)
            return candidates
        return self._run_proposal(operation, run_id, key, context)

    def _cached_proposal(
        self, key: str, operation: ExtractionOperation, run_id: str
    ) -> ExtractionCandidates | None:
        cached = self._cache.lookup(key)
        if cached is None:
            return None
        try:
            payload = cached["candidates"]
            candidates = ExtractionCandidates.model_validate(
                {**payload, "operation": operation, "run_id": run_id}
            )
            for item in candidates.entities:
                self._vocabulary.check_class(item.class_id)
            for item in candidates.relations:
                self._vocabulary.check_predicate(item.predicate_id)
            return candidates if candidates.entities or candidates.relations else None
        except (ValueError, TypeError, KeyError):
            return None

    def _run_proposal(
        self,
        operation: ExtractionOperation,
        run_id: str,
        key: str,
        context: ExposureParsingContext,
    ) -> ExtractionCandidates:
        agent = self._build_agent(_tools_for(context, self._limits))
        subject = operation.subject
        history: list = [_initial_human(subject, self._limits.max_context_chars)]
        reason: str | None = None
        tool_steps = 0
        for _ in range(self._settings.max_attempts):
            try:
                self._invocations += 1
                result = agent.invoke(
                    {"messages": history},
                    config={"recursion_limit": max(10, (self._limits.max_tool_steps + 3) * 4)},
                )
            except Exception as exc:
                reason = f"agent run failed: {exc}"
                history.append(feedback_message(f"Invalid model reply: {reason}."))
                continue
            tool_steps = _count_tool_calls(result)
            if tool_steps > self._limits.max_tool_steps:
                reason = f"too many tool steps ({tool_steps})"
                break
            answer = _final_answer(result)
            if answer is None:
                reason = "model returned no final answer"
                history.append(feedback_message(f"Invalid proposal: {reason}."))
                continue
            try:
                candidates = self._candidates_from_payload(answer, operation, run_id)
            except ValueError as exc:
                reason = str(exc)
                history.append(feedback_message(f"Invalid proposal: {reason}."))
                continue
            if not candidates.entities and not candidates.relations:
                reason = "model abstained"
                break
            self._cache.store(
                key,
                {"candidates": candidates.model_dump(mode="json", exclude={"operation", "run_id"})},
            )
            self._report = ProposalReport(tool_steps=tool_steps)
            return candidates
        self._report = ProposalReport(
            tool_steps=tool_steps, abstained=True, reason=reason or "no attempts made"
        )
        return ExtractionCandidates(operation=operation, run_id=run_id)

    def _build_agent(self, tools: Sequence[StructuredTool]):
        return create_agent(
            self._model,
            list(tools),
            system_prompt=system_message(
                self._vocabulary,
                tools,
                max_entities=self._limits.max_entities,
                max_relations=self._limits.max_relations,
            ),
        )

    # -- proposal translation -------------------------------------------------

    def _candidates_from_payload(
        self, payload: dict[str, Any], operation: ExtractionOperation, run_id: str
    ) -> ExtractionCandidates:
        """Translate one model object into neutral candidates; fail closed."""
        if not isinstance(payload, dict):
            raise ValueError("proposal must be a JSON object")
        if payload.get("abstained"):
            return ExtractionCandidates(operation=operation, run_id=run_id)
        raw_entities = payload.get("entities", [])
        raw_relations = payload.get("relations", [])
        if not isinstance(raw_entities, list) or not isinstance(raw_relations, list):
            raise ValueError("proposal entities and relations must be lists")
        if len(raw_entities) > self._limits.max_entities:
            raise ValueError(
                f"proposal has {len(raw_entities)} entities; "
                f"at most {self._limits.max_entities} allowed"
            )
        if len(raw_relations) > self._limits.max_relations:
            raise ValueError(
                f"proposal has {len(raw_relations)} relations; "
                f"at most {self._limits.max_relations} allowed"
            )
        entities: list[EntityCandidate] = []
        keys: set[str] = set()
        for index, item in enumerate(raw_entities):
            if not isinstance(item, dict):
                raise ValueError(f"entity {index} must be an object")
            key = str(item.get("key", "")).strip() or f"e{index}"
            if key in keys:
                raise ValueError(f"duplicate entity key {key!r}")
            keys.add(key)
            name = item.get("name", "")
            class_id = item.get("class_id", "")
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"entity {key!r} needs a nonblank name")
            self._vocabulary.check_class(class_id)
            quotes = item.get("evidence_quotes", [])
            if not isinstance(quotes, list) or not quotes:
                raise ValueError(f"entity {key!r} needs at least one evidence quote")
            spans = tuple(self._verified_span(operation, key, quote) for quote in quotes)
            reuse = item.get("reuse")
            if reuse is not None:
                if not isinstance(reuse, str) or reuse not in operation.exposure.entity_ids:
                    raise ValueError(
                        f"entity {key!r} reuses an entity that was not exposed: {reuse!r}"
                    )
            entities.append(
                EntityCandidate(
                    operation_id=operation.operation_id,
                    local_key=key,
                    name=name,
                    class_id=class_id,
                    evidence=spans,
                    reuse_entity_id=reuse,
                    attributes=item.get("attributes", {}),
                    valid_interval=item.get("valid_interval"),
                )
            )
        relations: list[RelationCandidate] = []
        for index, item in enumerate(raw_relations):
            if not isinstance(item, dict):
                raise ValueError(f"relation {index} must be an object")
            key = str(item.get("key", "")).strip() or f"r{index}"
            subject_key = str(item.get("source", ""))
            object_key = str(item.get("target", ""))
            predicate_id = str(item.get("predicate_id", item.get("relation", "")))
            if subject_key not in keys or object_key not in keys:
                missing = subject_key if subject_key not in keys else object_key
                raise ValueError(
                    f"relation {key!r} endpoint {missing!r} is not a declared entity key"
                )
            self._vocabulary.check_predicate(predicate_id)
            polarity = str(item.get("polarity", "positive")).strip().lower()
            if polarity not in ("positive", "negative"):
                raise ValueError(f"relation {key!r} has unknown polarity {polarity!r}")
            quotes = item.get("evidence_quotes", [])
            if not isinstance(quotes, list) or not quotes:
                raise ValueError(f"relation {key!r} needs at least one evidence quote")
            spans = tuple(self._verified_span(operation, key, quote) for quote in quotes)
            relations.append(
                RelationCandidate(
                    operation_id=operation.operation_id,
                    local_key=key,
                    subject_key=subject_key,
                    predicate_id=predicate_id,
                    object_key=object_key,
                    polarity=ClaimPolarity(polarity),
                    epistemic_world=item.get("epistemic_world", "world"),
                    holder_agent_id=item.get("holder_agent_id"),
                    attributes=item.get("attributes", {}),
                    valid_interval=item.get("valid_interval"),
                    evidence=spans,
                )
            )
        return ExtractionCandidates(
            operation=operation, run_id=run_id, entities=tuple(entities), relations=tuple(relations)
        )

    def _verified_span(self, operation: ExtractionOperation, key: str, quote: Any) -> EvidenceSpan:
        if not isinstance(quote, str) or not quote:
            raise ValueError(f"candidate {key!r} needs nonblank evidence quotes")
        try:
            span = evidence_span_for(operation.subject, quote)
        except LookupError as exc:
            raise ValueError(f"candidate {key!r} evidence is not grounded: {exc}") from exc
        except ContentMismatchError as exc:
            raise ValueError(f"candidate {key!r} evidence mismatch: {exc}") from exc
        return EvidenceSpan(span=span, quote=quote, encoding=operation.subject.revision.encoding)


# ---------------------------------------------------------------------------
# Prompt and rendering helpers (pure; no I/O, no model calls)
# ---------------------------------------------------------------------------


def _tools_for(context: ExposureParsingContext, limits: JereLimits) -> list[StructuredTool]:
    def search_entities(query: str, limit: int = 20) -> str:
        return _render_entities(context.search_entities(query, limit=limit), limits)

    def get_entity(entity_id: str) -> str:
        found = context.get_entity(entity_id)
        return _render_entities((found,) if found is not None else (), limits)

    def list_relations(entity_id: str | None = None, limit: int = 50) -> str:
        return _render_relations(context.list_relations(entity_id, limit=limit), limits)

    def neighbors(entity_id: str, relation: str | None = None) -> str:
        return _render_neighbors(context.neighbors(entity_id, relation), limits)

    def get_subject_excerpt(start: int = 0, length: int = 200) -> str:
        actual_start = min(max(0, start), len(context.subject_text))
        text = context.subject_excerpt(actual_start, min(length, limits.max_observation_chars))
        return _render_excerpt(actual_start, text, limits)

    def search_subject_text(query: str, context_chars: int = 80, limit: int = 10) -> str:
        found = context.search_text(query, context_chars=context_chars, limit=limit)
        return _render_text_matches(found, limits)

    def find_relations(
        source_id: str | None = None,
        target_id: str | None = None,
        predicate: str | None = None,
        limit: int = 50,
    ) -> str:
        found = context.find_relations(
            source_id=source_id, target_id=target_id, predicate=predicate, limit=limit
        )
        return _render_relations(found, limits)

    return [
        StructuredTool.from_function(
            func=search_entities,
            name="search_entities",
            description="Search exposed entities by name, description, or ID substring.",
            args_schema=_SearchArgs,
            handle_tool_errors=True,
        ),
        StructuredTool.from_function(
            func=get_entity,
            name="get_entity",
            description="Fetch one exposed entity by exact ID.",
            args_schema=_GetArgs,
            handle_tool_errors=True,
        ),
        StructuredTool.from_function(
            func=list_relations,
            name="list_relations",
            description="List exposed relationships, optionally filtered by endpoint ID.",
            args_schema=_ListRelationsArgs,
            handle_tool_errors=True,
        ),
        StructuredTool.from_function(
            func=neighbors,
            name="neighbors",
            description="List IDs adjacent to an entity, optionally filtered by predicate.",
            args_schema=_NeighborsArgs,
            handle_tool_errors=True,
        ),
        StructuredTool.from_function(
            func=get_subject_excerpt,
            name="get_subject_excerpt",
            description="Read an exact subject-text window by character offset and length.",
            args_schema=_ExcerptArgs,
            handle_tool_errors=True,
        ),
        StructuredTool.from_function(
            func=search_subject_text,
            name="search_subject_text",
            description=(
                "Search the subject text for an exact quote and return offsets with "
                "adjacent context for grounding."
            ),
            args_schema=_SearchTextArgs,
            handle_tool_errors=True,
        ),
        StructuredTool.from_function(
            func=find_relations,
            name="find_relations",
            description=(
                "List exposed relationships matching optional source, target, or predicate filters."
            ),
            args_schema=_FindRelationsArgs,
            handle_tool_errors=True,
        ),
    ]


def _final_answer(result: dict) -> dict[str, Any] | None:
    messages = result.get("messages", [])
    if messages and isinstance(message := messages[-1], AIMessage):
        if not message.tool_calls and not message.invalid_tool_calls:
            return parse_json_object(message.content)
    return None


def _count_tool_calls(result: dict) -> int:
    """Count tool calls across every agent message in one invoke result."""

    messages = result.get("messages", [])
    return sum(
        len(message.tool_calls) + len(message.invalid_tool_calls)
        for message in messages
        if isinstance(message, AIMessage)
    )


def _initial_human(subject: ExtractionSubject, max_context_chars: int) -> HumanMessage:
    return HumanMessage(content=subject_message(subject, max_context_chars=max_context_chars))


def _render_entities(found, limits: JereLimits) -> str:
    lines = [
        f"- {item.entity_id} [{item.kind}] {item.name}: {item.description}".rstrip()
        for item in found
    ]
    return "\n".join(lines)[: limits.max_observation_chars]


def _render_relations(found, limits: JereLimits) -> str:
    lines = [f"- {item.source_id} --{item.relation}--> {item.target_id}" for item in found]
    return "\n".join(lines)[: limits.max_observation_chars]


def _render_neighbors(found: Sequence[str], limits: JereLimits) -> str:
    return "\n".join(f"- {entity_id}" for entity_id in found)[: limits.max_observation_chars]


def _render_text_matches(found, limits: JereLimits) -> str:
    lines = [
        f"- [{match.start}:{match.end}] {match.quote!r} (window {match.window!r})"
        for match in found
    ]
    return "\n".join(lines)[: limits.max_observation_chars]


def _render_excerpt(start: int, text: str, limits: JereLimits) -> str:
    prefix = f"[{start}:{start + len(text)}] "
    if len(prefix) >= limits.max_observation_chars:
        return text[: limits.max_observation_chars]
    return prefix + text[: limits.max_observation_chars - len(prefix)]
