"""Source-independent GestaltDB ownership, neutral writer and explicit readiness.

Convenience current/valid-time reads are not scoped knowledge readers. D3 owns
collection/approval/knowledge-horizon enforcement and pinned borrowed sessions.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, Self

from gestaltdb.graphdb import GraphDB
from gestaltdb.versioning import EdgeVersion, NodeVersion

from ...core.models import GraphSettings, ensure_utc
from ..errors import GraphClosedError, GraphError, IndexNotReadyError

if TYPE_CHECKING:
    from ...core.graph import GraphProfile, WriteHistoryLimits, WriteLimits
    from ..write_policy import WritePolicy
    from .gestaltdb_writes import GestaltGraphWriter


class GestaltGraphStore:
    """Own one handle. No source mappings, repository defaults or per-record writes."""

    def __init__(
        self,
        db: GraphDB,
        *,
        run_id: str,
        node_indexes: Sequence[str] = (),
        edge_indexes: Sequence[str] = (),
    ) -> None:
        self._db = db
        self._run_id = run_id
        self._closed = False
        self._local_dataset = False
        self._node_indexes = tuple(node_indexes)
        self._edge_indexes = tuple(edge_indexes)

    @classmethod
    def create(
        cls,
        settings: GraphSettings | None,
        *,
        run_id: str,
        overwrite: bool | None = None,
        node_indexes: Sequence[str] = (),
        edge_indexes: Sequence[str] = (),
    ) -> Self:
        resolved = settings or GraphSettings()
        db = GraphDB.create(
            resolved.path,
            backend=resolved.backend,
            overwrite=resolved.overwrite if overwrite is None else overwrite,
            backend_options=resolved.backend_options(),
        )
        return cls._initialized(db, run_id, node_indexes, edge_indexes)

    @classmethod
    def open(
        cls,
        settings: GraphSettings | None,
        *,
        run_id: str,
        node_indexes: Sequence[str] = (),
        edge_indexes: Sequence[str] = (),
    ) -> Self:
        resolved = settings or GraphSettings()
        db = GraphDB.open(resolved.path, backend_options=resolved.backend_options())
        return cls._initialized(db, run_id, node_indexes, edge_indexes)

    @classmethod
    def _initialized(
        cls,
        db: GraphDB,
        run_id: str,
        node_indexes: Sequence[str],
        edge_indexes: Sequence[str],
    ) -> Self:
        store = cls(db, run_id=run_id, node_indexes=node_indexes, edge_indexes=edge_indexes)
        try:
            store.ensure_indexes()
        except BaseException:
            store.close()
            raise
        return store

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @property
    def run_id(self) -> str:
        return self._run_id

    @property
    def database_id(self) -> str:
        """Native dataset identity, also carried by snapshot pins."""
        return self._db.database_id

    @property
    def is_closed(self) -> bool:
        return self._closed

    def _ensure_open(self, operation: str) -> None:
        if self._closed:
            raise GraphClosedError(operation)

    def _check_run(self, run_id: str) -> None:
        if run_id != self._run_id:
            raise GraphError(
                f"Single writer holds run {self._run_id!r}; refusing writes for run {run_id!r}"
            )

    def ensure_indexes(self) -> None:
        self._ensure_open("declare indexes")
        statistics = self._db.index_statistics()
        for name in self._node_indexes:
            if name not in statistics.get("indexed_node_properties", ()):
                self._db.create_node_property_index(name)
        for name in self._edge_indexes:
            if name not in statistics.get("indexed_edge_properties", ()):
                self._db.create_edge_property_index(name)

    def stale_indexes(self) -> tuple[str, ...]:
        self._ensure_open("inspect indexes")
        return tuple(self._db.stale_indexes())

    def rebuild_deferred(self) -> dict[str, int]:
        self._ensure_open("rebuild indexes")
        return dict(self._db.rebuild_deferred_indexes())

    def check_ready(self) -> None:
        self._ensure_open("check index readiness")
        statistics = self._db.index_statistics()
        missing_nodes = set(self._node_indexes) - set(statistics.get("indexed_node_properties", ()))
        missing_edges = set(self._edge_indexes) - set(statistics.get("indexed_edge_properties", ()))
        stale = self.stale_indexes()
        if missing_nodes or missing_edges or stale:
            raise IndexNotReadyError(
                f"Indexes not ready: node={sorted(missing_nodes)}, edge={sorted(missing_edges)}, "
                f"stale={stale}; call prepare_reads() on the writer"
            )

    def prepare_reads(self) -> None:
        """Writer-owned declaration/rebuild barrier, never called implicitly by reads."""
        self.ensure_indexes()
        if self.stale_indexes():
            self.rebuild_deferred()
        self.check_ready()

    def writer(
        self,
        *,
        profile: GraphProfile,
        policy: WritePolicy | None = None,
        limits: WriteLimits | None = None,
        history_limits: WriteHistoryLimits | None = None,
    ) -> GestaltGraphWriter:
        from .gestaltdb_writes import GestaltGraphWriter

        return GestaltGraphWriter(
            self,
            profile=profile,
            policy=policy,
            limits=limits,
            history_limits=history_limits,
        )

    def node_as_of(self, logical_id: str, valid_time: datetime) -> dict[str, Any] | None:
        self.check_ready()
        found = self._db.temporal.get_node_as_of(logical_id, valid_time=ensure_utc(valid_time))
        return dict(found.node.properties) if found is not None else None

    def query_local(self, query: str, parameters: dict[str, object] | None = None):
        """Native read-snapshot query; never use as an application scope boundary."""
        self.check_ready()
        return self._db.query(query, parameters, read_snapshot=True)

    def edge_as_of(self, edge_id: str, valid_time: datetime) -> dict[str, Any] | None:
        self.check_ready()
        found = self._db.temporal.get_edge_as_of(edge_id, valid_time=ensure_utc(valid_time))
        return dict(found.edge.properties) if found is not None else None

    def node_history(self, logical_id: str) -> tuple[NodeVersion, ...]:
        self.check_ready()
        return tuple(self._db.temporal.iter_node_versions(logical_id))

    def edge_history(self, edge_id: str) -> tuple[EdgeVersion, ...]:
        self.check_ready()
        return tuple(self._db.temporal.iter_edge_versions(edge_id))

    def current_node(self, logical_id: str) -> dict[str, Any] | None:
        self.check_ready()
        found = self._db.get_node(logical_id)
        return dict(found.properties) if found is not None else None

    def current_edge(self, logical_id: str) -> dict[str, Any] | None:
        self.check_ready()
        found = self._db.get_edge(logical_id)
        return dict(found.properties) if found is not None else None

    def existing_current_ids(
        self, node_ids: Sequence[str], edge_ids: Sequence[str]
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Return the subset of logical IDs that currently exist in LMDB (O(1) per ID)."""
        self.check_ready()
        present_nodes = tuple(nid for nid in node_ids if self._db.get_node(nid) is not None)
        present_edges = tuple(eid for eid in edge_ids if self._db.get_edge(eid) is not None)
        return present_nodes, present_edges

    def find_nodes(self, label: str, property_name: str, value: Any) -> list[dict[str, Any]]:
        self.check_ready()
        if property_name not in self._db.index_statistics().get("indexed_node_properties", ()):
            raise IndexNotReadyError(f"No declared node property index for {property_name!r}")
        return [
            dict(node.properties)
            for node in self._db.nodes_by_label_property(label, property_name, value)
        ]

    def neighbors(self, logical_id: str, edge_type: str, direction: str = "out") -> list[str]:
        self.check_ready()
        return [
            node.decode("utf-8") if isinstance(node, bytes) else str(node)
            for node in self._db.neighbors_by_edge_type(logical_id, edge_type, direction)
        ]

    def label_counts(self, labels: Sequence[str]) -> dict[str, int]:
        self.check_ready()
        return {label: self._db.count_nodes_by_label(label) for label in labels}

    def edge_counts(self, edge_types: Sequence[str]) -> dict[str, int]:
        self.check_ready()
        return {edge_type: self._db.count_edges_by_type(edge_type) for edge_type in edge_types}

    def all_label_counts(self) -> dict[str, int]:
        self.check_ready()
        return {str(k): int(v) for k, v in self._db.node_label_counts().items()}

    def all_relation_counts(self) -> dict[str, int]:
        self.check_ready()
        return {str(k): int(v) for k, v in self._db.relation_type_counts().items()}

    def nodes_with_label(self, label: str) -> list[tuple[str, tuple[str, ...], dict[str, Any]]]:
        self.check_ready()
        return [
            (str(node.id), tuple(str(lbl) for lbl in node.labels), dict(node.properties))
            for node in self._db.nodes_by_label(label)
        ]

    def get_nodes_batch(
        self, node_ids: Sequence[str]
    ) -> dict[str, tuple[tuple[str, ...], dict[str, Any]]]:
        self.check_ready()
        if not node_ids:
            return {}
        unique_ids = list(dict.fromkeys(node_ids))
        found = self._db.get_nodes(unique_ids)
        out: dict[str, tuple[tuple[str, ...], dict[str, Any]]] = {}
        for nid, node in zip(unique_ids, found, strict=True):
            if node is not None:
                out[nid] = (tuple(str(lbl) for lbl in node.labels), dict(node.properties))
        return out

    def get_edge_record(self, edge_id: str) -> tuple[str, str, str, dict[str, Any]] | None:
        self.check_ready()
        edge = self._db.get_edge(edge_id)
        if edge is None:
            return None
        return (
            str(edge.source),
            str(edge.get_type),
            str(edge.target),
            dict(edge.properties),
        )

    def incident_edge_ids(self, node_id: str, edge_type: str, direction: str = "out") -> list[str]:
        self.check_ready()
        return [
            eid.decode("utf-8") if isinstance(eid, bytes) else str(eid)
            for eid in self._db.edges_by_edge_type(node_id, edge_type, direction)
        ]

    def edge_ids_by_type(self, edge_type: str) -> list[str]:
        self.check_ready()
        return [
            eid.decode("utf-8") if isinstance(eid, bytes) else str(eid)
            for eid in self._db.iter_edge_ids_by_type(edge_type)
        ]

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._db.close()
