"""Composable, scope-preserving entity linking for the extraction pipeline.

Implements the neutral :class:`~synirmos.core.ports.linking.EntityLinker` port
as a clean object-oriented hierarchy:

- :class:`BaseEntityLinker`: Abstract base class handling ``ReviewedSameAs``
  equivalence-class canonicalization, ontology class compatibility, stage
  logging, and preservation of extractor-supplied ``reuse_entity_id`` links.
- :class:`ExactNameEntityLinker`: Deterministic normalized name and alias
  matcher with same-document discourse boost.
- :class:`FuzzyNameEntityLinker`: Deterministic initial/abbreviation (e.g.,
  ``"A. Vale"`` -> ``"Ada Vale"``), token-overlap, and sequence-similarity
  matcher.
- :class:`LLMDisambiguatingEntityLinker`: Provider-agnostic LLM disambiguator
  (built from :class:`~synirmos.integrations.llm_providers.LLMProvider` or any
  LangChain ``BaseChatModel``) invoked only for ambiguous top-K candidates,
  using numbered choices instead of raw SHA-256 identifiers.
- :class:`CompositeEntityLinker`: Ordered pipeline chaining multiple linkers
  until mentions resolve or fall back to review.
- :func:`apply_link_proposals`: Trust-boundary helper that applies approved or
  high-confidence link proposals (and optional reviewer overrides) to
  :class:`~synirmos.core.extraction.ExtractionCandidates` while attaching
  verified :class:`~synirmos.core.context.ExposureSet` receipts.
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from contextvars import copy_context
from dataclasses import dataclass
from difflib import SequenceMatcher
from time import perf_counter
from typing import TYPE_CHECKING, Any, ClassVar, Self

from ..core.context import ContextRequest, ContextResult, EvidenceRecord, ExposureSet
from ..core.contracts import ArtifactSpec, json_fingerprint
from ..core.extraction import EntityCandidate, ExtractionCandidates
from ..core.graph import EntityRecord
from ..core.linking import (
    LinkCandidate,
    LinkingContext,
    LinkingPolicy,
    LinkingReport,
    LinkProposal,
    LinkStatus,
)
from ..core.logging import get_logger, log_stage
from ..core.ports.linking import EntityLinker
from .map import normalize

if TYPE_CHECKING:
    from langchain_core.language_models.chat_models import BaseChatModel

    from ..integrations.llm_providers.base import ChatModelConfig, LLMProvider

__all__ = [
    "BaseEntityLinker",
    "CompositeEntityLinker",
    "ExactNameEntityLinker",
    "FuzzyNameEntityLinker",
    "LLMDisambiguatingEntityLinker",
    "apply_link_proposals",
    "canonical_representatives",
]

_LOGGER = get_logger(__name__)
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS: frozenset[str] = frozenset(
    {"a", "an", "and", "at", "by", "for", "in", "of", "on", "the"}
)


@dataclass(frozen=True)
class _CanonicalEntry:
    """One canonical target entity aggregating active ``ReviewedSameAs`` aliases."""

    entity_id: str
    name: str
    class_id: str
    class_ids: frozenset[str]
    aliases: tuple[str, ...]
    normalized_aliases: frozenset[str]
    member_ids: frozenset[str]
    in_same_document: bool


def _entity_display_name(record: EntityRecord) -> str:
    fields = record.properties.to_dict()
    raw = fields.get("name")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return record.entity_id


def _entity_class_id(record: EntityRecord) -> str:
    fields = record.properties.to_dict()
    raw = fields.get("class_id")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    if record.labels:
        return record.labels[0]
    return "untyped"


def _extract_same_as_pairs(identity_decisions: Sequence[EntityRecord]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for record in identity_decisions:
        fields = record.properties.to_dict()
        decision = fields.get("decision")
        if not isinstance(decision, Mapping):
            continue
        left = decision.get("left_id")
        right = decision.get("right_id")
        if isinstance(left, str) and isinstance(right, str) and left.strip() and right.strip():
            pairs.append((left.strip(), right.strip()))
    return pairs


def canonical_representatives(
    known_entities: Sequence[EntityRecord],
    identity_decisions: Sequence[EntityRecord] = (),
) -> tuple[dict[str, str], dict[str, tuple[str, ...]]]:
    """Collapse active ``ReviewedSameAs`` decisions into canonical representatives.

    Args:
        known_entities: Approved entity records in the pinned scope.
        identity_decisions: Active ``ReviewedSameAs`` records in the same scope.

    Returns:
        A pair ``(rep_map, members_by_rep)`` where ``rep_map`` maps every
        absorbed entity ID to its canonical representative ID and
        ``members_by_rep`` maps each representative ID to the sorted tuple of
        member IDs present in ``known_entities``.
    """
    known_ids = {record.entity_id for record in known_entities}
    parent: dict[str, str] = {entity_id: entity_id for entity_id in known_ids}

    def find(node: str) -> str:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(left: str, right: str) -> None:
        rl, rr = find(left), find(right)
        if rl == rr:
            return
        # Deterministically prefer entities present in known_entities, then smaller ID.
        if (rl not in known_ids, rl) <= (rr not in known_ids, rr):
            parent[rr] = rl
        else:
            parent[rl] = rr

    for left, right in _extract_same_as_pairs(identity_decisions):
        union(left, right)

    groups: dict[str, list[str]] = {}
    for entity_id in sorted(known_ids):
        root = find(entity_id)
        groups.setdefault(root, []).append(entity_id)

    rep_map: dict[str, str] = {}
    members_by_rep: dict[str, tuple[str, ...]] = {}
    for members in groups.values():
        rep = members[0]
        members_by_rep[rep] = tuple(members)
        for member in members:
            if member != rep:
                rep_map[member] = rep
    return rep_map, members_by_rep


def _build_canonical_index(
    context: LinkingContext,
) -> tuple[tuple[_CanonicalEntry, ...], dict[str, str]]:
    """Build canonical target entries aggregating names/aliases across merges."""
    by_id = {record.entity_id: record for record in context.known_entities}
    rep_map, members_by_rep = canonical_representatives(
        context.known_entities, context.identity_decisions
    )
    same_doc = set(context.same_document_entity_ids)
    entries: list[_CanonicalEntry] = []
    for rep_id, members in sorted(members_by_rep.items()):
        rep_record = by_id[rep_id]
        aliases_ordered: list[str] = []
        seen_aliases: set[str] = set()
        class_ids: set[str] = set()
        for member_id in members:
            rec = by_id[member_id]
            class_ids.add(_entity_class_id(rec))
            name = _entity_display_name(rec)
            if name not in seen_aliases:
                seen_aliases.add(name)
                aliases_ordered.append(name)
            extra_aliases = rec.properties.to_dict().get("aliases")
            if isinstance(extra_aliases, (list, tuple)):
                for alias in extra_aliases:
                    if (
                        isinstance(alias, str)
                        and alias.strip()
                        and alias.strip() not in seen_aliases
                    ):
                        seen_aliases.add(alias.strip())
                        aliases_ordered.append(alias.strip())
        entries.append(
            _CanonicalEntry(
                entity_id=rep_id,
                name=_entity_display_name(rep_record),
                class_id=_entity_class_id(rep_record),
                class_ids=frozenset(class_ids),
                aliases=tuple(aliases_ordered),
                normalized_aliases=frozenset(normalize(a) for a in aliases_ordered),
                member_ids=frozenset(members),
                in_same_document=any(member_id in same_doc for member_id in members),
            )
        )
    return tuple(entries), rep_map


def _classes_compatible(
    mention_class: str,
    target_classes: frozenset[str],
    class_ancestors: Mapping[str, tuple[str, ...]],
    *,
    require_same_class: bool,
) -> bool:
    """Return whether ``mention_class`` is compatible with ``target_classes``."""
    if not require_same_class:
        return True
    if mention_class in target_classes:
        return True
    mention_anc = set(class_ancestors.get(mention_class, ()))
    for target in target_classes:
        if target in mention_anc or mention_class in class_ancestors.get(target, ()):
            return True
    return False


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.casefold())


def _is_initial_match(tokens_a: Sequence[str], tokens_b: Sequence[str]) -> bool:
    """Detect abbreviated personal/entity name matches like ``A. Vale`` <-> ``Ada Vale``."""
    if len(tokens_a) < 2 or len(tokens_b) < 2:
        return False
    if tokens_a[-1] != tokens_b[-1] or len(tokens_a[-1]) < 2:
        return False
    first_a, first_b = tokens_a[:-1], tokens_b[:-1]
    if len(first_a) != len(first_b):
        return False
    matched_initial = False
    for ta, tb in zip(first_a, first_b, strict=True):
        if ta == tb:
            continue
        if (len(ta) == 1 and tb.startswith(ta)) or (len(tb) == 1 and ta.startswith(tb)):
            matched_initial = True
            continue
        return False
    return matched_initial


def _fuzzy_alias_score(mention: str, alias: str) -> tuple[float, str]:
    """Compute a deterministic similarity score in ``[0.0, 1.0]`` and rationale."""
    norm_m = normalize(mention)
    norm_a = normalize(alias)
    if norm_m == norm_a:
        return 0.95, f"exact normalized name match ({alias!r})"
    tok_m = _tokens(norm_m)
    tok_a = _tokens(norm_a)
    if _is_initial_match(tok_m, tok_a):
        return 0.88, f"initial/surname alias match ({alias!r})"
    sig_m = {tok for tok in tok_m if tok not in _STOPWORDS and len(tok) >= 2}
    sig_a = {tok for tok in tok_a if tok not in _STOPWORDS and len(tok) >= 2}
    token_score = 0.0
    if sig_m and sig_a:
        overlap = len(sig_m & sig_a)
        if overlap:
            jaccard = overlap / len(sig_m | sig_a)
            containment = overlap / min(len(sig_m), len(sig_a))
            if containment == 1.0 and min(len(sig_m), len(sig_a)) >= 1:
                token_score = 0.62 + 0.20 * jaccard
            else:
                token_score = 0.50 + 0.30 * jaccard
    char_ratio = SequenceMatcher(None, norm_m, norm_a).ratio()
    if char_ratio >= 0.86 and len(norm_m) >= 4 and len(norm_a) >= 4:
        char_score = min(0.84, char_ratio * 0.92)
    else:
        char_score = char_ratio * 0.72
    if token_score >= char_score and token_score > 0.0:
        return round(token_score, 4), f"token/alias overlap with {alias!r}"
    return round(char_score, 4), f"surface similarity with {alias!r}"


def _decide_from_ranked(
    mention: EntityCandidate,
    ranked: Sequence[LinkCandidate],
    *,
    policy: LinkingPolicy,
    strategy: str,
) -> LinkProposal:
    """Convert ranked :class:`LinkCandidate`s into a policy-compliant :class:`LinkProposal`."""
    kept = tuple(item for item in ranked if item.score >= policy.min_candidate_score)[
        : policy.max_alternatives
    ]
    if not kept:
        return LinkProposal(
            local_key=mention.local_key,
            mention_name=mention.name,
            class_id=mention.class_id,
            status=LinkStatus.NEW,
            target_entity_id=None,
            confidence=0.0,
            strategy=strategy,
            rationale="No matching approved entity in scope; will create a new entity.",
            candidates=(),
        )
    top = kept[0]
    second = kept[1] if len(kept) > 1 else None
    margin_ok = second is None or (top.score - second.score) >= policy.ambiguity_margin
    if top.score >= policy.auto_link_threshold and margin_ok:
        return LinkProposal(
            local_key=mention.local_key,
            mention_name=mention.name,
            class_id=mention.class_id,
            status=LinkStatus.LINKED,
            target_entity_id=top.entity_id,
            confidence=top.score,
            strategy=top.strategy,
            rationale=top.rationale,
            candidates=kept,
        )
    if second is not None and not margin_ok:
        rationale = (
            f"Ambiguous between {top.name!r} ({top.score:.2f}) and "
            f"{second.name!r} ({second.score:.2f}); review or disambiguation required."
        )
    else:
        rationale = (
            f"Best candidate {top.name!r} scored {top.score:.2f} "
            f"(below auto-link threshold {policy.auto_link_threshold:.2f}); review required."
        )
    return LinkProposal(
        local_key=mention.local_key,
        mention_name=mention.name,
        class_id=mention.class_id,
        status=LinkStatus.AMBIGUOUS,
        target_entity_id=None,
        confidence=top.score,
        strategy=strategy,
        rationale=rationale,
        candidates=kept,
    )


class BaseEntityLinker(ABC):
    """Abstract base class for concrete :class:`EntityLinker` implementations.

    Subclasses implement :meth:`_link_mention` to score candidate canonical
    entities for one extracted mention. The base class provides consistent
    ``ReviewedSameAs`` canonicalization, stage logging, artifact spec
    fingerprinting, and preservation of extractor-supplied ``reuse_entity_id``.
    """

    name: ClassVar[str] = "base-linker"
    version: ClassVar[str] = "1"

    @property
    def linker_spec(self) -> ArtifactSpec:
        """Return a deterministic :class:`ArtifactSpec` describing this linker."""
        cls = type(self)
        impl = f"{cls.__module__}:{cls.__qualname__}"
        return ArtifactSpec(
            implementation=impl,
            implementation_version=self.version,
            config_fingerprint=json_fingerprint(self._spec_payload()),
        )

    def _spec_payload(self) -> dict[str, Any]:
        return {"name": self.name, "version": self.version}

    def link(self, context: LinkingContext, *, run_id: str) -> LinkingReport:
        """Propose canonical entity links for every mention in ``context``.

        Args:
            context: Pinned read-only :class:`LinkingContext`.
            run_id: Non-blank linking run identifier.

        Returns:
            A :class:`LinkingReport` with one :class:`LinkProposal` per entity
            candidate in ``context.candidates.entities``.

        Raises:
            ValueError: If ``run_id`` is blank.
        """
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("link requires a nonblank run_id")
        started = perf_counter()
        entries, rep_map = _build_canonical_index(context)
        entries_by_id = {entry.entity_id: entry for entry in entries}
        with log_stage("resolution.linking", linker=self.name, run_id=run_id):
            proposals: list[LinkProposal] = []
            for mention in context.candidates.entities:
                if context.policy.respect_existing_reuse and mention.reuse_entity_id is not None:
                    canonical_target = rep_map.get(mention.reuse_entity_id, mention.reuse_entity_id)
                    target_entry = entries_by_id.get(canonical_target)
                    candidate = (
                        (
                            LinkCandidate(
                                entity_id=canonical_target,
                                name=target_entry.name if target_entry else canonical_target,
                                class_id=(
                                    target_entry.class_id if target_entry else mention.class_id
                                ),
                                score=1.0,
                                strategy="extractor_reuse",
                                rationale="Preserved reuse link proposed by extractor.",
                                matched_aliases=target_entry.aliases if target_entry else (),
                            ),
                        )
                        if canonical_target
                        else ()
                    )
                    proposals.append(
                        LinkProposal(
                            local_key=mention.local_key,
                            mention_name=mention.name,
                            class_id=mention.class_id,
                            status=LinkStatus.PRESERVED,
                            target_entity_id=canonical_target,
                            confidence=1.0,
                            strategy="extractor_reuse",
                            rationale="Preserved existing extractor reuse_entity_id.",
                            candidates=candidate,
                        )
                    )
                    continue
                proposals.append(self._link_mention(mention, entries, context))
            report = LinkingReport(
                operation_id=context.candidates.operation.operation_id,
                run_id=run_id,
                linker_spec=self.linker_spec,
                proposals=tuple(proposals),
                equivalence_classes=rep_map,
            )
            _LOGGER.info(
                "Entity linking (%s) finished in %.1fms: mentions=%d linked=%d ambiguous=%d new=%d",
                self.name,
                (perf_counter() - started) * 1000.0,
                len(proposals),
                report.linked_count,
                report.ambiguous_count,
                report.new_count,
            )
            return report

    @abstractmethod
    def _link_mention(
        self,
        mention: EntityCandidate,
        entries: tuple[_CanonicalEntry, ...],
        context: LinkingContext,
    ) -> LinkProposal:
        """Score and decide linking for one mention against canonical entries."""


class ExactNameEntityLinker(BaseEntityLinker):
    """Deterministic normalized name & alias linker with class compatibility.

    Matches mentions whose normalized surface form equals any canonical name or
    merged ``ReviewedSameAs`` alias of an approved entity of compatible class.
    Applies ``policy.same_document_boost`` when the target already appears in
    an earlier chunk of the same document.
    """

    name: ClassVar[str] = "exact_name"
    version: ClassVar[str] = "1"

    def _link_mention(
        self,
        mention: EntityCandidate,
        entries: tuple[_CanonicalEntry, ...],
        context: LinkingContext,
    ) -> LinkProposal:
        norm_mention = normalize(mention.name)
        policy = context.policy
        scored: list[LinkCandidate] = []
        for entry in entries:
            if not _classes_compatible(
                mention.class_id,
                entry.class_ids,
                context.class_ancestors,
                require_same_class=policy.require_same_class,
            ):
                continue
            if norm_mention not in entry.normalized_aliases:
                continue
            score = min(1.0, 0.95 + (policy.same_document_boost if entry.in_same_document else 0.0))
            parts = [f"exact normalized match with {entry.name!r} ({entry.class_id})"]
            if entry.in_same_document:
                parts.append("same document")
            if len(entry.member_ids) > 1:
                parts.append(f"{len(entry.member_ids)} merged records")
            scored.append(
                LinkCandidate(
                    entity_id=entry.entity_id,
                    name=entry.name,
                    class_id=entry.class_id,
                    score=round(score, 4),
                    strategy=self.name,
                    rationale="; ".join(parts),
                    matched_aliases=entry.aliases,
                )
            )
        scored.sort(key=lambda item: (-item.score, item.entity_id))
        return _decide_from_ranked(mention, scored, policy=policy, strategy=self.name)


class FuzzyNameEntityLinker(BaseEntityLinker):
    """Deterministic alias, initial, token-overlap, and surface-similarity linker.

    Handles common cross-document name variations without requiring an LLM or
    embedding server — for example, ``"A. Vale"`` -> ``"Ada Vale"``, partial
    token overlap, and close spelling variants — while marking ambiguous or
    sub-threshold matches for review or downstream LLM disambiguation.
    """

    name: ClassVar[str] = "fuzzy_name"
    version: ClassVar[str] = "1"

    def _link_mention(
        self,
        mention: EntityCandidate,
        entries: tuple[_CanonicalEntry, ...],
        context: LinkingContext,
    ) -> LinkProposal:
        policy = context.policy
        scored: list[LinkCandidate] = []
        for entry in entries:
            if not _classes_compatible(
                mention.class_id,
                entry.class_ids,
                context.class_ancestors,
                require_same_class=policy.require_same_class,
            ):
                continue
            best_score = 0.0
            best_reason = ""
            for alias in entry.aliases:
                raw_score, reason = _fuzzy_alias_score(mention.name, alias)
                if raw_score > best_score:
                    best_score = raw_score
                    best_reason = reason
            if best_score < policy.min_candidate_score:
                continue
            boosted = min(
                1.0,
                best_score + (policy.same_document_boost if entry.in_same_document else 0.0),
            )
            rationale = best_reason + ("; same document" if entry.in_same_document else "")
            scored.append(
                LinkCandidate(
                    entity_id=entry.entity_id,
                    name=entry.name,
                    class_id=entry.class_id,
                    score=round(boosted, 4),
                    strategy=self.name,
                    rationale=rationale,
                    matched_aliases=entry.aliases,
                )
            )
        scored.sort(key=lambda item: (-item.score, item.entity_id))
        return _decide_from_ranked(mention, scored, policy=policy, strategy=self.name)


def _invoke_chat_with_timeout(
    model: BaseChatModel,
    messages: list[Any],
    *,
    timeout: float | None,
) -> Any:
    if timeout is None:
        return model.invoke(messages)
    ctx = copy_context()
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="synirmos-linker")
    future = executor.submit(ctx.run, model.invoke, messages)
    try:
        result = future.result(timeout=timeout)
    except FuturesTimeoutError as exc:
        future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)
        raise TimeoutError(f"LLM disambiguation timed out after {timeout:.1f}s") from exc
    except BaseException:
        executor.shutdown(wait=False, cancel_futures=True)
        raise
    else:
        executor.shutdown(wait=True)
        return result


def _parse_json_reply(content: Any) -> dict[str, Any] | None:
    if isinstance(content, list):
        parts = [item.get("text", "") if isinstance(item, dict) else str(item) for item in content]
        text = "".join(parts)
    else:
        text = str(content)
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", cleaned).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(cleaned[start : end + 1])
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


class LLMDisambiguatingEntityLinker(BaseEntityLinker):
    """Provider-agnostic LLM disambiguator for ambiguous entity-link candidates.

    Rather than asking an extraction model to copy opaque SHA-256 IDs via tools,
    this linker presents a bounded numbered menu ``[1..K, NEW]`` of candidate
    canonical entities alongside the mention's evidence quotes and asks the
    configured chat model for a single structured JSON choice.

    Designed to be placed after deterministic linkers inside
    :class:`CompositeEntityLinker` so it is invoked **only** for ambiguous
    mentions.
    """

    name: ClassVar[str] = "llm_disambiguator"
    version: ClassVar[str] = "1"

    def __init__(
        self,
        model: BaseChatModel,
        *,
        model_id: str = "custom",
        request_timeout_seconds: float | None = 30.0,
        candidate_generator: EntityLinker | None = None,
    ) -> None:
        """Initialize an LLM disambiguator around any LangChain chat model.

        Args:
            model: Configured LangChain ``BaseChatModel`` instance.
            model_id: Human-readable model identifier folded into ``linker_spec``
                and logs.
            request_timeout_seconds: Per-mention wall-clock timeout in seconds
                (default ``30.0``).
            candidate_generator: Optional fallback :class:`EntityLinker` used
                to generate top-K candidates when invoked standalone (outside a
                :class:`CompositeEntityLinker`). Defaults to
                :class:`FuzzyNameEntityLinker`.
        """
        if request_timeout_seconds is not None and request_timeout_seconds <= 0:
            raise ValueError("request_timeout_seconds must be positive")
        self._model = model
        self._model_id = model_id
        self._timeout = request_timeout_seconds
        self._candidate_generator = candidate_generator or FuzzyNameEntityLinker()

    @classmethod
    def from_provider(
        cls,
        provider: LLMProvider[Any],
        model_config: ChatModelConfig | str,
        *,
        request_timeout_seconds: float | None = 30.0,
        candidate_generator: EntityLinker | None = None,
    ) -> Self:
        """Construct a provider-agnostic :class:`LLMDisambiguatingEntityLinker`.

        Args:
            provider: Configured :class:`LLMProvider` (e.g., ``OpenAIProvider``
                or ``OllamaProvider``).
            model_config: :class:`ChatModelConfig` or model name string.
            request_timeout_seconds: Per-mention request timeout in seconds.
            candidate_generator: Optional candidate generator for standalone
                usage.

        Returns:
            A configured :class:`LLMDisambiguatingEntityLinker`.
        """
        from ..integrations.llm_providers.base import ChatModelConfig

        if isinstance(model_config, str):
            cfg = ChatModelConfig(
                model=model_config,
                temperature=0.0,
                timeout=request_timeout_seconds,
                json_mode=provider.supports("json_mode"),
            )
        else:
            updates: dict[str, Any] = {}
            if model_config.timeout is None and request_timeout_seconds is not None:
                updates["timeout"] = request_timeout_seconds
            cfg = model_config.model_copy(update=updates) if updates else model_config
        chat_model = provider.build_chat_model(cfg)
        return cls(
            chat_model,
            model_id=f"{provider.name}:{cfg.model}",
            request_timeout_seconds=request_timeout_seconds,
            candidate_generator=candidate_generator,
        )

    def _spec_payload(self) -> dict[str, Any]:
        return {"name": self.name, "version": self.version, "model_id": self._model_id}

    def disambiguate_proposal(
        self,
        mention: EntityCandidate,
        proposal: LinkProposal,
        context: LinkingContext,
    ) -> LinkProposal:
        """Use the chat model to resolve one ambiguous :class:`LinkProposal`."""
        from langchain_core.messages import HumanMessage, SystemMessage

        candidates = proposal.candidates[: context.policy.max_alternatives]
        if not candidates:
            return proposal
        quotes = " | ".join(span.quote for span in mention.evidence[:3])
        passage_excerpt = context.candidates.operation.subject.text[:800]
        menu_lines = []
        for idx, cand in enumerate(candidates, 1):
            alias_note = (
                f" (aliases: {', '.join(cand.matched_aliases)})"
                if len(cand.matched_aliases) > 1
                else ""
            )
            menu_lines.append(
                f"{idx}. {cand.name} [{cand.class_id}]{alias_note} — prior score {cand.score:.2f} "
                f"({cand.rationale})"
            )
        system = SystemMessage(
            content=(
                "You are a conservative entity-linking disambiguator for a knowledge graph. "
                "Given an extracted mention, its evidence quotes, and numbered candidate "
                "canonical entities, decide whether the mention refers to one of the numbered "
                "candidates or is a NEW distinct entity. Reply with ONLY one JSON object: "
                '{"choice": <integer 1..N or "NEW">, "confidence": <float 0.0..1.0>, '
                '"rationale": "<brief reason>"}. Never guess when uncertain.'
            )
        )
        human = HumanMessage(
            content=(
                f"Mention: {mention.name!r} (class: {mention.class_id})\n"
                f"Evidence quotes: {quotes}\n"
                f"Passage excerpt:\n{passage_excerpt}\n\n"
                f"Candidate canonical entities:\n" + "\n".join(menu_lines) + "\n"
                "NEW. None of the above — create a new canonical entity."
            )
        )
        started = perf_counter()
        with log_stage("resolution.linking.llm", model=self._model_id, local_key=mention.local_key):
            try:
                response = _invoke_chat_with_timeout(
                    self._model, [system, human], timeout=self._timeout
                )
            except TimeoutError as exc:
                _LOGGER.warning("LLM disambiguation timed out for %r: %s", mention.name, exc)
                return proposal.model_copy(
                    update={"rationale": f"{proposal.rationale} (LLM disambiguation timed out)"}
                )
            except Exception as exc:
                _LOGGER.warning("LLM disambiguation failed for %r: %s", mention.name, exc)
                return proposal.model_copy(
                    update={"rationale": f"{proposal.rationale} (LLM disambiguation failed)"}
                )
            elapsed_ms = (perf_counter() - started) * 1000.0
            parsed = _parse_json_reply(getattr(response, "content", response))
            if parsed is None:
                _LOGGER.warning(
                    "LLM disambiguator returned non-JSON for %r (%.1fms)", mention.name, elapsed_ms
                )
                return proposal
            choice = parsed.get("choice")
            raw_conf = parsed.get("confidence", 0.0)
            try:
                confidence = max(0.0, min(1.0, float(raw_conf)))
            except (TypeError, ValueError):
                confidence = 0.0
            rationale = str(parsed.get("rationale") or "LLM disambiguation decision").strip()
            if isinstance(choice, str) and choice.strip().upper() == "NEW":
                if confidence >= context.policy.auto_link_threshold:
                    _LOGGER.info(
                        "LLM disambiguator chose NEW for %r (conf=%.2f, %.1fms)",
                        mention.name,
                        confidence,
                        elapsed_ms,
                    )
                    return LinkProposal(
                        local_key=mention.local_key,
                        mention_name=mention.name,
                        class_id=mention.class_id,
                        status=LinkStatus.NEW,
                        target_entity_id=None,
                        confidence=confidence,
                        strategy=self.name,
                        rationale=rationale,
                        candidates=candidates,
                    )
                return proposal.model_copy(update={"rationale": f"LLM leaned NEW: {rationale}"})
            if (
                isinstance(choice, int)
                and not isinstance(choice, bool)
                and 1 <= choice <= len(candidates)
            ):
                chosen = candidates[choice - 1]
                _LOGGER.info(
                    "LLM disambiguator chose #%d (%s) for %r (conf=%.2f, %.1fms)",
                    choice,
                    chosen.name,
                    mention.name,
                    confidence,
                    elapsed_ms,
                )
                if confidence >= context.policy.auto_link_threshold:
                    return LinkProposal(
                        local_key=mention.local_key,
                        mention_name=mention.name,
                        class_id=mention.class_id,
                        status=LinkStatus.LINKED,
                        target_entity_id=chosen.entity_id,
                        confidence=confidence,
                        strategy=self.name,
                        rationale=rationale,
                        candidates=candidates,
                    )
                return proposal.model_copy(
                    update={
                        "confidence": confidence,
                        "rationale": f"LLM suggested {chosen.name!r} below threshold ({confidence:.2f}): {rationale}",
                    }
                )
            _LOGGER.warning("LLM disambiguator returned invalid choice %r", choice)
            return proposal

    def _link_mention(
        self,
        mention: EntityCandidate,
        entries: tuple[_CanonicalEntry, ...],
        context: LinkingContext,
    ) -> LinkProposal:
        del entries
        single_candidates = context.candidates.model_copy(
            update={"entities": (mention,), "relations": ()}
        )
        sub_context = context.model_copy(update={"candidates": single_candidates})
        initial = self._candidate_generator.link(sub_context, run_id="candidate-gen").proposals[0]
        if initial.status in {LinkStatus.LINKED, LinkStatus.PRESERVED} or not initial.candidates:
            return initial
        return self.disambiguate_proposal(mention, initial, context)


def _merge_candidates(
    existing: Sequence[LinkCandidate],
    incoming: Sequence[LinkCandidate],
    *,
    max_alternatives: int,
) -> tuple[LinkCandidate, ...]:
    best: dict[str, LinkCandidate] = {}
    for item in (*existing, *incoming):
        prior = best.get(item.entity_id)
        if prior is None or item.score > prior.score:
            best[item.entity_id] = item
    return tuple(sorted(best.values(), key=lambda c: (-c.score, c.entity_id))[:max_alternatives])


class CompositeEntityLinker(BaseEntityLinker):
    """Ordered pipeline composing multiple :class:`EntityLinker` stages.

    Runs each stage in sequence; mentions resolved as :attr:`LinkStatus.LINKED`
    or :attr:`LinkStatus.PRESERVED` are finalized immediately, while unresolved
    mentions proceed to subsequent stages (e.g., ``ExactNameEntityLinker`` ->
    ``FuzzyNameEntityLinker`` -> ``LLMDisambiguatingEntityLinker``).
    """

    name: ClassVar[str] = "composite_linker"
    version: ClassVar[str] = "1"

    def __init__(self, linkers: Sequence[EntityLinker]) -> None:
        """Initialize a composite pipeline with at least one :class:`EntityLinker`.

        Args:
            linkers: Ordered sequence of :class:`EntityLinker` instances.

        Raises:
            ValueError: If ``linkers`` is empty.
            TypeError: If any item does not satisfy :class:`EntityLinker`.
        """
        if not linkers:
            raise ValueError("CompositeEntityLinker requires at least one linker")
        for item in linkers:
            if not isinstance(item, EntityLinker):
                raise TypeError(f"Expected EntityLinker, got {type(item).__name__}")
        self._linkers = tuple(linkers)

    @property
    def linkers(self) -> tuple[EntityLinker, ...]:
        """Return the ordered tuple of child linkers."""
        return self._linkers

    def _spec_payload(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "stages": [{"name": item.name, "version": item.version} for item in self._linkers],
        }

    def link(self, context: LinkingContext, *, run_id: str) -> LinkingReport:
        """Execute child linkers in order, short-circuiting resolved mentions."""
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("link requires a nonblank run_id")
        started = perf_counter()
        _, rep_map = _build_canonical_index(context)
        entities_by_key = {item.local_key: item for item in context.candidates.entities}
        current: dict[str, LinkProposal] = {}
        with log_stage("resolution.linking", linker=self.name, run_id=run_id):
            for idx, stage in enumerate(self._linkers):
                unresolved_keys = [
                    item.local_key
                    for item in context.candidates.entities
                    if item.local_key not in current
                    or current[item.local_key].status
                    not in {LinkStatus.LINKED, LinkStatus.PRESERVED}
                ]
                if not unresolved_keys:
                    break
                if isinstance(stage, LLMDisambiguatingEntityLinker):
                    for key in unresolved_keys:
                        prior = current.get(key)
                        if prior is not None and prior.candidates:
                            current[key] = stage.disambiguate_proposal(
                                entities_by_key[key], prior, context
                            )
                        else:
                            sub_cands = context.candidates.model_copy(
                                update={"entities": (entities_by_key[key],), "relations": ()}
                            )
                            sub_ctx = context.model_copy(update={"candidates": sub_cands})
                            current[key] = stage.link(
                                sub_ctx, run_id=f"{run_id}:stage-{idx}"
                            ).proposals[0]
                    continue

                sub_entities = tuple(entities_by_key[key] for key in unresolved_keys)
                sub_candidates = context.candidates.model_copy(
                    update={"entities": sub_entities, "relations": ()}
                )
                sub_context = context.model_copy(update={"candidates": sub_candidates})
                stage_report = stage.link(sub_context, run_id=f"{run_id}:stage-{idx}")
                for proposal in stage_report.proposals:
                    prior = current.get(proposal.local_key)
                    if prior is None:
                        current[proposal.local_key] = proposal
                        continue
                    merged_cands = _merge_candidates(
                        prior.candidates,
                        proposal.candidates,
                        max_alternatives=context.policy.max_alternatives,
                    )
                    if proposal.status in {LinkStatus.LINKED, LinkStatus.PRESERVED}:
                        current[proposal.local_key] = proposal.model_copy(
                            update={"candidates": merged_cands}
                        )
                    elif proposal.status == LinkStatus.AMBIGUOUS and prior.status == LinkStatus.NEW:
                        current[proposal.local_key] = proposal.model_copy(
                            update={"candidates": merged_cands}
                        )
                    else:
                        current[proposal.local_key] = prior.model_copy(
                            update={"candidates": merged_cands}
                        )

            ordered = tuple(current[item.local_key] for item in context.candidates.entities)
            report = LinkingReport(
                operation_id=context.candidates.operation.operation_id,
                run_id=run_id,
                linker_spec=self.linker_spec,
                proposals=ordered,
                equivalence_classes=rep_map,
            )
            _LOGGER.info(
                "Composite entity linking finished in %.1fms: mentions=%d linked=%d ambiguous=%d new=%d",
                (perf_counter() - started) * 1000.0,
                len(ordered),
                report.linked_count,
                report.ambiguous_count,
                report.new_count,
            )
            return report

    def _link_mention(
        self,
        mention: EntityCandidate,
        entries: tuple[_CanonicalEntry, ...],
        context: LinkingContext,
    ) -> LinkProposal:  # pragma: no cover - CompositeEntityLinker overrides link()
        raise NotImplementedError


def apply_link_proposals(
    candidates: ExtractionCandidates,
    report: LinkingReport | None = None,
    *,
    known_entities: Sequence[EntityRecord] = (),
    known_evidence: Sequence[EvidenceRecord] = (),
    overrides: Mapping[str, str | None] | None = None,
    provider_spec: ArtifactSpec | None = None,
) -> ExtractionCandidates:
    """Apply entity-link proposals and/or reviewer overrides with verified exposure.

    Updates ``reuse_entity_id`` on matching :class:`EntityCandidate` items,
    attaches an explicit :class:`~synirmos.core.context.ExposureSet` receipt
    covering every newly referenced canonical entity in ``known_entities`` (plus
    any cited :class:`~synirmos.core.context.EvidenceRecord` in
    ``known_evidence``), and re-binds ``operation_id`` across candidates so
    :class:`ExtractionCandidates` stays strictly valid for staging and
    publication.

    Args:
        candidates: Validated :class:`ExtractionCandidates` to update.
        report: Optional :class:`LinkingReport` whose ``LINKED``/``PRESERVED``
            proposals will be applied.
        known_entities: Approved :class:`EntityRecord` objects visible in
            ``candidates.operation.exposure.scope`` used to certify exposure
            receipts for newly linked targets.
        known_evidence: Approved :class:`EvidenceRecord` objects referenced by
            ``known_entities`` so synthesized exposure receipts carry complete
            evidence provenance.
        overrides: Optional mapping from ``local_key`` to a canonical
            ``entity_id`` (to force linking) or ``None`` (to unlink and mint a
            new entity). Takes precedence over ``report``.
        provider_spec: Optional :class:`ArtifactSpec` recorded on synthesized
            exposure receipts. Defaults to ``report.linker_spec`` when present.

    Returns:
        A validated :class:`ExtractionCandidates` instance with updated
        ``reuse_entity_id`` values and matching exposure receipts.

    Raises:
        ValueError: If an override references an unknown ``local_key`` or a
            target entity not present in ``known_entities`` (or already exposed)
            within the operation scope.
    """
    if report is not None and report.operation_id != candidates.operation.operation_id:
        raise ValueError("LinkingReport belongs to a different extraction operation")
    entity_keys = {entity.local_key for entity in candidates.entities}
    if overrides:
        unknown_keys = set(overrides) - entity_keys
        if unknown_keys:
            raise ValueError(
                f"Link overrides reference unknown entity keys: {sorted(unknown_keys)}"
            )

    known_by_id = {record.entity_id: record for record in known_entities}
    already_exposed = set(candidates.operation.exposure.entity_ids)

    resolved_targets: dict[str, str | None] = {}
    for entity in candidates.entities:
        target = entity.reuse_entity_id
        if report is not None:
            proposal = report.proposal_for(entity.local_key)
            if proposal is not None and proposal.status in {
                LinkStatus.LINKED,
                LinkStatus.PRESERVED,
            }:
                target = proposal.target_entity_id
        if overrides is not None and entity.local_key in overrides:
            target = overrides[entity.local_key]
        resolved_targets[entity.local_key] = target

    # Verify every target is either already exposed or backed by a known scoped EntityRecord.
    newly_needed: list[EntityRecord] = []
    seen_new: set[str] = set()
    scope = candidates.operation.exposure.scope
    for local_key, target_id in resolved_targets.items():
        if target_id is None or target_id in already_exposed:
            continue
        record = known_by_id.get(target_id)
        if record is None:
            raise ValueError(
                f"Cannot link candidate {local_key!r} to unexposed entity {target_id!r}"
            )
        if not scope.includes(record.visibility):
            raise ValueError(f"Linked target entity {target_id!r} is outside the operation scope")
        if target_id not in seen_new:
            seen_new.add(target_id)
            newly_needed.append(record)

    operation = candidates.operation
    if newly_needed:
        receipt_provider = provider_spec or (
            report.linker_spec
            if report is not None
            else ArtifactSpec(
                implementation="synirmos.resolution.linking:apply_link_proposals",
                implementation_version="1",
                config_fingerprint=json_fingerprint("entity-linking-v1"),
            )
        )
        needed_ev_ids = {eid for rec in newly_needed for eid in rec.evidence_ids}
        referenced_evidence = tuple(ev for ev in known_evidence if ev.evidence_id in needed_ev_ids)
        result = ContextResult.from_records(
            request=ContextRequest(subject_id="resolution:linking", scope=scope),
            provider=receipt_provider,
            entities=tuple(newly_needed),
            evidence=referenced_evidence,
        )
        merged_exposure = ExposureSet(
            scope=scope,
            contexts=(*operation.exposure.contexts, result.exposure()),
        )
        operation = operation.model_copy(update={"exposure": merged_exposure})

    new_operation_id = operation.operation_id
    updated_entities = tuple(
        entity.model_copy(
            update={
                "operation_id": new_operation_id,
                "reuse_entity_id": resolved_targets[entity.local_key],
            }
        )
        for entity in candidates.entities
    )
    updated_relations = tuple(
        relation.model_copy(update={"operation_id": new_operation_id})
        for relation in candidates.relations
    )
    return ExtractionCandidates(
        operation=operation,
        run_id=candidates.run_id,
        entities=updated_entities,
        relations=updated_relations,
    )
