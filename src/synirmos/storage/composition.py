"""Trusted host composition: open stores, publish items, scope sessions.

S4-01/S4-02/S4-04: these helpers collapse the manual multi-step assembly
(store settings + indexes, write context + batch loop + reads barrier,
restrict + open) into single calls. The trusted host still issues grants
and captures pins; this module does not authenticate or grant authority.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from ..core.graph import (
    GraphProfile,
    ScopeGrant,
    ScopeRequest,
    WriteLimits,
)
from ..core.models import CoverageGap, GraphSettings
from .batches import MappingItem, iter_write_batches
from .readers import GestaltReadSessionFactory, PinnedReadSession

if TYPE_CHECKING:
    from .write_policy import WritePolicy

__all__ = ["open_graph_store", "publish_items", "scoped_session"]

LOCAL_WORKSPACE_MARKER = ".synirmos-local-v2"
LEGACY_WORKSPACE_MARKER = ".synirmos-local-v1"


def open_graph_store(
    path: str | Path,
    *,
    profile: GraphProfile,
    run_id: str,
    backend: str = "lmdb",
    reopen: bool = False,
):
    """Create a store with profile indexes; optionally reopen a populated directory.

    An invalid existing directory raises from the native opener. No fallback
    creates over it, and the configured backend applies only to creation.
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
    return opening(
        GraphSettings(path=str(target), backend=backend),
        run_id=run_id,
        node_indexes=node_indexes,
        edge_indexes=edge_indexes,
    )


def publish_items(
    store,
    items: Iterable[MappingItem],
    *,
    mapper,
    policy: WritePolicy,
    run_id: str,
    capture_id: str,
    limits: WriteLimits | None = None,
    on_gap: Callable[[CoverageGap], None] | None = None,
) -> None:
    """Publish one mapping projection through bounded batches (S4-02).

    Owns write-context assembly, encoded-size admission and the
    `prepare_reads` barrier on success. Gaps go to ``on_gap`` as encountered
    (preceding records may still be buffered), never to the writer. A gap
    with no handler raises. Earlier batches may already have committed if
    publishing or the callback fails. No aggregate write receipt is returned.
    """

    writer = store.writer(profile=mapper.profile, policy=policy, limits=limits)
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
def scoped_session(
    store,
    *,
    grant: ScopeGrant,
    request: ScopeRequest,
) -> Iterator[PinnedReadSession]:
    """Narrow a trusted host-issued grant and verify its existing pin on open."""

    with GestaltReadSessionFactory(store).open(grant.restrict(request)) as session:
        yield session
