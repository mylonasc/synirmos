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
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from contextvars import copy_context
from dataclasses import dataclass
from threading import Lock
from time import perf_counter
from typing import TYPE_CHECKING, Any, Literal, Self

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from ...integrations.llm_providers.base import ChatModelConfig, LLMProvider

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
from ...core.logging import get_logger, log_stage
from ...core.models import LLMSettings
from ...core.ports.extraction import ExtractionActivity, current_extraction_activity
from .common import (
    AgentCache,
    cache_key,
    check_model,
    parse_json_object,
)
from .discourse import DiscourseWindow
from .evidence_spans import evidence_span_and_quote_for, evidence_spans_and_quotes_for
from .limits import JERE_METHOD, JERE_METHOD_VERSION, JereLimits
from .parsing_context import ExposureParsingContext
from .prompts import (
    JERE_PROMPT_VERSION,
    feedback_message,
    render_known_entities,
    subject_message,
    system_message,
)
from .vocabulary import ProposerVocabulary

JERE_CACHE_NAMESPACE = "jere-neutral-v6"

_LOGGER = get_logger(__name__)


class _JereStopped(Exception):
    """No new local model or tool work should start for this observed invocation."""


class _AttemptActivity(AgentMiddleware):
    def __init__(self, activity: ExtractionActivity, index: int, limit: int) -> None:
        self._activity = activity
        self._index = index
        self._limit = limit
        self._guard = Lock()
        self._closed = False

    def _begin(self, stage: str) -> None:
        with self._guard:
            if self._closed or self._activity.should_abort():
                raise _JereStopped
            self._activity.report(stage, self._index, self._limit)

    def close(self) -> None:
        with self._guard:
            self._closed = True

    def wrap_model_call(self, request, handler):
        self._begin("jere-model-wait")
        return handler(request)

    def wrap_tool_call(self, request, handler):
        self._begin("jere-tool-running")
        return handler(request)


@dataclass(frozen=True)
class RejectedCandidate:
    """One candidate rejected during JERE translation, preserved for correction or audit."""

    kind: Literal["entity", "relation"]
    key: str
    code: str
    reason: str
    raw: dict[str, Any]


@dataclass(frozen=True)
class ProposalReport:
    """Diagnostic outcome of the last proposal."""

    cached: bool = False
    tool_steps: int = 0
    abstained: bool = False
    reason: str | None = None
    rejected: tuple[RejectedCandidate, ...] = ()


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


_GRAPH_TOOL_SIGNATURES: tuple[tuple[str, str, type[BaseModel]], ...] = (
    (
        "search_entities",
        "Search exposed entities by name, description, or ID substring.",
        _SearchArgs,
    ),
    (
        "get_entity",
        "Fetch one exposed entity by exact ID.",
        _GetArgs,
    ),
    (
        "list_relations",
        "List exposed relationships, optionally filtered by endpoint ID.",
        _ListRelationsArgs,
    ),
    (
        "neighbors",
        "List IDs adjacent to an entity, optionally filtered by predicate.",
        _NeighborsArgs,
    ),
    (
        "find_relations",
        "List exposed relationships matching optional source, target, or predicate filters.",
        _FindRelationsArgs,
    ),
)

_SUBJECT_TOOL_SIGNATURES: tuple[tuple[str, str, type[BaseModel]], ...] = (
    (
        "get_subject_excerpt",
        "Read an exact subject-text window by character offset and length.",
        _ExcerptArgs,
    ),
    (
        "search_subject_text",
        (
            "Search the subject text for an exact quote and return offsets with "
            "adjacent context for grounding."
        ),
        _SearchTextArgs,
    ),
)

_TOOL_SIGNATURES: tuple[tuple[str, str, type[BaseModel]], ...] = (
    _GRAPH_TOOL_SIGNATURES[0],
    _GRAPH_TOOL_SIGNATURES[1],
    _GRAPH_TOOL_SIGNATURES[2],
    _GRAPH_TOOL_SIGNATURES[3],
    _SUBJECT_TOOL_SIGNATURES[0],
    _SUBJECT_TOOL_SIGNATURES[1],
    _GRAPH_TOOL_SIGNATURES[4],
)


class JereExtractor:
    """Run a bounded, cached, grounded JERE proposal for one neutral operation."""

    name = JERE_METHOD
    version = JERE_METHOD_VERSION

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
        schema_fingerprint: str | None = None,
        vocabulary_fingerprint: str | None = None,
        model_revision: str | None = None,
        model_options_fingerprint: str | None = None,
    ) -> None:
        base_model_id = (
            f"{settings.provider}:{check_model(model)}" if settings.provider else check_model(model)
        )
        self.model_id = f"{base_model_id}@{model_revision}" if model_revision else base_model_id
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
        self._schema_fingerprint = schema_fingerprint
        self._vocabulary_fingerprint = vocabulary_fingerprint
        self._model_revision = model_revision
        self._model_options_fingerprint = model_options_fingerprint
        self._report = ProposalReport()
        self._invocations = 0

    def with_vocabulary(
        self,
        slice_or_vocabulary: Any,
        *,
        schema_fingerprint: str | None = None,
        vocabulary_fingerprint: str | None = None,
        known_entities: Sequence[EntityRecord] | None = None,
        known_relationships: Sequence[RelationshipRecord] | None = None,
        discourse: DiscourseWindow | None = None,
    ) -> Self:
        """Return a lightweight scoped JERE view sharing the chat model and cache."""
        from ..ontology.vocabulary import OntologySlice

        if isinstance(slice_or_vocabulary, OntologySlice):
            vocab = ProposerVocabulary(
                allowed_classes=slice_or_vocabulary.sub_schema.allowed_classes,
                allowed_predicates=slice_or_vocabulary.sub_schema.allowed_predicates,
            )
            auth_fp = schema_fingerprint or slice_or_vocabulary.parent_schema_fingerprint
            vocab_fp = vocabulary_fingerprint or slice_or_vocabulary.slice_fingerprint
        elif isinstance(slice_or_vocabulary, ProposerVocabulary):
            vocab = slice_or_vocabulary
            auth_fp = (
                schema_fingerprint if schema_fingerprint is not None else self._schema_fingerprint
            )
            vocab_fp = vocabulary_fingerprint or vocab.fingerprint
        else:
            raise TypeError("with_vocabulary expects an OntologySlice or ProposerVocabulary")

        return type(self)(
            self._model,
            self._settings,
            cache=self._cache,
            vocabulary=vocab,
            known_entities=(self._known_entities if known_entities is None else known_entities),
            known_relationships=(
                self._known_relationships if known_relationships is None else known_relationships
            ),
            discourse=self._discourse if discourse is None else discourse,
            limits=self._limits,
            schema_fingerprint=auth_fp,
            vocabulary_fingerprint=vocab_fp,
            model_revision=self._model_revision,
            model_options_fingerprint=self._model_options_fingerprint,
        )

    @classmethod
    def from_provider(
        cls,
        provider: LLMProvider[Any],
        model_config: ChatModelConfig | str | None = None,
        *,
        settings: LLMSettings | None = None,
        cache: AgentCache,
        vocabulary: ProposerVocabulary,
        known_entities: Sequence[EntityRecord] = (),
        known_relationships: Sequence[RelationshipRecord] = (),
        discourse: DiscourseWindow | None = None,
        limits: JereLimits | None = None,
        schema_fingerprint: str | None = None,
        model_revision: str | None = None,
        resolve_revision: bool = False,
    ) -> Self:
        """Construct a provider-agnostic :class:`JereExtractor` from an :class:`LLMProvider`.

        Swapping between Ollama, OpenAI, or any custom registered provider only
        requires passing a different :class:`LLMProvider` instance and model
        configuration. No network request is issued unless ``resolve_revision``
        is explicitly set to ``True``.

        Args:
            provider: Configured :class:`LLMProvider` instance (for example,
                ``OllamaProvider`` or ``OpenAIProvider``).
            model_config: Optional :class:`ChatModelConfig` or model identifier
                string. Required when ``settings`` is omitted.
            settings: Optional Synirmos :class:`LLMSettings` controlling
                ``max_attempts`` and ``prompt_version``. When omitted, default
                settings are derived from ``provider`` and ``model_config``.
            cache: File-backed :class:`AgentCache` used to avoid redundant model
                calls for identical inputs.
            vocabulary: Closed extraction vocabulary of allowed class and
                predicate identifiers.
            known_entities: Optional exposed graph entities visible to tools.
            known_relationships: Optional exposed graph relationships visible to
                tools.
            discourse: Optional rolling discourse window bound into provenance.
            limits: Optional bounded execution and output limits.
            schema_fingerprint: Optional compiled schema fingerprint verified
                against each :class:`ExtractionOperation`.
            model_revision: Optional explicit model revision identifier folded
                into ``model_id``, ``model_spec``, and cache keys.
            resolve_revision: When ``True``, calls
                ``provider.resolve_model(..., require_capability="tools")``
                explicitly to normalize the model name and capture its revision.

        Returns:
            A configured :class:`JereExtractor` backed by ``provider``.

        Raises:
            ValueError: If neither ``model_config`` nor ``settings`` is
                provided, or if ``settings.provider`` disagrees with
                ``provider.name``.
            ProviderConfigurationError: If ``model_config`` is invalid or
                ``provider`` does not support chat models.
            ProviderDependencyError: If ``provider``'s optional LangChain
                package is not installed.
        """
        from ...integrations.llm_providers.base import ChatModelConfig, ProviderConfigurationError

        if model_config is None and settings is None:
            raise ValueError("from_provider requires at least one of model_config or settings")
        if settings is not None and settings.provider and settings.provider != provider.name:
            raise ValueError(
                f"LLMSettings targets provider {settings.provider!r}, expected {provider.name!r}"
            )

        if model_config is None:
            assert settings is not None
            effective_config = ChatModelConfig.from_llm_settings(settings)
        elif isinstance(model_config, str):
            try:
                effective_config = ChatModelConfig(
                    model=model_config,
                    temperature=settings.temperature if settings is not None else 0.0,
                )
            except ValueError as exc:
                raise ProviderConfigurationError(str(exc)) from exc
        elif isinstance(model_config, ChatModelConfig):
            effective_config = model_config
        else:
            raise ProviderConfigurationError(
                f"Expected ChatModelConfig or str, got {type(model_config).__name__}"
            )

        effective_limits = limits or JereLimits()
        if (
            effective_config.timeout is None
            and effective_limits.request_timeout_seconds is not None
        ):
            effective_config = effective_config.model_copy(
                update={"timeout": effective_limits.request_timeout_seconds}
            )

        effective_revision = model_revision
        if resolve_revision:
            descriptor = provider.resolve_model(effective_config.model, require_capability="tools")
            effective_config = effective_config.model_copy(update={"model": descriptor.name})
            if effective_revision is None:
                effective_revision = descriptor.revision

        if settings is None:
            effective_settings = LLMSettings(
                provider=provider.name,
                model=effective_config.model,
                temperature=(
                    0.0 if effective_config.temperature is None else effective_config.temperature
                ),
            )
        else:
            updates: dict[str, Any] = {
                "provider": provider.name,
                "model": effective_config.model,
            }
            if effective_config.temperature is not None:
                updates["temperature"] = effective_config.temperature
            effective_settings = settings.model_copy(update=updates)

        model = provider.build_chat_model(effective_config)
        options_fingerprint = provider.chat_options_fingerprint(effective_config)
        return cls(
            model,
            effective_settings,
            cache=cache,
            vocabulary=vocabulary,
            known_entities=known_entities,
            known_relationships=known_relationships,
            discourse=discourse,
            limits=effective_limits,
            schema_fingerprint=schema_fingerprint,
            model_revision=effective_revision,
            model_options_fingerprint=options_fingerprint,
        )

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
    def known_entities(self) -> tuple[EntityRecord, ...]:
        return self._known_entities

    @property
    def known_relationships(self) -> tuple[RelationshipRecord, ...]:
        return self._known_relationships

    @property
    def has_graph_context(self) -> bool:
        """Return whether any graph entities or relationships are exposed to tools."""
        return bool(self._known_entities or self._known_relationships)

    def _active_tool_signatures(
        self, *, include_subject_tools: bool | None = None
    ) -> tuple[tuple[str, str, type[BaseModel]], ...]:
        if self._limits.max_tool_steps == 0:
            return ()
        use_graph = self.has_graph_context and self._limits.enable_graph_tools
        if include_subject_tools is None:
            use_subject = self._limits.enable_subject_tools is not False
        else:
            use_subject = include_subject_tools
        if use_graph and use_subject:
            return _TOOL_SIGNATURES
        if use_graph:
            return _GRAPH_TOOL_SIGNATURES
        if use_subject:
            return _SUBJECT_TOOL_SIGNATURES
        return ()

    @property
    def discourse(self) -> DiscourseWindow | None:
        return self._discourse

    @property
    def schema_fingerprint(self) -> str | None:
        return self._schema_fingerprint

    @property
    def vocabulary_fingerprint(self) -> str | None:
        return self._vocabulary_fingerprint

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
        payload: dict[str, Any] = {"model_id": self.model_id}
        if self._model_revision is not None:
            payload["model_revision"] = self._model_revision
        if self._model_options_fingerprint is not None:
            payload["options_fingerprint"] = self._model_options_fingerprint
        return ArtifactSpec(
            implementation=f"jere-chat:{self.model_id}",
            implementation_version="1",
            config_fingerprint=json_fingerprint(payload),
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
                {
                    "subject_tools_mode": self._limits.enable_subject_tools,
                    "tools": [
                        {
                            "name": name,
                            "description": description,
                            "params": sorted(schema.model_json_schema().get("properties", {})),
                        }
                        for name, description, schema in self._active_tool_signatures()
                    ],
                }
            ),
        )

    # -- neutral entry point --------------------------------------------------

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
        """Propose grounded candidates for ``operation``; empty means abstained."""
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("propose requires a nonblank run_id")
        if (
            self._schema_fingerprint is not None
            and operation.profile.schema_fingerprint != self._schema_fingerprint
        ):
            raise ValueError("Extraction schema fingerprint mismatch; rebuild the operation")
        if (
            self._vocabulary_fingerprint is not None
            and operation.profile.vocabulary_fingerprint not in (None, self._vocabulary_fingerprint)
        ):
            raise ValueError("Extraction vocabulary fingerprint mismatch; rebuild the operation")
        if (
            operation.profile.task.implementation == self.task_spec.implementation
            and operation.profile.task.config_fingerprint != self.task_spec.config_fingerprint
        ):
            raise ValueError(
                "Extraction profile task config differs from JereExtractor configuration; "
                "rebuild the operation"
            )
        subject = operation.subject
        if self._discourse is not None:
            self._discourse.verify_for(operation)
        self._report = ProposalReport()
        if not subject.text.strip():
            self._report = ProposalReport(abstained=True, reason="empty subject text")
            return ExtractionCandidates(operation=operation, run_id=run_id)
        if len(subject.text) > self._limits.max_context_chars:
            activity = current_extraction_activity()
            if activity is not None:
                activity.fail("jere-context-limit")
            self._report = ProposalReport(abstained=True, reason="subject exceeds context limit")
            return ExtractionCandidates(operation=operation, run_id=run_id)
        profile_limits = operation.profile.limits
        max_entities = min(self._limits.max_entities, profile_limits.max_entities)
        max_relations = min(self._limits.max_relations, profile_limits.max_relations)
        max_evidence = profile_limits.max_evidence_spans
        if max_entities == 0 or profile_limits.max_model_calls == 0 or max_evidence == 0:
            activity = current_extraction_activity()
            if activity is not None:
                activity.fail("jere-operation-limit")
            self._report = ProposalReport(abstained=True, reason="operation limits forbid output")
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
                    "schema_fingerprint": operation.profile.schema_fingerprint,
                    "entities": [item.entity_id for item in self._known_entities],
                    "relationships": [item.relationship_id for item in self._known_relationships],
                    "discourse": None if self._discourse is None else self._discourse.context_id,
                    "limits": self._limits.model_dump(mode="json"),
                    "effective_limits": {
                        "max_entities": max_entities,
                        "max_relations": max_relations,
                        "max_evidence_spans": max_evidence,
                    },
                    "max_attempts": self._settings.max_attempts,
                    **(
                        {"model_options_fingerprint": self._model_options_fingerprint}
                        if self._model_options_fingerprint is not None
                        else {}
                    ),
                }
            ),
        )
        candidates = self._cached_proposal(key, operation, run_id)
        if candidates is not None:
            self._report = ProposalReport(cached=True)
            with log_stage("extraction.jere", model=self.model_id, run_id=run_id):
                _LOGGER.info(
                    "JERE cache hit: entities=%d relations=%d",
                    len(candidates.entities),
                    len(candidates.relations),
                )
            return candidates
        return self._run_proposal(
            operation,
            run_id,
            key,
            context,
            max_entities=max_entities,
            max_relations=max_relations,
            max_evidence=max_evidence,
        )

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
        *,
        max_entities: int,
        max_relations: int,
        max_evidence: int,
    ) -> ExtractionCandidates:
        subject = operation.subject
        use_graph_tools = self.has_graph_context and self._limits.enable_graph_tools
        subject_mode = self._limits.enable_subject_tools
        use_subject_tools = (
            len(subject.text) > self._limits.max_context_chars
            if subject_mode == "auto"
            else bool(subject_mode)
        )
        tools = _tools_for(
            context,
            self._limits,
            include_graph_tools=use_graph_tools,
            include_subject_tools=use_subject_tools,
        )
        activity = current_extraction_activity()
        agent = (
            self._build_agent(tools, max_entities=max_entities, max_relations=max_relations)
            if activity is None
            else None
        )
        exposed_ids = set(operation.exposure.entity_ids)
        exposed_entities = tuple(e for e in self._known_entities if e.entity_id in exposed_ids)
        known_block = render_known_entities(
            exposed_entities,
            max_entities=self._limits.inline_known_entities,
            max_chars=self._limits.max_observation_chars,
        )
        history: list = [
            _initial_human(subject, self._limits.max_context_chars, known_block=known_block)
        ]
        reason: str | None = None
        failure: str | None = None
        tool_steps = 0
        best_partial: tuple[ExtractionCandidates, tuple[RejectedCandidate, ...], int] | None = None
        last_rejected: tuple[RejectedCandidate, ...] = ()
        timeout = self._limits.request_timeout_seconds
        tool_names = [tool.name for tool in tools]
        with log_stage("extraction.jere", model=self.model_id, run_id=run_id):
            _LOGGER.info(
                "Starting JERE proposal: subject_chars=%d max_attempts=%d "
                "max_tool_steps=%d timeout_s=%s has_graph_context=%s tools=%s",
                len(subject.text),
                self._settings.max_attempts,
                self._limits.max_tool_steps,
                f"{timeout:.1f}" if timeout is not None else "none",
                self.has_graph_context,
                ",".join(tool_names) if tool_names else "none",
            )
            for attempt in range(1, self._settings.max_attempts + 1):
                if activity is not None and activity.should_abort():
                    reason = "abort requested"
                    break
                monitor = (
                    _AttemptActivity(activity, attempt, self._settings.max_attempts)
                    if activity is not None
                    else None
                )
                if monitor is not None:
                    agent = self._build_agent(
                        tools,
                        max_entities=max_entities,
                        max_relations=max_relations,
                        monitor=monitor,
                    )
                started = perf_counter()
                _LOGGER.debug(
                    "JERE attempt %d/%d invoking agent (messages=%d)",
                    attempt,
                    self._settings.max_attempts,
                    len(history),
                )
                try:
                    self._invocations += 1
                    result = _invoke_with_timeout(
                        agent,
                        {"messages": history},
                        config={"recursion_limit": max(10, (self._limits.max_tool_steps + 3) * 4)},
                        timeout=timeout,
                    )
                except _JereStopped:
                    reason = "abort requested"
                    break
                except TimeoutError as exc:
                    elapsed_ms = (perf_counter() - started) * 1000.0
                    reason = str(exc)
                    failure = "jere-timeout"
                    _LOGGER.warning(
                        "JERE attempt %d/%d timed out after %.1fms: %s",
                        attempt,
                        self._settings.max_attempts,
                        elapsed_ms,
                        reason,
                    )
                    break
                except Exception as exc:
                    elapsed_ms = (perf_counter() - started) * 1000.0
                    reason = f"agent run failed: {exc}"
                    failure = "jere-agent-error"
                    _LOGGER.warning(
                        "JERE attempt %d/%d failed after %.1fms: %s",
                        attempt,
                        self._settings.max_attempts,
                        elapsed_ms,
                        reason,
                    )
                    history.append(feedback_message(f"Invalid model reply: {reason}."))
                    continue
                finally:
                    if monitor is not None:
                        monitor.close()
                if activity is not None:
                    if activity.should_abort():
                        reason = "abort requested"
                        break
                    activity.report("jere-validating", attempt, self._settings.max_attempts)
                elapsed_ms = (perf_counter() - started) * 1000.0
                tool_steps = _count_tool_calls(result)
                _LOGGER.info(
                    "JERE attempt %d/%d finished in %.1fms (tool_steps=%d/%d)",
                    attempt,
                    self._settings.max_attempts,
                    elapsed_ms,
                    tool_steps,
                    self._limits.max_tool_steps,
                )
                if tool_steps > self._limits.max_tool_steps:
                    reason = f"too many tool steps ({tool_steps})"
                    failure = "jere-tool-limit"
                    _LOGGER.warning("JERE abstaining: %s", reason)
                    break
                answer = _final_answer(result)
                if answer is None:
                    reason = "model returned no final answer"
                    failure = "jere-invalid-response"
                    _LOGGER.warning(
                        "JERE attempt %d/%d invalid: %s",
                        attempt,
                        self._settings.max_attempts,
                        reason,
                    )
                    history.append(feedback_message(f"Invalid proposal: {reason}."))
                    continue
                try:
                    candidates, rejected = self._translate_payload(
                        answer,
                        operation,
                        run_id,
                        max_entities=max_entities,
                        max_relations=max_relations,
                        max_evidence=max_evidence,
                    )
                except ValueError as exc:
                    reason = str(exc)
                    failure = "jere-invalid-proposal"
                    _LOGGER.warning(
                        "JERE attempt %d/%d rejected by proposal validator: %s",
                        attempt,
                        self._settings.max_attempts,
                        reason,
                    )
                    history.append(feedback_message(f"Invalid proposal: {reason}."))
                    continue
                if rejected:
                    last_rejected = rejected
                    reason = "; ".join(item.reason for item in rejected[:3])
                    failure = "jere-invalid-proposal"
                    if candidates.entities or candidates.relations:
                        best_partial = _pick_best_partial(
                            best_partial, (candidates, rejected, tool_steps)
                        )
                    if attempt < self._settings.max_attempts:
                        _LOGGER.warning(
                            "JERE attempt %d/%d had %d rejected candidate(s) "
                            "(kept %d entities, %d relations); requesting correction: %s",
                            attempt,
                            self._settings.max_attempts,
                            len(rejected),
                            len(candidates.entities),
                            len(candidates.relations),
                            reason,
                        )
                        history.append(feedback_message(_format_rejection_feedback(rejected)))
                        continue
                    break
                if not candidates.entities and not candidates.relations:
                    reason = "model abstained"
                    failure = None
                    _LOGGER.info("JERE model abstained with empty candidates")
                    break
                self._cache.store(
                    key,
                    {
                        "candidates": candidates.model_dump(
                            mode="json", exclude={"operation", "run_id"}
                        )
                    },
                )
                self._report = ProposalReport(tool_steps=tool_steps)
                _LOGGER.info(
                    "JERE proposal accepted: entities=%d relations=%d tool_steps=%d",
                    len(candidates.entities),
                    len(candidates.relations),
                    tool_steps,
                )
                return candidates
            if best_partial is not None:
                kept, rejected_items, partial_steps = best_partial
                summary = "; ".join(item.reason for item in rejected_items[:3])
                self._report = ProposalReport(
                    tool_steps=partial_steps,
                    abstained=False,
                    reason=summary,
                    rejected=rejected_items,
                )
                _LOGGER.warning(
                    "JERE accepted partial proposal: entities=%d relations=%d "
                    "rejected=%d tool_steps=%d reason=%s",
                    len(kept.entities),
                    len(kept.relations),
                    len(rejected_items),
                    partial_steps,
                    summary,
                )
                return kept
            self._report = ProposalReport(
                tool_steps=tool_steps,
                abstained=True,
                reason=reason or "no attempts made",
                rejected=last_rejected,
            )
            if activity is not None and failure is not None:
                activity.fail(failure)
            _LOGGER.warning(
                "JERE proposal abstained: reason=%s rejected=%d tool_steps=%d",
                self._report.reason,
                len(last_rejected),
                tool_steps,
            )
            return ExtractionCandidates(operation=operation, run_id=run_id)

    def _build_agent(
        self,
        tools: Sequence[StructuredTool],
        *,
        max_entities: int,
        max_relations: int,
        monitor: _AttemptActivity | None = None,
    ):
        return create_agent(
            self._model,
            list(tools),
            middleware=() if monitor is None else (monitor,),
            system_prompt=system_message(
                self._vocabulary,
                tools,
                max_entities=max_entities,
                max_relations=max_relations,
                max_tool_steps=self._limits.max_tool_steps,
            ),
        )

    # -- proposal translation -------------------------------------------------

    def _translate_payload(
        self,
        payload: dict[str, Any],
        operation: ExtractionOperation,
        run_id: str,
        *,
        max_entities: int | None = None,
        max_relations: int | None = None,
        max_evidence: int | None = None,
    ) -> tuple[ExtractionCandidates, tuple[RejectedCandidate, ...]]:
        """Translate one model object into valid candidates plus a rejected list."""
        entity_limit = self._limits.max_entities if max_entities is None else max_entities
        relation_limit = self._limits.max_relations if max_relations is None else max_relations
        evidence_limit = (
            operation.profile.limits.max_evidence_spans if max_evidence is None else max_evidence
        )
        if not isinstance(payload, dict):
            raise ValueError("proposal must be a JSON object")
        if payload.get("abstained"):
            return ExtractionCandidates(operation=operation, run_id=run_id), ()
        raw_entities = payload.get("entities", [])
        raw_relations = payload.get("relations", [])
        if not isinstance(raw_entities, list) or not isinstance(raw_relations, list):
            raise ValueError("proposal entities and relations must be lists")
        if len(raw_entities) > entity_limit:
            raise ValueError(
                f"proposal has {len(raw_entities)} entities; at most {entity_limit} allowed"
            )
        if len(raw_relations) > relation_limit:
            raise ValueError(
                f"proposal has {len(raw_relations)} relations; at most {relation_limit} allowed"
            )

        entities: list[EntityCandidate] = []
        rejected: list[RejectedCandidate] = []
        keys: set[str] = set()
        reuse_to_key: dict[str, str] = {}
        exposed_by_id = {
            e.entity_id: e
            for e in self._known_entities
            if e.entity_id in operation.exposure.entity_ids
        }
        max_occ = max(1, min(8, evidence_limit))
        for index, item in enumerate(raw_entities):
            entity, err = self._translate_entity(
                index,
                item,
                operation,
                keys=keys,
                reuse_to_key=reuse_to_key,
                exposed_by_id=exposed_by_id,
                max_occurrences=max_occ,
            )
            if err is not None:
                rejected.append(err)
            elif entity is not None:
                entities.append(entity)

        relations: list[RelationCandidate] = []
        for index, item in enumerate(raw_relations):
            relation, err = self._translate_relation(
                index, item, operation, keys=keys, reuse_to_key=reuse_to_key
            )
            if err is not None:
                rejected.append(err)
            elif relation is not None:
                relations.append(relation)

        total_evidence = sum(len(item.evidence) for item in (*entities, *relations))
        if total_evidence > evidence_limit:
            raise ValueError(
                f"proposal has {total_evidence} evidence spans; at most {evidence_limit} allowed"
            )
        return (
            ExtractionCandidates(
                operation=operation,
                run_id=run_id,
                entities=tuple(entities),
                relations=tuple(relations),
            ),
            tuple(rejected),
        )

    def _translate_entity(
        self,
        index: int,
        item: Any,
        operation: ExtractionOperation,
        *,
        keys: set[str],
        reuse_to_key: dict[str, str],
        exposed_by_id: dict[str, EntityRecord],
        max_occurrences: int,
    ) -> tuple[EntityCandidate | None, RejectedCandidate | None]:
        if not isinstance(item, dict):
            return None, RejectedCandidate(
                kind="entity",
                key=f"e{index}",
                code="invalid-candidate",
                reason=f"entity {index} must be an object",
                raw={"value": repr(item)},
            )
        key = str(item.get("key", "")).strip() or f"e{index}"
        if key in keys:
            return None, RejectedCandidate(
                kind="entity",
                key=key,
                code="duplicate-key",
                reason=f"duplicate entity key {key!r}",
                raw=dict(item),
            )
        reuse = item.get("reuse")
        if reuse is not None and (
            not isinstance(reuse, str) or reuse not in operation.exposure.entity_ids
        ):
            return None, RejectedCandidate(
                kind="entity",
                key=key,
                code="invalid-reuse",
                reason=f"entity {key!r} reuses an entity that was not exposed: {reuse!r}",
                raw=dict(item),
            )
        name, class_id = _hydrate_reused_entity(
            item, exposed_by_id.get(reuse) if isinstance(reuse, str) else None
        )
        if not isinstance(name, str) or not name.strip():
            return None, RejectedCandidate(
                kind="entity",
                key=key,
                code="invalid-candidate",
                reason=f"entity {key!r} needs a nonblank name",
                raw=dict(item),
            )
        try:
            self._vocabulary.check_class(class_id)
        except ValueError as exc:
            return None, RejectedCandidate(
                kind="entity", key=key, code="unknown-class", reason=str(exc), raw=dict(item)
            )
        quotes = item.get("evidence_quotes", [])
        if not isinstance(quotes, list) or not quotes:
            return None, RejectedCandidate(
                kind="entity",
                key=key,
                code="missing-quote",
                reason=f"entity {key!r} needs at least one evidence quote",
                raw=dict(item),
            )
        try:
            spans = self._verified_entity_spans(
                operation, key, quotes, max_occurrences=max_occurrences
            )
            candidate = EntityCandidate(
                operation_id=operation.operation_id,
                local_key=key,
                name=name,
                class_id=class_id,
                evidence=spans,
                reuse_entity_id=reuse,
                attributes=item.get("attributes", {}),
                valid_interval=item.get("valid_interval"),
            )
        except ValueError as exc:
            return None, RejectedCandidate(
                kind="entity",
                key=key,
                code=_rejection_code(str(exc)),
                reason=str(exc),
                raw=dict(item),
            )
        keys.add(key)
        if isinstance(reuse, str):
            reuse_to_key.setdefault(reuse, key)
        return candidate, None

    def _translate_relation(
        self,
        index: int,
        item: Any,
        operation: ExtractionOperation,
        *,
        keys: set[str],
        reuse_to_key: dict[str, str],
    ) -> tuple[RelationCandidate | None, RejectedCandidate | None]:
        if not isinstance(item, dict):
            return None, RejectedCandidate(
                kind="relation",
                key=f"r{index}",
                code="invalid-candidate",
                reason=f"relation {index} must be an object",
                raw={"value": repr(item)},
            )
        key = str(item.get("key", "")).strip() or f"r{index}"
        subject_key = _resolve_relation_endpoint(item.get("source"), keys, reuse_to_key)
        object_key = _resolve_relation_endpoint(item.get("target"), keys, reuse_to_key)
        if subject_key not in keys or object_key not in keys:
            missing = subject_key if subject_key not in keys else object_key
            return None, RejectedCandidate(
                kind="relation",
                key=key,
                code="dangling-endpoint",
                reason=f"relation {key!r} endpoint {missing!r} is not a declared entity key",
                raw=dict(item),
            )
        predicate_id = str(item.get("predicate_id", item.get("relation", "")))
        try:
            self._vocabulary.check_predicate(predicate_id)
        except ValueError as exc:
            return None, RejectedCandidate(
                kind="relation", key=key, code="unknown-predicate", reason=str(exc), raw=dict(item)
            )
        polarity = str(item.get("polarity", "positive")).strip().lower()
        if polarity not in ("positive", "negative"):
            return None, RejectedCandidate(
                kind="relation",
                key=key,
                code="invalid-candidate",
                reason=f"relation {key!r} has unknown polarity {polarity!r}",
                raw=dict(item),
            )
        quotes = item.get("evidence_quotes", [])
        if not isinstance(quotes, list) or not quotes:
            return None, RejectedCandidate(
                kind="relation",
                key=key,
                code="missing-quote",
                reason=f"relation {key!r} needs at least one evidence quote",
                raw=dict(item),
            )
        try:
            spans = tuple(self._verified_span(operation, key, quote) for quote in quotes)
            candidate = RelationCandidate(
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
        except ValueError as exc:
            return None, RejectedCandidate(
                kind="relation",
                key=key,
                code=_rejection_code(str(exc)),
                reason=str(exc),
                raw=dict(item),
            )
        return candidate, None

    def _candidates_from_payload(
        self,
        payload: dict[str, Any],
        operation: ExtractionOperation,
        run_id: str,
        *,
        max_entities: int | None = None,
        max_relations: int | None = None,
        max_evidence: int | None = None,
    ) -> ExtractionCandidates:
        """Translate one model object into neutral candidates (strict helper)."""
        candidates, rejected = self._translate_payload(
            payload,
            operation,
            run_id,
            max_entities=max_entities,
            max_relations=max_relations,
            max_evidence=max_evidence,
        )
        if rejected:
            raise ValueError(rejected[0].reason)
        return candidates

    def _verified_span(self, operation: ExtractionOperation, key: str, quote: Any) -> EvidenceSpan:
        if not isinstance(quote, str) or not quote:
            raise ValueError(f"candidate {key!r} needs nonblank evidence quotes")
        try:
            span, verbatim = evidence_span_and_quote_for(operation.subject, quote)
        except LookupError as exc:
            raise ValueError(f"candidate {key!r} evidence is not grounded: {exc}") from exc
        except ContentMismatchError as exc:
            raise ValueError(f"candidate {key!r} evidence mismatch: {exc}") from exc
        return EvidenceSpan(span=span, quote=verbatim, encoding=operation.subject.revision.encoding)

    def _verified_entity_spans(
        self,
        operation: ExtractionOperation,
        key: str,
        quotes: Sequence[Any],
        *,
        max_occurrences: int,
    ) -> tuple[EvidenceSpan, ...]:
        if not self._limits.allow_repeated_entity_quotes:
            return tuple(self._verified_span(operation, key, quote) for quote in quotes)
        collected: list[EvidenceSpan] = []
        seen: set[tuple[int, int]] = set()
        encoding = operation.subject.revision.encoding
        for quote in quotes:
            if not isinstance(quote, str) or not quote:
                raise ValueError(f"candidate {key!r} needs nonblank evidence quotes")
            try:
                pairs = evidence_spans_and_quotes_for(
                    operation.subject, quote, max_occurrences=max_occurrences
                )
            except LookupError as exc:
                raise ValueError(f"candidate {key!r} evidence is not grounded: {exc}") from exc
            except ContentMismatchError as exc:
                raise ValueError(f"candidate {key!r} evidence mismatch: {exc}") from exc
            for span, verbatim in pairs:
                bounds = (span.start, span.end)
                if bounds not in seen:
                    seen.add(bounds)
                    collected.append(EvidenceSpan(span=span, quote=verbatim, encoding=encoding))
        return tuple(collected)


# ---------------------------------------------------------------------------
# Prompt and rendering helpers (pure; no I/O, no model calls)
# ---------------------------------------------------------------------------


def _rejection_code(reason: str) -> str:
    lowered = reason.lower()
    if "ambiguous" in lowered:
        return "ambiguous-quote"
    if "not grounded" in lowered or "evidence mismatch" in lowered:
        return "ungrounded-quote"
    return "invalid-candidate"


def _pick_best_partial(
    current: tuple[ExtractionCandidates, tuple[RejectedCandidate, ...], int] | None,
    challenger: tuple[ExtractionCandidates, tuple[RejectedCandidate, ...], int],
) -> tuple[ExtractionCandidates, tuple[RejectedCandidate, ...], int]:
    if current is None:
        return challenger
    cur_c, cur_r, _ = current
    new_c, new_r, _ = challenger
    cur_score = (len(cur_c.entities) + len(cur_c.relations), -len(cur_r))
    new_score = (len(new_c.entities) + len(new_c.relations), -len(new_r))
    return challenger if new_score >= cur_score else current


def _format_rejection_feedback(rejected: Sequence[RejectedCandidate]) -> str:
    lines = [
        "Some candidates were rejected (fix their quotes/classes/endpoints or omit them, "
        "and return the complete corrected JSON proposal):"
    ]
    for item in rejected[:8]:
        lines.append(f"- {item.kind} {item.key} ({item.code}): {item.reason}")
    return "\n".join(lines)


def _hydrate_reused_entity(item: dict[str, Any], known: EntityRecord | None) -> tuple[Any, Any]:
    """Fill omitted ``name`` / ``class_id`` on a verified reused entity from its exposed record."""
    name = item.get("name", "")
    class_id = item.get("class_id", "")
    if known is not None:
        props = known.properties.to_dict()
        if not isinstance(name, str) or not name.strip():
            name = props.get("name", "")
        if not isinstance(class_id, str) or not class_id.strip():
            class_id = props.get("class_id") or (known.labels[0] if known.labels else "")
    return name, class_id


def _resolve_relation_endpoint(raw: Any, keys: set[str], reuse_to_key: dict[str, str]) -> str:
    """Resolve a relation endpoint key, normalizing verified ``reuse`` references."""
    if isinstance(raw, dict) and isinstance(raw.get("reuse"), str):
        return reuse_to_key.get(raw["reuse"], str(raw))
    endpoint = str(raw or "")
    if endpoint not in keys and endpoint in reuse_to_key:
        return reuse_to_key[endpoint]
    return endpoint


def _invoke_with_timeout(
    agent: Any,
    payload: dict[str, Any],
    *,
    config: dict[str, Any],
    timeout: float | None,
) -> Any:
    """Invoke a LangChain agent with an optional wall-clock request timeout.

    Propagates the active :mod:`contextvars` context (including stage logging
    context) into the worker thread when a timeout is configured. On timeout,
    the executor is shut down without blocking on a hung backend request.
    """
    if timeout is None:
        return agent.invoke(payload, config=config)
    ctx = copy_context()
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="synirmos-jere")
    future = executor.submit(ctx.run, agent.invoke, payload, config=config)
    try:
        result = future.result(timeout=timeout)
    except FuturesTimeoutError as exc:
        future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)
        raise TimeoutError(f"agent request timed out after {timeout:.1f}s") from exc
    except BaseException:
        executor.shutdown(wait=False, cancel_futures=True)
        raise
    else:
        executor.shutdown(wait=True)
        return result


def _tools_for(
    context: ExposureParsingContext,
    limits: JereLimits,
    *,
    include_graph_tools: bool = True,
    include_subject_tools: bool = True,
) -> list[StructuredTool]:
    if limits.max_tool_steps == 0 or (not include_graph_tools and not include_subject_tools):
        return []

    def search_entities(query: str, limit: int = 20) -> str:
        with log_stage("extraction.jere.tool", tool="search_entities"):
            started = perf_counter()
            found = context.search_entities(query, limit=limit)
            rendered = _render_entities(found, limits)
            _LOGGER.info(
                "search_entities(query=%r, limit=%d) -> %d matches (%d chars, %.1fms)",
                query,
                limit,
                len(found),
                len(rendered),
                (perf_counter() - started) * 1000.0,
            )
            return rendered

    def get_entity(entity_id: str) -> str:
        with log_stage("extraction.jere.tool", tool="get_entity"):
            started = perf_counter()
            found = context.get_entity(entity_id)
            rendered = _render_entities((found,) if found is not None else (), limits)
            _LOGGER.info(
                "get_entity(entity_id=%r) -> found=%s (%d chars, %.1fms)",
                entity_id,
                found is not None,
                len(rendered),
                (perf_counter() - started) * 1000.0,
            )
            return rendered

    def list_relations(entity_id: str | None = None, limit: int = 50) -> str:
        with log_stage("extraction.jere.tool", tool="list_relations"):
            started = perf_counter()
            found = context.list_relations(entity_id, limit=limit)
            rendered = _render_relations(found, limits)
            _LOGGER.info(
                "list_relations(entity_id=%r, limit=%d) -> %d matches (%d chars, %.1fms)",
                entity_id,
                limit,
                len(found),
                len(rendered),
                (perf_counter() - started) * 1000.0,
            )
            return rendered

    def neighbors(entity_id: str, relation: str | None = None) -> str:
        with log_stage("extraction.jere.tool", tool="neighbors"):
            started = perf_counter()
            found = context.neighbors(entity_id, relation)
            rendered = _render_neighbors(found, limits)
            _LOGGER.info(
                "neighbors(entity_id=%r, relation=%r) -> %d matches (%d chars, %.1fms)",
                entity_id,
                relation,
                len(found),
                len(rendered),
                (perf_counter() - started) * 1000.0,
            )
            return rendered

    def get_subject_excerpt(start: int = 0, length: int = 200) -> str:
        with log_stage("extraction.jere.tool", tool="get_subject_excerpt"):
            started = perf_counter()
            actual_start = min(max(0, start), len(context.subject_text))
            text = context.subject_excerpt(actual_start, min(length, limits.max_observation_chars))
            rendered = _render_excerpt(actual_start, text, limits)
            _LOGGER.info(
                "get_subject_excerpt(start=%d, length=%d) -> %d chars (%.1fms)",
                actual_start,
                length,
                len(rendered),
                (perf_counter() - started) * 1000.0,
            )
            return rendered

    def search_subject_text(query: str, context_chars: int = 80, limit: int = 10) -> str:
        with log_stage("extraction.jere.tool", tool="search_subject_text"):
            started = perf_counter()
            found = context.search_text(query, context_chars=context_chars, limit=limit)
            rendered = _render_text_matches(found, limits)
            _LOGGER.info(
                "search_subject_text(query=%r, limit=%d) -> %d matches (%d chars, %.1fms)",
                query,
                limit,
                len(found),
                len(rendered),
                (perf_counter() - started) * 1000.0,
            )
            return rendered

    def find_relations(
        source_id: str | None = None,
        target_id: str | None = None,
        predicate: str | None = None,
        limit: int = 50,
    ) -> str:
        with log_stage("extraction.jere.tool", tool="find_relations"):
            started = perf_counter()
            found = context.find_relations(
                source_id=source_id, target_id=target_id, predicate=predicate, limit=limit
            )
            rendered = _render_relations(found, limits)
            _LOGGER.info(
                "find_relations(source=%r, target=%r, predicate=%r) -> %d matches (%d chars, %.1fms)",
                source_id,
                target_id,
                predicate,
                len(found),
                len(rendered),
                (perf_counter() - started) * 1000.0,
            )
            return rendered

    subject_tools = (
        [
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
        ]
        if include_subject_tools
        else []
    )
    if not include_graph_tools:
        return subject_tools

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
        *subject_tools,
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


def _initial_human(
    subject: ExtractionSubject, max_context_chars: int, *, known_block: str = ""
) -> HumanMessage:
    return HumanMessage(
        content=subject_message(
            subject, max_context_chars=max_context_chars, known_entities_block=known_block
        )
    )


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
