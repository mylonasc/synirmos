"""Trusted host composition: open stores, publish items, scope sessions.

S4-01/S4-02/S4-04: these helpers collapse the manual multi-step assembly
(store settings + indexes, write context + batch loop + reads barrier,
pin + grant + restrict + open) into single calls. Every trust boundary —
principal, authorization, sources, collections, approvals, limits, point,
release pin — remains an explicit caller argument. Mechanics underneath
(`create`, `writer`, `pin`, `open`) are unchanged.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from ..core.contracts import json_fingerprint
from ..core.graph import (
    ApprovalStatus,
    GraphProfile,
    GraphScope,
    ScopeGrant,
    ScopeRequest,
)
from ..core.limits import ReadLimits
from ..core.models import GraphSettings
from ..core.temporal import ReadPoint
from .batches import MappingItem, iter_write_batches
from .readers import GestaltReadSessionFactory, PinnedReadSession
from .write_policy import WritePolicy

__all__ = ["open_graph_store", "publish_items", "scoped_session"]


def open_graph_store(
    path: str | Path, *, profile: GraphProfile, run_id: str, backend: str = "lmdb"
):
    """Open a store with node/edge indexes derived from the profile (S4-01)."""

    from .backends.gestaltdb import GestaltGraphStore

    node_indexes = tuple(
        sorted({i.property_name for i in profile.indexes if i.entity_kind == "node"})
    )
    edge_indexes = tuple(
        sorted({i.property_name for i in profile.indexes if i.entity_kind == "edge"})
    )
    return GestaltGraphStore.create(
        GraphSettings(path=str(path), backend=backend),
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
    limits=None,
) -> None:
    """Publish one mapping projection through bounded batches (S4-02).

    Owns write-context assembly, encoded-size admission and the
    `prepare_reads` barrier. Idempotent replay and conflicting-reuse failure
    come from the mapper's fixed retry keys, unchanged.
    """

    writer = store.writer(profile=mapper.profile, policy=policy, limits=limits)
    context = mapper.context(run_id=run_id, capture_id=capture_id)
    for batch in iter_write_batches(
        items,
        context=context,
        payload_size=writer.encoded_payload_bytes,
        limits=limits,
    ):
        writer.write(batch)
    store.prepare_reads()


@contextmanager
def scoped_session(
    store,
    *,
    profile: GraphProfile,
    point: ReadPoint,
    source_instances: tuple,
    collection_ids: tuple,
    approvals: tuple[ApprovalStatus, ...] = (ApprovalStatus.APPROVED,),
    principal_id: str = "trusted-host",
    authorization_fingerprint: str | None = None,
    limits: ReadLimits | None = None,
    ontology_release: str | None = None,
) -> Iterator[PinnedReadSession]:
    """Open a pinned session without hand-assembling pin/grant/restrict (S4-04)."""

    factory = GestaltReadSessionFactory(store)
    pin = factory.pin(
        point=point,
        graph_profile_fingerprint=profile.fingerprint,
        ontology_release=ontology_release,
    )
    grant = ScopeGrant(
        principal_id=principal_id,
        authorization_fingerprint=authorization_fingerprint or json_fingerprint("trusted"),
        snapshot=pin,
        collection_ids=tuple(collection_ids),
        source_instances=tuple(source_instances),
        approvals=tuple(approvals),
        limits=limits or ReadLimits(),
    )
    scope: GraphScope = grant.restrict(ScopeRequest(point=point, limits=grant.limits))
    with factory.open(scope) as session:
        yield session
