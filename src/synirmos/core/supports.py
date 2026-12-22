"""Public, backend-neutral contracts for reviewed published-support amendments."""

from datetime import datetime
from typing import Self

from pydantic import field_validator, model_validator

from .contracts import ContractModel, NonBlank, contract_id
from .extraction import ClaimPolarity
from .graph import ApprovedVersionReview, Properties, RelationshipRecord, WriteOperation
from .primitives import ensure_utc
from .temporal import ValidInterval


class PublishedSupportRef(ContractModel):
    relationship_id: NonBlank
    source_id: NonBlank
    target_id: NonBlank
    version_id: NonBlank

    @classmethod
    def from_record(cls, record: RelationshipRecord) -> Self:
        return cls(
            relationship_id=record.relationship_id,
            source_id=record.source_id,
            target_id=record.target_id,
            version_id=record.version_id,
        )


class SupportCorrection(ContractModel):
    """Revise polarity or replace the admitted attributes, never change identity or evidence."""

    polarity: ClaimPolarity | None = None
    attributes: Properties | None = None

    @model_validator(mode="after")
    def not_empty(self) -> Self:
        if self.polarity is None and self.attributes is None:
            raise ValueError("a correction must change polarity or attributes")
        return self


class ReviewedSupportChange(ContractModel):
    target: PublishedSupportRef
    review: ApprovedVersionReview
    valid: ValidInterval
    correction: SupportCorrection | None = None

    @property
    def operation(self) -> WriteOperation:
        return WriteOperation.RETRACT if self.correction is None else WriteOperation.CORRECT

    @property
    def version_key(self) -> str:
        return contract_id("published-support-review", self.review.decision_id)


class ReviewedSameAs(ContractModel):
    """Audited payload of one approved identity decision; observed records stay intact."""

    left_id: NonBlank
    right_id: NonBlank
    decision_id: NonBlank
    actor_id: NonBlank
    rationale: NonBlank
    decided_at: datetime

    @field_validator("decided_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @model_validator(mode="after")
    def distinct_individuals(self) -> Self:
        if self.left_id == self.right_id:
            raise ValueError("an identity decision requires two distinct individuals")
        return self

    @property
    def endpoints(self) -> tuple[str, str]:
        first, second = sorted((self.left_id, self.right_id))
        return first, second


class PublishedEqualityRef(ContractModel):
    """Exact audited decision record and the version it targets."""

    entity_id: NonBlank
    version_id: NonBlank


class ReviewedEqualityMerge(ContractModel):
    """Approve that two published individuals denote the same entity over an interval."""

    left_id: NonBlank
    right_id: NonBlank
    valid: ValidInterval
    review: ApprovedVersionReview
    revision: PublishedEqualityRef | None = None

    @model_validator(mode="after")
    def distinct_individuals(self) -> Self:
        if self.left_id == self.right_id:
            raise ValueError("an identity decision requires two distinct individuals")
        return self

    @property
    def decision(self) -> ReviewedSameAs:
        return ReviewedSameAs(
            left_id=self.left_id,
            right_id=self.right_id,
            decision_id=self.review.decision_id,
            actor_id=self.review.actor_id,
            rationale=self.review.rationale,
            decided_at=self.review.decided_at,
        )

    @property
    def version_key(self) -> str:
        return contract_id("reviewed-equality-merge", self.review.decision_id)


class ReviewedEqualityUnmerge(ContractModel):
    """Retract one exact approved decision version; nothing observed is rewritten."""

    target: PublishedEqualityRef
    review: ApprovedVersionReview
    valid: ValidInterval

    @property
    def version_key(self) -> str:
        return contract_id("reviewed-equality-unmerge", self.review.decision_id)
