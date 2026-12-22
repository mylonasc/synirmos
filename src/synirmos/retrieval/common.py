"""Shared validation, positive-edge filtering, and citation helpers for retrieval."""

from __future__ import annotations

from ..core.extraction import ClaimPolarity
from ..core.graph import ApprovalStatus, GraphScope, RelationshipRecord

__all__ = ["citations", "positive_edge", "require_arguments"]


def require_arguments(
    scope: GraphScope,
    reader,
    expected_release_id: str | None,
    top_k: int,
    max_hops: int,
    max_fanout: int,
) -> None:
    if (
        any(type(n) is not int for n in (top_k, max_hops, max_fanout))
        or top_k < 1
        or max_hops < 0
        or max_fanout < 1
    ):
        raise ValueError("retrieval bounds must be positive integers (hops may be zero)")
    if reader.scope != scope:
        raise ValueError("retrieval scope differs from the borrowed reader")
    if scope.approvals != (ApprovalStatus.APPROVED,):
        raise ValueError("retrieval requires an approved-only scope")
    if expected_release_id is not None and (
        not isinstance(expected_release_id, str) or not expected_release_id.strip()
    ):
        raise ValueError("expected activation ID must be a nonblank string")


def positive_edge(record: RelationshipRecord) -> bool:
    """Ordinary traversal admits only positive, unqualified world-state edges."""
    fields = record.properties.to_dict()
    return (
        fields.get("polarity", ClaimPolarity.POSITIVE) == ClaimPolarity.POSITIVE
        and fields.get("epistemic_world", "world") == "world"
        and fields.get("holder_agent_id") is None
    )


def citations(selected, evidence):
    by_id, resolved, missing = {e.evidence_id: e for e in evidence}, {}, set()
    for record in selected:
        identity = record.entity_id if hasattr(record, "entity_id") else record.relationship_id
        if not record.evidence_ids:
            missing.add(identity)
        for evidence_id in record.evidence_ids:
            item = by_id[evidence_id]
            quote = item.properties.to_dict().get("quote")
            if (
                item.span is None
                or not isinstance(quote, str)
                or len(quote.encode("utf-8")) != item.span.end - item.span.start
            ):
                missing.add(identity)
                continue
            resolved[evidence_id] = {
                "evidence_id": evidence_id,
                "version_id": item.version_id,
                "quote": quote,
                "span": item.span.model_dump(mode="json"),
                "source_instance": item.visibility.source_instance,
            }
    return [resolved[i] for i in sorted(resolved)], missing
