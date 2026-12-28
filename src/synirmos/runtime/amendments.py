"""Shared head-checked review and entity-amendment helpers for runtime composers."""

from __future__ import annotations

from ..core.context import ContextRequest, KnowledgeQuery, ResultStatus
from ..core.graph import ApprovalStatus, EntityWrite, GraphScope
from .publication import PublicationError

__all__ = [
    "amended_entity_fields",
    "entity_unchanged",
    "read_review_entities",
    "require_review_head_scope",
]


def require_review_head_scope(reader, ontology, *, label: str) -> GraphScope:
    """Require an approved-only current-head pin with matching pinned ontology."""

    scope = reader.scope
    is_at_head = getattr(reader, "is_at_head", None)
    if (
        not callable(is_at_head)
        or not isinstance(scope, GraphScope)
        or scope.approvals != (ApprovalStatus.APPROVED,)
        or ontology.activation_id != scope.snapshot.ontology_release
        or ontology.context.request.scope != scope
        or not is_at_head()
    ):
        raise PublicationError(
            f"{label} requires the current commit prefix and same-pin approved ontology"
        )
    return scope


def read_review_entities(
    reader,
    entity_ids: tuple[str, ...],
    *,
    subject_id: str,
    label: str,
):
    """Load exact review target entities and require a complete, gap-free result."""

    request = ContextRequest(
        subject_id=subject_id,
        scope=reader.scope,
        query=KnowledgeQuery(entity_ids=entity_ids),
    )
    result = reader.read(request)
    if result.request != request or result.status != ResultStatus.COMPLETE or result.gaps:
        raise PublicationError(
            f"the review pin does not expose a complete selection for this {label}"
        )
    return result


def entity_unchanged(proposed: EntityWrite, current) -> bool:
    """True when proposed entity content, visibility, and evidence match current."""

    return proposed.model_dump(exclude={"intent"}) == current.model_dump(exclude={"version_id"})


def amended_entity_fields(current, review, valid) -> dict:
    """Preserve record identity/membership/evidence while updating review clock and valid interval."""

    return current.model_dump(exclude={"version_id"}) | {
        "visibility": current.visibility.model_copy(
            update={
                "reviewed_at": review.decided_at,
                "timing": current.visibility.timing.model_copy(update={"valid": valid}),
            }
        )
    }
