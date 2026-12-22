"""Neutral values for bounded, cited point entailment; no storage dependencies."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from math import isfinite
from typing import Annotated, Literal, Protocol, Self

from pydantic import (
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    field_validator,
    model_serializer,
    model_validator,
)

from .attributes import DatatypeKind, DatatypeProperty
from .contracts import SHA256, ContractModel, NonBlank, json_fingerprint
from .documents import SourceSpan
from .extraction import ClaimPolarity
from .graph import SnapshotPin
from .primitives import CoverageGap, ensure_utc
from .supports import ReviewedSameAs
from .temporal import ValidInterval

_PositiveInt = Annotated[StrictInt, Field(gt=0)]


class PointReasoningLimits(ContractModel):
    max_input_facts: _PositiveInt = 5_000
    max_facts: _PositiveInt = 10_000
    max_rules: _PositiveInt = 1_000
    max_iterations: _PositiveInt = 64
    max_candidate_rows: _PositiveInt = 100_000
    max_proof_nodes: _PositiveInt = 5_000
    max_proof_edges: _PositiveInt = 10_000
    max_witness_nodes: _PositiveInt = 128
    max_results: _PositiveInt = 100
    max_source_bytes: _PositiveInt = 8 * 1024 * 1024
    max_modal_states: _PositiveInt = 256


class ReasoningLimitExceeded(RuntimeError):
    """An inference or result cap prevented a complete evaluation."""


class GroundFact(ContractModel):
    subject: NonBlank
    predicate: NonBlank
    object: NonBlank


class RuleVariable(ContractModel):
    variable: NonBlank


class RuleLiteral(ContractModel):
    kind: DatatypeKind
    value: str | StrictInt | StrictFloat | StrictBool

    @model_validator(mode="after")
    def exact_scalar(self) -> Self:
        DatatypeProperty(kind=self.kind).check_value(self.value)
        if self.kind == "float" and not isfinite(self.value):
            raise ValueError("rule literals require finite floats")
        return self


RuleTerm = NonBlank | RuleVariable | RuleLiteral


class RuleAtom(ContractModel):
    """A binary atom; a string is always a literal entity ID, never a variable."""

    subject: RuleTerm
    predicate: NonBlank
    object: RuleTerm
    denied: StrictBool = False

    @model_serializer(mode="wrap")
    def preserve_unsigned_identity(self, handler):
        fields = handler(self)
        if not self.denied:
            fields.pop("denied", None)
        return fields

    @property
    def variables(self) -> frozenset[str]:
        return frozenset(
            term.variable for term in (self.subject, self.object) if isinstance(term, RuleVariable)
        )


class HornRule(ContractModel):
    rule_id: NonBlank
    body: tuple[RuleAtom, ...] = Field(min_length=1, max_length=32)
    head: RuleAtom
    where: tuple[RuleComparison, ...] = Field(default=(), max_length=16)

    @model_validator(mode="after")
    def safe_head(self) -> Self:
        if self.head.denied:
            raise ValueError("only rule premises can require explicit denials")
        bound = frozenset().union(*(atom.variables for atom in self.body))
        if not self.head.variables <= bound:
            raise ValueError("head variables must occur in the rule body")
        if any(not comparison.variables <= bound for comparison in self.where):
            raise ValueError("comparison variables must occur in the rule body")
        return self

    @model_serializer(mode="wrap")
    def preserve_unfiltered_identity(self, handler):
        fields = handler(self)
        if not self.where:
            fields.pop("where", None)
        return fields

    @property
    def needs_typed_reasoning(self) -> bool:
        return bool(
            self.where
            or any(
                atom.denied
                or isinstance(atom.subject, RuleLiteral)
                or isinstance(atom.object, RuleLiteral)
                for atom in (*self.body, self.head)
            )
        )


class RuleComparison(ContractModel):
    operator: Literal["==", "!=", "<", "<=", ">", ">="]
    left: RuleVariable | RuleLiteral
    right: RuleVariable | RuleLiteral

    @property
    def variables(self) -> frozenset[str]:
        return frozenset(
            term.variable for term in (self.left, self.right) if isinstance(term, RuleVariable)
        )


class RulePack(ContractModel):
    """Immutable positive Horn program authored independently of extraction policy."""

    version: NonBlank
    ontology_activation: NonBlank
    created_at: datetime
    rules: tuple[HornRule, ...] = Field(min_length=1, max_length=1_000)

    @field_validator("created_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @field_validator("rules")
    @classmethod
    def canonical_rules(cls, value: tuple[HornRule, ...]) -> tuple[HornRule, ...]:
        if len({rule.rule_id for rule in value}) != len(value):
            raise ValueError("duplicate RulePack rule ID")
        return tuple(sorted(value, key=lambda rule: rule.rule_id))

    @property
    def fingerprint(self) -> str:
        return json_fingerprint(
            {"format": "synirmos-horn-rule-pack-v1", "pack": self.model_dump(mode="json")}
        )


class EqualityPolicy(ContractModel):
    """Opt-in read-time equivalence; approved decisions never rewrite stored records."""

    max_links: _PositiveInt = 512
    max_classes: _PositiveInt = 256


class EqualitySupport(ContractModel):
    """One approved identity decision applied by this evaluation, with its audit."""

    decision: ReviewedSameAs
    record_id: NonBlank
    version_id: NonBlank


class EqualityClass(ContractModel):
    representative: NonBlank
    members: tuple[NonBlank, ...] = Field(min_length=2)


class EqualityReport(ContractModel):
    """Equivalence classes and their reviewed justifications, kept apart from facts."""

    snapshot: SnapshotPin
    scope_fingerprint: SHA256
    digest: SHA256
    supports: tuple[EqualitySupport, ...] = ()
    classes: tuple[EqualityClass, ...] = ()
    gaps: tuple[CoverageGap, ...] = ()


class SegmentEquality(ContractModel):
    """Reviewed equivalence actually applied inside one exact range segment."""

    valid: ValidInterval
    digest: SHA256
    supports: tuple[EqualitySupport, ...] = ()
    classes: tuple[EqualityClass, ...] = ()


class RangeEqualityReport(ContractModel):
    """Per-segment equivalence justifications; observed and derived facts stay separate."""

    snapshot: SnapshotPin
    scope_fingerprint: SHA256
    segments: tuple[SegmentEquality, ...] = ()
    gaps: tuple[CoverageGap, ...] = ()


class IdentityDeclarationKind(StrEnum):
    FUNCTIONAL = "functional"
    INVERSE_FUNCTIONAL = "inverse_functional"
    HAS_KEY = "has_key"


class IdentityPolicy(ContractModel):
    """Report-only scan of declared identity signals; applying a match stays reviewed."""

    max_work: _PositiveInt = 1_000_000
    max_matches: _PositiveInt = 1024


class IdentityDeclarationSignal(ContractModel):
    """One declaration in effect at the pinned activation."""

    kind: IdentityDeclarationKind
    source_id: NonBlank
    properties: tuple[NonBlank, ...] = ()


class IdentityPremise(ContractModel):
    """One scope-admitted assertion supporting a candidate, cited to its record."""

    subject: NonBlank
    predicate: NonBlank
    object: NonBlank
    record_id: NonBlank
    version_id: NonBlank


class IdentityCandidate(ContractModel):
    """A declaration-derived same-entity candidate; never applied to stored data."""

    left_id: NonBlank
    right_id: NonBlank
    declaration: IdentityDeclarationSignal
    premises: tuple[IdentityPremise, ...] = Field(min_length=1)


class IdentityResolutionReport(ContractModel):
    """Candidates and their citations kept apart from facts; resolution applies nothing."""

    snapshot: SnapshotPin
    scope_fingerprint: SHA256
    ontology_activation: NonBlank
    declarations: tuple[IdentityDeclarationSignal, ...] = ()
    candidates: tuple[IdentityCandidate, ...] = ()
    gaps: tuple[CoverageGap, ...] = ()

    @property
    def complete(self) -> bool:
        return not self.gaps


class QuoteCitation(ContractModel):
    evidence_id: NonBlank
    version_id: NonBlank
    source_instance: NonBlank
    span: SourceSpan
    quote: str


class ProofLeaf(ContractModel):
    fact: GroundFact
    record_id: NonBlank
    version_id: NonBlank
    citations: tuple[QuoteCitation, ...] = ()


class ProofStep(ContractModel):
    conclusion: GroundFact
    rule_id: NonBlank
    premises: tuple[GroundFact, ...]


class InferredFact(ContractModel):
    fact: GroundFact
    steps: tuple[ProofStep, ...] = ()
    leaves: tuple[ProofLeaf, ...] = ()
    gaps: tuple[CoverageGap, ...] = ()


ModalOperator = Literal["BELIEVES", "KNOWS", "POSSIBLE", "NECESSARY"]
ClaimStatus = Literal["supported", "refuted", "both", "unknown"]


class EpistemicQuery(ContractModel):
    fact: GroundFact
    world: NonBlank = "world"
    operator: ModalOperator | None = None
    agent: NonBlank | None = None
    holder_agent_id: NonBlank | None = None

    @model_validator(mode="after")
    def modal_requires_agent(self) -> Self:
        if (self.operator is None) != (self.agent is None):
            raise ValueError("modal operator and agent must be supplied together")
        if (
            self.operator in ("BELIEVES", "KNOWS")
            and self.holder_agent_id is not None
            and self.holder_agent_id != self.agent
        ):
            raise ValueError("a belief or knowledge query cannot substitute another holder")
        return self


class WorldAccessibility(ContractModel):
    from_world: NonBlank
    to_world: NonBlank
    agent: NonBlank
    kind: Literal["belief", "knowledge", "modal"]


class SignedSupport(ContractModel):
    world: NonBlank
    holder_agent_id: NonBlank | None = None
    polarity: ClaimPolarity
    leaf: ProofLeaf


class AccessibilitySupport(ContractModel):
    link: WorldAccessibility
    record_id: NonBlank
    version_id: NonBlank


class EpistemicResult(ContractModel):
    snapshot: SnapshotPin
    scope_fingerprint: SHA256
    query: EpistemicQuery
    # None means no safe evaluation; UNKNOWN is a genuine open-world outcome.
    status: ClaimStatus | None = None
    supports: tuple[SignedSupport, ...] = ()
    accessibility: tuple[AccessibilitySupport, ...] = ()
    gaps: tuple[CoverageGap, ...] = ()


class PointReasoningResult(ContractModel):
    snapshot: SnapshotPin
    scope_fingerprint: SHA256
    ontology_activation: NonBlank
    native_revision: SHA256
    rule_pack_fingerprint: SHA256 | None = None
    program_digest: SHA256 | None = None
    observed: tuple[GroundFact, ...] = ()
    inferred: tuple[InferredFact, ...] = ()
    gaps: tuple[CoverageGap, ...] = ()
    # Read-time equivalence is reported separately from observed and derived facts.
    equality: EqualityReport | None = None

    @model_serializer(mode="wrap")
    def preserve_unequalized_identity(self, handler):
        fields = handler(self)
        if self.equality is None:
            fields.pop("equality", None)
        return fields

    @property
    def complete(self) -> bool:
        return not self.gaps and not any(item.gaps for item in self.inferred)


class RangeAdmissionLimits(ContractModel):
    max_versions: _PositiveInt = 10_000
    max_segments: _PositiveInt = 64
    max_membership_checks: _PositiveInt = 100_000


class SignedGroundFact(ContractModel):
    subject: NonBlank | RuleLiteral
    predicate: NonBlank
    object: NonBlank | RuleLiteral
    polarity: ClaimPolarity = ClaimPolarity.POSITIVE


class RangeProofLeaf(ContractModel):
    fact: SignedGroundFact
    record_id: NonBlank
    version_id: NonBlank
    citations: tuple[QuoteCitation, ...] = ()


class RangeProofStep(ContractModel):
    conclusion: SignedGroundFact
    rule_id: NonBlank
    premises: tuple[SignedGroundFact, ...]


class SignedConclusion(ContractModel):
    fact: SignedGroundFact
    steps: tuple[RangeProofStep, ...] = ()
    leaves: tuple[RangeProofLeaf, ...] = ()
    gaps: tuple[CoverageGap, ...] = ()


class SignedObservation(ContractModel):
    support: RangeProofLeaf
    gaps: tuple[CoverageGap, ...] = ()


class SignedPointResult(ContractModel):
    snapshot: SnapshotPin
    scope_fingerprint: SHA256
    world: NonBlank
    holder_agent_id: NonBlank | None = None
    ontology_activation: NonBlank
    rule_pack_fingerprint: SHA256 | None = None
    program_digest: SHA256
    observed: tuple[SignedObservation, ...] = ()
    inferred: tuple[SignedConclusion, ...] = ()
    gaps: tuple[CoverageGap, ...] = ()

    @property
    def complete(self) -> bool:
        return not self.gaps and not any(item.gaps for item in (*self.observed, *self.inferred))


class RangeConclusion(SignedConclusion):
    valid: ValidInterval


class RangeObservation(SignedObservation):
    valid: ValidInterval


class RangeReasoningResult(ContractModel):
    snapshot: SnapshotPin
    scope_fingerprint: SHA256
    window: ValidInterval
    world: NonBlank
    holder_agent_id: NonBlank | None = None
    ontology_activation: NonBlank
    rule_pack_fingerprint: SHA256 | None = None
    program_digest: SHA256
    segments: tuple[ValidInterval, ...]
    observed: tuple[RangeObservation, ...] = ()
    inferred: tuple[RangeConclusion, ...] = ()
    gaps: tuple[CoverageGap, ...] = ()
    # Segment-local equivalence is reported apart from facts, never merged into them.
    equality: RangeEqualityReport | None = None

    @model_serializer(mode="wrap")
    def preserve_unequalized_identity(self, handler):
        fields = handler(self)
        if self.equality is None:
            fields.pop("equality", None)
        return fields

    @property
    def complete(self) -> bool:
        return not self.gaps and not any(item.gaps for item in (*self.observed, *self.inferred))


class ReasoningSession(Protocol):
    """Read-only point entailment bound to an authorized, borrowed graph reader."""

    def evaluate(
        self, *, predicate: str | None = None, equality: EqualityPolicy | None = None
    ) -> PointReasoningResult: ...

    def evaluate_epistemic(self, query: EpistemicQuery) -> EpistemicResult: ...

    def evaluate_signed_point(
        self,
        *,
        predicate: str | None = None,
        world: str = "world",
        holder_agent_id: str | None = None,
    ) -> SignedPointResult: ...

    def evaluate_range(
        self,
        *,
        window: ValidInterval | None = None,
        predicate: str | None = None,
        world: str = "world",
        holder_agent_id: str | None = None,
        admission: RangeAdmissionLimits | None = None,
        equality: EqualityPolicy | None = None,
    ) -> RangeReasoningResult: ...

    def resolve_identity(
        self, policy: IdentityPolicy | None = None
    ) -> IdentityResolutionReport: ...
