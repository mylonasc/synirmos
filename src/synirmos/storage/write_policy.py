"""Finite application-issued write authority, not authentication by deserialization."""

from pydantic import Field, StrictInt, field_validator

from ..core.contracts import SHA256, ContractModel, NonBlank
from ..core.graph import ApprovalStatus, Visibility
from .errors import GraphError


class WritePolicyError(GraphError):
    """The trusted writer policy does not admit this destination or payload."""


class WritePolicy(ContractModel):
    """Runtime supplies this after authentication/approval, never from model output.

    All memberships must be granted, not merely one intersecting collection.
    Existing destinations and referenced endpoints are checked as well as new
    payloads. Approval values are admissible statuses, not proof of a review.
    """

    principal_id: NonBlank
    authorization_fingerprint: SHA256
    source_instances: tuple[NonBlank, ...]
    collection_ids: tuple[NonBlank, ...]
    approvals: tuple[ApprovalStatus, ...] = (ApprovalStatus.PROPOSED,)
    ontology_release: NonBlank | None = None

    @field_validator("source_instances", "collection_ids", "approvals")
    @classmethod
    def canonical_sets(cls, values: tuple) -> tuple:
        return tuple(sorted(set(values)))

    def check(self, visibility: Visibility) -> None:
        if (
            visibility.source_instance not in self.source_instances
            or not visibility.collection_ids
            or not set(visibility.collection_ids).issubset(self.collection_ids)
            or visibility.approval not in self.approvals
        ):
            raise WritePolicyError("Write policy denies source, collection or approval visibility")


class WriteHistoryLimits(ContractModel):
    """Cumulative audited-version/JSON-byte admission per batch, not hard native RSS/I/O.

    Native indexed history can materialize candidates/authenticate sibling records
    before yielding. These caps stop application hydration, not that native work.
    """

    max_versions: StrictInt = Field(default=4096, ge=1)
    max_payload_bytes: StrictInt = Field(default=16 * 1024 * 1024, ge=1)
