"""Streaming neutral intent packing; source gaps remain explicit stream items."""

from collections.abc import Callable, Iterable, Iterator

from pydantic import ValidationError

from ..core.graph import EntityWrite, GraphWriteBatch, RelationshipWrite, WriteContext, WriteLimits
from ..core.models import CoverageGap

MappingItem = EntityWrite | RelationshipWrite | CoverageGap


class BatchPackingError(ValueError):
    """One complete record cannot fit the selected publication budget."""


class BatchBudget:
    """Exact incremental framing for neutral arrays and the native intents object."""

    def __init__(
        self,
        context: WriteContext,
        limits: WriteLimits,
        encoded_base: int,
        *,
        neutral_checked: bool = False,
    ):
        self.limits = limits
        self.encoded_base = encoded_base
        # A subset of a validated observation already fits its original neutral cap.
        self.neutral_base = (
            0
            if neutral_checked
            else len(GraphWriteBatch(context=context, limits=limits).model_dump_json().encode())
        )
        self.reset()

    def reset(self) -> None:
        self.nodes = self.edges = 0
        self.neutral = self.neutral_base
        self.encoded = self.encoded_base

    def append(self, item: EntityWrite | RelationshipWrite, encoded: int) -> bool:
        """Consume the record, starting a new group if necessary. Return True on split."""
        node = isinstance(item, EntityWrite)
        wire = len(item.model_dump_json().encode()) if self.neutral_base else 0
        count = self.nodes + self.edges
        neutral_delta = wire + bool(self.nodes if node else self.edges) if self.neutral_base else 0
        encoded_delta = encoded + bool(count) if self.encoded_base else 0
        cap = self.limits.max_payload_bytes
        split = (
            count >= self.limits.max_records
            or self.neutral + neutral_delta > cap
            or self.encoded + encoded_delta > cap
        )
        if split:
            if self.neutral_base + wire > cap or self.encoded_base + encoded > cap:
                raise BatchPackingError("A complete mapping record exceeds the publication budget")
            self.reset()
            neutral_delta, encoded_delta = wire, encoded
        self.neutral += neutral_delta
        self.encoded += encoded_delta
        self.nodes += node
        self.edges += not node
        return split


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

    # Fast O(B) incremental packing when no custom non-additive payload_size is given
    # (supports both neutral-only sizing and GestaltGraphWriter.encoded_payload_bytes).
    incremental_sizer = None
    if payload_size is not None:
        owner = getattr(payload_size, "__self__", None)
        factory = (
            getattr(owner, "_incremental_encoded_sizer", None)
            if getattr(payload_size, "__name__", None) == "encoded_payload_bytes"
            else None
        )
        if callable(factory):
            incremental_sizer = factory(context)

    if payload_size is None or incremental_sizer is not None:
        encoded_base, record_encoded = (
            incremental_sizer if incremental_sizer is not None else (0, None)
        )
        entities: list[EntityWrite] = []
        relationships: list[RelationshipWrite] = []
        seen_destinations: set[tuple[str, str]] = set()
        seen_keys: set[str] = set()
        budget = BatchBudget(context, limits, encoded_base)

        def _flush() -> GraphWriteBatch:
            batch = GraphWriteBatch(
                context=context,
                entities=tuple(entities),
                relationships=tuple(relationships),
                limits=limits,
            )
            entities.clear()
            relationships.clear()
            seen_destinations.clear()
            seen_keys.clear()
            return batch

        for item in items:
            if isinstance(item, CoverageGap):
                yield item
                continue
            if not isinstance(item, (EntityWrite, RelationshipWrite)):
                raise TypeError("mapping streams must contain neutral writes or CoverageGap values")
            is_entity = isinstance(item, EntityWrite)
            dest = ("node", item.entity_id) if is_entity else ("edge", item.relationship_id)
            key = item.intent.version_key
            item_encoded = 0 if record_encoded is None else record_encoded(item)
            if dest in seen_destinations or key in seen_keys:
                yield _flush()
                budget.reset()
            try:
                split = budget.append(item, item_encoded)
            except BatchPackingError:
                # Preserve the streaming packer's already-valid prefix.
                if entities or relationships:
                    yield _flush()
                raise
            if split:
                yield _flush()
            if is_entity:
                entities.append(item)
            else:
                relationships.append(item)
            seen_destinations.add(dest)
            seen_keys.add(key)
        if entities or relationships:
            yield _flush()
        return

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
