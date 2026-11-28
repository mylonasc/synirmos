"""Streaming neutral intent packing; source gaps remain explicit stream items."""

from collections.abc import Callable, Iterable, Iterator

from pydantic import ValidationError

from ..core.graph import EntityWrite, GraphWriteBatch, RelationshipWrite, WriteContext, WriteLimits
from ..core.models import CoverageGap

MappingItem = EntityWrite | RelationshipWrite | CoverageGap


class BatchPackingError(ValueError):
    """One complete record cannot fit the selected publication budget."""


def iter_write_batches(
    items: Iterable[MappingItem],
    *,
    context: WriteContext,
    limits: WriteLimits | None = None,
    payload_size: Callable[[GraphWriteBatch], int] | None = None,
) -> Iterator[GraphWriteBatch | CoverageGap]:
    """Retain only one bounded batch plus one lookahead record.

    Supply the concrete writer's ``encoded_payload_bytes`` for native admission;
    otherwise only neutral wire bytes are measured. Upstream must order endpoint
    entities before their edges. A capture is not one atomic transaction: a later
    oversized record/error may follow an already-published prefix; replay it.
    """
    limits = WriteLimits.model_validate((limits or WriteLimits()).model_dump(mode="json"))
    context = WriteContext.model_validate(context.model_dump(mode="json"))
    pending: list[EntityWrite | RelationshipWrite] = []

    def pack(records: list[EntityWrite | RelationshipWrite]) -> GraphWriteBatch | None:
        if len(records) > limits.max_records:
            return None
        destinations = [
            ("node", r.entity_id) if isinstance(r, EntityWrite) else ("edge", r.relationship_id)
            for r in records
        ]
        keys = [r.intent.version_key for r in records]
        if len(set(destinations)) != len(destinations) or len(set(keys)) != len(keys):
            return None  # Preserve ordered updates/retries in separate native batches.
        try:
            batch = GraphWriteBatch(
                context=context,
                entities=tuple(r for r in records if isinstance(r, EntityWrite)),
                relationships=tuple(r for r in records if isinstance(r, RelationshipWrite)),
                limits=limits,
            )
        except ValidationError as exc:
            if "write batch exceeds max_payload_bytes" not in str(exc):
                raise
            return None
        if payload_size is not None and payload_size(batch) > limits.max_payload_bytes:
            return None
        return batch

    packed = None
    for item in items:
        if isinstance(item, CoverageGap):
            yield item
            continue
        if not isinstance(item, (EntityWrite, RelationshipWrite)):
            raise TypeError("mapping streams must contain neutral writes or CoverageGap values")
        candidate = pack([*pending, item])
        if candidate is None:
            if packed is not None:
                yield packed
            pending = [item]
            packed = pack(pending)
            if packed is None:
                raise BatchPackingError("A complete mapping record exceeds the publication budget")
        else:
            pending.append(item)
            packed = candidate
    if packed is not None:
        yield packed
