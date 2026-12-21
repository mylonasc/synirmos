"""Neutral values for bounded, cited point entailment; no storage dependencies."""

from typing import Annotated, Protocol

from pydantic import Field, StrictInt

from .contracts import SHA256, ContractModel, NonBlank
from .documents import SourceSpan
from .graph import SnapshotPin
from .models import CoverageGap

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


class ReasoningLimitExceeded(RuntimeError):
    """An inference or result cap prevented a complete evaluation."""


class GroundFact(ContractModel):
    subject: NonBlank
    predicate: NonBlank
    object: NonBlank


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


class PointReasoningResult(ContractModel):
    snapshot: SnapshotPin
    scope_fingerprint: SHA256
    ontology_activation: NonBlank
    native_revision: SHA256
    observed: tuple[GroundFact, ...] = ()
    inferred: tuple[InferredFact, ...] = ()
    gaps: tuple[CoverageGap, ...] = ()

    @property
    def complete(self) -> bool:
        return not self.gaps and not any(item.gaps for item in self.inferred)


class ReasoningSession(Protocol):
    """Read-only point entailment bound to an authorized, borrowed graph reader."""

    def evaluate(self, *, predicate: str | None = None) -> PointReasoningResult: ...
