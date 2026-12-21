"""Public, backend-neutral contracts for reviewed published-support amendments."""

from typing import Self

from pydantic import model_validator

from .contracts import ContractModel, NonBlank, contract_id
from .extraction import ClaimPolarity
from .graph import ApprovedVersionReview, Properties, RelationshipRecord, WriteOperation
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
