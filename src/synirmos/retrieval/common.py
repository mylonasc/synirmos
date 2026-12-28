"""Shared validation, positive-edge filtering, and citation helpers for retrieval."""

from __future__ import annotations

from ..core.extraction import is_positive_world_claim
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
    if not isinstance(scope, GraphScope) or scope.approvals != (ApprovalStatus.APPROVED,):
        raise ValueError("retrieval requires an approved-only scope")
    if expected_release_id is not None and (
        not isinstance(expected_release_id, str) or not expected_release_id.strip()
    ):
        raise ValueError("expected activation ID must be a nonblank string")


def positive_edge(record: RelationshipRecord) -> bool:
    """Ordinary traversal admits only positive, unqualified world-state edges."""
    return is_positive_world_claim(record.properties.to_dict())


_ALLOWED_ENCODINGS = frozenset({"utf-8", "utf-8-sig", "ascii", "latin-1"})


def citations(selected, evidence):
    by_id, resolved, missing = {e.evidence_id: e for e in evidence}, {}, set()
    for record in selected:
        identity = record.entity_id if hasattr(record, "entity_id") else record.relationship_id
        if not record.evidence_ids:
            missing.add(identity)
        for evidence_id in record.evidence_ids:
            item = by_id.get(evidence_id)
            if item is None:
                missing.add(identity)
                continue
            props = item.properties.to_dict()
            quote = props.get("quote")
            encoding = props.get("encoding", "utf-8")
            if (
                item.span is None
                or not isinstance(quote, str)
                or not isinstance(encoding, str)
                or encoding.lower() not in _ALLOWED_ENCODINGS
            ):
                missing.add(identity)
                continue
            byte_encoding = "utf-8" if encoding.lower() == "utf-8-sig" else encoding
            try:
                quote_len = len(quote.encode(byte_encoding))
            except UnicodeEncodeError:
                missing.add(identity)
                continue
            span_len = item.span.end - item.span.start
            valid_len = quote_len == span_len or (
                encoding.lower() == "utf-8-sig" and span_len == quote_len + 3
            )
            if not valid_len:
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
