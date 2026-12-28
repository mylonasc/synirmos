"""Explicit write policy for hosted applications."""

from pydantic import field_validator

from ..core.contracts import SHA256, ContractModel, NonBlank
from ..core.graph import ApprovalStatus, Visibility
from .errors import WritePolicyError


class WritePolicy(ContractModel):
    """Host-issued write scope after authentication; never accept from model output."""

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
