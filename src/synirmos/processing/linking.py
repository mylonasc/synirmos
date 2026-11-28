"""Domain-neutral link values and scoring; predicates are caller/profile identities.

This module does not parse references, resolve canonical identity or grant write
approval. Repository reference/PR/branch rules live in ``processing.repository``;
ontology-guided document proposals use the shared extraction contracts.
"""

from collections.abc import Sequence
from datetime import datetime

from pydantic import Field, field_validator

from ..core.analysis import AnalysisResult, DecisionStatus, Provenance
from ..core.contracts import ContractModel, NonBlank
from ..core.models import EvidenceRef, ensure_utc


class LinkRecord(ContractModel):
    """Evidence-backed proposal/value, not canonical identity or publication authority."""

    link_id: NonBlank
    source_id: NonBlank
    target_id: NonBlank
    relation: NonBlank
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    rationale: str = ""
    evidence: tuple[EvidenceRef, ...] = ()
    method: NonBlank = "link-resolver"
    association: str | None = None
    run_id: str = ""
    info_horizon: datetime

    @field_validator("info_horizon")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    def to_result(self) -> AnalysisResult:
        # Analysis acceptance is not approval to publish a canonical graph fact.
        return AnalysisResult.create(
            subject_id=self.source_id,
            kind="link",
            status=DecisionStatus.ACCEPTED,
            value={
                "relation": self.relation,
                "target_id": self.target_id,
                "confidence": self.confidence,
                "rationale": self.rationale,
                "association": self.association,
                "link_id": self.link_id,
                "method": self.method,
            },
            provenance=Provenance(
                method=self.method,
                method_version="1",
                run_id=self.run_id,
                info_horizon=self.info_horizon,
            ),
            evidence=self.evidence,
        )


class AbstainedLink(ContractModel):
    source_id: NonBlank
    target_id: NonBlank
    relation: NonBlank
    score: float
    reason: str


def score_links(
    predicted: Sequence[tuple[str, str, str]],
    expected: Sequence[tuple[str, str, str]],
) -> dict[str, float]:
    """Measure exact (source, predicate, target) triples without a domain vocabulary."""
    predicted_set, expected_set = set(predicted), set(expected)
    true_positives = len(predicted_set & expected_set)
    precision = true_positives / len(predicted_set) if predicted_set else 1.0
    recall = true_positives / len(expected_set) if expected_set else 1.0
    return {
        "precision": precision,
        "recall": recall,
        "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0,
        "true_positives": float(true_positives),
    }
