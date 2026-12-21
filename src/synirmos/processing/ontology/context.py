"""Neutral trusted-host ontology-context port, not caller-supplied policy authority."""

from typing import Protocol, Self

from pydantic import model_validator

from ...core.context import ContextResult, ResultStatus
from ...core.contracts import ContractModel, NonBlank, json_fingerprint
from ...core.graph import ApprovalStatus
from ...core.ports.knowledge import KnowledgeReader
from .compiler import compile_schema
from .models import CompilationBinding, OntologyRelease


class ApprovedOntologyContext(ContractModel):
    """Trusted provider's verified release and the exact context it was read from.

    Constructing this value is not authentication. The host chooses/verifies the
    provider and reader; never deserialize these authorities from a model reply.
    """

    context: ContextResult
    release: OntologyRelease
    compilation: CompilationBinding
    activation_id: NonBlank

    @model_validator(mode="after")
    def exact_scope_binding(self) -> Self:
        if self.context.status != ResultStatus.COMPLETE:
            raise ValueError("ontology policy requires a complete context")
        scope = self.context.request.scope
        if scope.snapshot.ontology_release not in (None, self.activation_id):
            raise ValueError("ontology policy differs from the pinned release")
        if not any(
            r.entity_id == self.activation_id
            and r.labels == ("OntologyRelease",)
            and r.visibility.approval == ApprovalStatus.APPROVED
            for r in self.context.entities
        ):
            raise ValueError("ontology policy has no visible approved activation")
        point = scope.snapshot.point
        policy_cutoff = (
            point.info_horizon
            if self.context.request.ontology_policy
            else min(point.valid_time, point.info_horizon)
        )
        if self.release.created_at > policy_cutoff:
            raise ValueError("ontology policy release is beyond the source horizon")
        if (
            self.compilation.release_fingerprint != self.release.fingerprint
            or self.compilation.release_artifact_fingerprint
            != json_fingerprint(self.release.model_dump(mode="json"))
            or self.compilation.extraction_schema_fingerprint
            != compile_schema(self.release).fingerprint
        ):
            raise ValueError("ontology policy compilation is not bound to this exact release")
        return self


class OntologyContextProvider(Protocol):
    """Trusted runtime configuration, not an agent-selected release/backend.

    Read through the borrowed reader's exact pin/grant; authenticate activation,
    full artifact/membership and native compilation binding. Return the same
    complete admitted context so bounded reference retrieval can reuse it.
    """

    def select(self, *, reader: KnowledgeReader) -> ApprovedOntologyContext: ...

    def select_pinned(self, *, reader: KnowledgeReader) -> ApprovedOntologyContext: ...
