"""Neutral, backend-free contracts for pipeline entity linking.

Entity linking maps newly extracted :class:`~synirmos.core.extraction.EntityCandidate`
mentions to already-approved canonical entities visible within a pinned read scope.
Linkers produce :class:`LinkProposal` records only; they never mutate graph state
or auto-publish facts. Applying proposals to :class:`~synirmos.core.extraction.ExtractionCandidates`
requires verified exposure receipts and remains subject to review or host policy.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Self

from pydantic import Field, model_validator

from .contracts import ArtifactSpec, ContractModel, NonBlank
from .extraction import ExtractionCandidates
from .graph import EntityRecord, RelationshipRecord

__all__ = [
    "LinkCandidate",
    "LinkProposal",
    "LinkStatus",
    "LinkingContext",
    "LinkingPolicy",
    "LinkingReport",
]


class LinkStatus(StrEnum):
    """Resolution outcome for one extracted entity mention."""

    LINKED = "linked"
    AMBIGUOUS = "ambiguous"
    NEW = "new"
    PRESERVED = "preserved"


def normalize(name: str) -> str:
    """Normalize a display name for comparison, never for entity identity."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("resolution names must be nonblank strings")
    return " ".join(name.strip().lower().split())


class LinkCandidate(ContractModel):
    """One scored candidate canonical entity considered for a mention.

    Attributes:
        entity_id: Canonical entity identifier in the pinned graph scope.
        name: Human-readable display name of the candidate entity.
        class_id: Ontology class identifier of the candidate entity.
        score: Similarity or confidence score in ``[0.0, 1.0]``.
        strategy: Short identifier of the linker strategy that scored this
            candidate (for example, ``"exact_name"``, ``"fuzzy_name"``, or
            ``"llm_disambiguator"``).
        rationale: Human-readable explanation of why this candidate matched.
        matched_aliases: Optional tuple of known aliases (including merged
            ``ReviewedSameAs`` aliases) that contributed to the match.
    """

    entity_id: NonBlank
    name: NonBlank
    class_id: NonBlank
    score: float = Field(ge=0.0, le=1.0)
    strategy: NonBlank
    rationale: str = ""
    matched_aliases: tuple[str, ...] = ()


class LinkProposal(ContractModel):
    """Entity-linking decision and ranked alternatives for one entity mention.

    Attributes:
        local_key: Caller-local key matching ``EntityCandidate.local_key``.
        mention_name: Surface name extracted from the source passage.
        class_id: Ontology class assigned to the mention.
        status: Decision status (``LINKED``, ``AMBIGUOUS``, ``NEW``, or
            ``PRESERVED``).
        target_entity_id: Proposed canonical entity identifier when ``status``
            is ``LINKED`` or ``PRESERVED``; ``None`` when ``NEW`` or
            ``AMBIGUOUS``.
        confidence: Confidence score in ``[0.0, 1.0]`` for ``target_entity_id``
            (or ``0.0`` when ``NEW``).
        strategy: Identifier of the linker strategy that produced this decision.
        rationale: Human-readable explanation surfaced in staging/review UIs.
        candidates: Ranked candidate matches considered during linking.
    """

    local_key: NonBlank
    mention_name: NonBlank
    class_id: NonBlank
    status: LinkStatus
    target_entity_id: NonBlank | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    strategy: NonBlank
    rationale: str = ""
    candidates: tuple[LinkCandidate, ...] = ()

    @model_validator(mode="after")
    def _consistent_target(self) -> Self:
        if self.status in {LinkStatus.LINKED, LinkStatus.PRESERVED}:
            if self.target_entity_id is None:
                raise ValueError(f"LinkProposal with status {self.status.value!r} needs a target")
        elif self.status == LinkStatus.NEW and self.target_entity_id is not None:
            raise ValueError("LinkProposal with status 'new' must not set target_entity_id")
        return self


class LinkingPolicy(ContractModel):
    """Deterministic thresholds and matching rules governing entity linkers.

    Attributes:
        auto_link_threshold: Minimum confidence in ``[0.0, 1.0]`` required to
            mark a top candidate as :attr:`LinkStatus.LINKED` (eligible to
            populate ``EntityCandidate.reuse_entity_id`` in staged proposals).
        min_candidate_score: Minimum score required for a candidate to be
            retained as a plausible match or review alternative.
        ambiguity_margin: Minimum score separation required between the first
            and second ranked candidates to auto-select the top candidate
            without marking it :attr:`LinkStatus.AMBIGUOUS`.
        max_alternatives: Maximum number of ranked candidates retained per
            entity mention.
        require_same_class: When ``True``, only canonical entities with an
            identical or ontology-compatible class may match.
        respect_existing_reuse: When ``True``, candidates that already carry an
            extractor-provided ``reuse_entity_id`` are preserved verbatim.
        same_document_boost: Small additive score bonus applied when a
            candidate entity was already published from an earlier chunk of the
            same document.
    """

    auto_link_threshold: float = Field(default=0.85, ge=0.0, le=1.0)
    min_candidate_score: float = Field(default=0.45, ge=0.0, le=1.0)
    ambiguity_margin: float = Field(default=0.10, ge=0.0, le=1.0)
    max_alternatives: int = Field(default=5, ge=1, le=20)
    require_same_class: bool = True
    respect_existing_reuse: bool = True
    same_document_boost: float = Field(default=0.05, ge=0.0, le=0.25)

    @model_validator(mode="after")
    def _thresholds_ordered(self) -> Self:
        if self.min_candidate_score > self.auto_link_threshold:
            raise ValueError("min_candidate_score cannot exceed auto_link_threshold")
        return self


class LinkingContext(ContractModel):
    """Read-only, pinned inputs supplied to an :class:`EntityLinker`.

    All graph records in this context must originate from the same pinned read
    scope as ``candidates.operation.exposure.scope``.

    Attributes:
        candidates: Validated extraction output whose entities will be linked.
        known_entities: Scoped approved canonical entities available as link
            targets.
        known_relationships: Optional scoped approved domain relationships
            supporting neighborhood-aware or agentic disambiguation.
        identity_decisions: Optional active ``ReviewedSameAs`` records so
            linkers resolve equivalence classes to one canonical representative
            and aggregate merged aliases.
        class_ancestors: Optional mapping from ``class_id`` to ancestor
            ``class_id`` tuples for ontology subclass compatibility.
        same_document_entity_ids: Optional entity IDs already published from
            earlier chunks of the same captured document (discourse prior).
        policy: Thresholds and matching rules governing this linking run.
    """

    candidates: ExtractionCandidates
    known_entities: tuple[EntityRecord, ...] = ()
    known_relationships: tuple[RelationshipRecord, ...] = ()
    identity_decisions: tuple[EntityRecord, ...] = ()
    class_ancestors: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    same_document_entity_ids: tuple[str, ...] = ()
    policy: LinkingPolicy = Field(default_factory=LinkingPolicy)


class LinkingReport(ContractModel):
    """Structured output of one entity-linking run for staging, UI, and audit.

    Attributes:
        operation_id: Extraction operation identifier linked by this report.
        run_id: Caller-supplied linking run identifier.
        linker_spec: Versioned :class:`ArtifactSpec` describing the linker.
        proposals: One :class:`LinkProposal` per entity candidate in input
            order.
        equivalence_classes: Optional mapping from absorbed entity IDs to their
            active canonical representative (derived from ``ReviewedSameAs``).
    """

    operation_id: NonBlank
    run_id: NonBlank
    linker_spec: ArtifactSpec
    proposals: tuple[LinkProposal, ...] = ()
    equivalence_classes: dict[str, str] = Field(default_factory=dict)

    def proposal_for(self, local_key: str) -> LinkProposal | None:
        """Return the :class:`LinkProposal` matching ``local_key``, if any."""
        for proposal in self.proposals:
            if proposal.local_key == local_key:
                return proposal
        return None

    @property
    def linked_count(self) -> int:
        """Count proposals resolved to an existing canonical entity."""
        return sum(
            1 for item in self.proposals if item.status in {LinkStatus.LINKED, LinkStatus.PRESERVED}
        )

    @property
    def ambiguous_count(self) -> int:
        """Count proposals requiring disambiguation or manual review."""
        return sum(1 for item in self.proposals if item.status == LinkStatus.AMBIGUOUS)

    @property
    def new_count(self) -> int:
        """Count proposals that will mint a new canonical entity."""
        return sum(1 for item in self.proposals if item.status == LinkStatus.NEW)
