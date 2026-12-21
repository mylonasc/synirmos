"""Neutral values for bounded, cited point entailment; no storage dependencies."""

from datetime import datetime
from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, StrictInt, field_validator, model_validator

from .contracts import SHA256, ContractModel, NonBlank, json_fingerprint
from .documents import SourceSpan
from .extraction import ClaimPolarity
from .graph import SnapshotPin
from .models import CoverageGap, ensure_utc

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


class RuleAtom(ContractModel):
    """A binary atom; a string is always a literal entity ID, never a variable."""

    subject: NonBlank | RuleVariable
    predicate: NonBlank
    object: NonBlank | RuleVariable

    @property
    def variables(self) -> frozenset[str]:
        return frozenset(
            term.variable for term in (self.subject, self.object) if isinstance(term, RuleVariable)
        )


class HornRule(ContractModel):
    rule_id: NonBlank
    body: tuple[RuleAtom, ...] = Field(min_length=1, max_length=32)
    head: RuleAtom

    @model_validator(mode="after")
    def safe_head(self) -> Self:
        if not self.head.variables <= frozenset().union(*(atom.variables for atom in self.body)):
            raise ValueError("head variables must occur in the rule body")
        return self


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

    @property
    def complete(self) -> bool:
        return not self.gaps and not any(item.gaps for item in self.inferred)


class ReasoningSession(Protocol):
    """Read-only point entailment bound to an authorized, borrowed graph reader."""

    def evaluate(self, *, predicate: str | None = None) -> PointReasoningResult: ...

    def evaluate_epistemic(self, query: EpistemicQuery) -> EpistemicResult: ...
