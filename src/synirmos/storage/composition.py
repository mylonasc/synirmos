"""Graph store composition: open stores, publish items, and open pinned read views."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from ..core.graph import GraphProfile, ReadView, WriteLimits
from ..core.limits import ReadLimits
from ..core.models import CoverageGap, GraphSettings
from ..core.temporal import ReadPoint
from .batches import MappingItem, iter_write_batches
from .readers import GestaltReadSessionFactory, PinnedReadSession

__all__ = ["open_graph_store", "open_read_session", "publish_items"]

LOCAL_WORKSPACE_MARKER = ".synirmos-local-v2"
LEGACY_WORKSPACE_MARKER = ".synirmos-local-v1"


def open_graph_store(
    path: str | Path,
    *,
    profile: GraphProfile,
    run_id: str,
    backend: str = "lmdb",
    reopen: bool = False,
    map_size_bytes: int | None = None,
):
    """Create a store with profile indexes; optionally reopen a populated directory.

    An invalid existing directory raises from the native opener. No fallback
    creates over it, and the configured backend applies only to creation.
    ``map_size_bytes`` sizes the LMDB address-space reservation for larger graphs.
    """

    from .backends.gestaltdb import GestaltGraphStore

    node_indexes = tuple(
        sorted({i.property_name for i in profile.indexes if i.entity_kind == "node"})
    )
    edge_indexes = tuple(
        sorted({i.property_name for i in profile.indexes if i.entity_kind == "edge"})
    )
    target = Path(path)
    opening = GestaltGraphStore.create
    if reopen and target.exists() and (not target.is_dir() or any(target.iterdir())):
        opening = GestaltGraphStore.open
    options: dict[str, object] = {"path": str(target), "backend": backend}
    if map_size_bytes is not None:
        options["map_size_bytes"] = map_size_bytes
    return opening(
        GraphSettings(**options),
        run_id=run_id,
        node_indexes=node_indexes,
        edge_indexes=edge_indexes,
    )


def publish_items(
    store,
    items: Iterable[MappingItem],
    *,
    mapper,
    run_id: str,
    capture_id: str,
    limits: WriteLimits | None = None,
    on_gap: Callable[[CoverageGap], None] | None = None,
) -> None:
    """Publish one mapping projection through bounded batches.

    Owns write-context assembly, encoded-size admission and the
    `prepare_reads` barrier on success. Gaps go to ``on_gap`` as encountered
    (preceding records may still be buffered), never to the writer. A gap
    with no handler raises. Earlier batches may already have committed if
    publishing or the callback fails. No aggregate write receipt is returned.
    """

    writer = store.writer(profile=mapper.profile, limits=limits)
    context = mapper.context(run_id=run_id, capture_id=capture_id)
    for batch in iter_write_batches(
        items,
        context=context,
        payload_size=writer.encoded_payload_bytes,
        limits=limits,
    ):
        if isinstance(batch, CoverageGap):
            if on_gap is None:
                raise ValueError(f"publication coverage gap requires a handler: {batch.code}")
            on_gap(batch)
        else:
            writer.write(batch)
    store.prepare_reads()


@contextmanager
def open_read_session(
    store,
    *,
    point: ReadPoint,
    graph_profile_fingerprint: str,
    limits: ReadLimits | None = None,
    through_commit: int | None = None,
    ontology_release: str | None = None,
    rule_pack_id: str | None = None,
    event_end: datetime | None = None,
) -> Iterator[PinnedReadSession]:
    """Pin and open a bounded neutral ``ReadView`` session over ``store``."""
    active_limits = limits or ReadLimits()
    with GestaltReadSessionFactory(store).open_pinned(
        point=point,
        graph_profile_fingerprint=graph_profile_fingerprint,
        scope_builder=lambda pin: ReadView(snapshot=pin, limits=active_limits),
        through_commit=through_commit,
        ontology_release=ontology_release,
        rule_pack_id=rule_pack_id,
        event_end=event_end,
    ) as session:
        yield session
