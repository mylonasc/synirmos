"""Source-neutral GestaltDB persistence and graph-v1 compatibility mechanics.

History and mutable projections remain separate native layers. Legacy writes
retain their per-record publication/identity behavior; neutral transactional
batches are a separate adapter. Readers never repair indexes here.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, Self

from gestaltdb.graphdb import Edge, GraphDB, IndexMaintenanceMode, Node, TemporalVersionError

from ...core.models import GraphSettings, ensure_utc
from ..errors import GraphClosedError, GraphError, IndexNotReadyError
from ..records import EntityWrite, RelationshipWrite, VersionRecord, WriteReport

if TYPE_CHECKING:
    from ...core.graph import GraphProfile, WriteLimits
    from ..write_policy import WriteHistoryLimits, WritePolicy
    from .gestaltdb_writes import GestaltGraphWriter

_VERSION_NAMESPACE = uuid.NAMESPACE_URL


def _provenance(write: EntityWrite | RelationshipWrite) -> dict[str, Any]:
    return {
        "prov_run_id": write.run_id,
        "prov_origin": write.origin,
        "prov_origin_id": write.origin_id,
        "prov_event_id": write.event_id,
        "prov_info_horizon": write.info_horizon.isoformat(),
        "prov_evidence_ids": sorted(write.evidence_ids),
    }


def _version_id(logical_id: str, valid_from: datetime, event_id: str, fingerprint: str) -> str:
    material = "|".join(["graph-v1", logical_id, valid_from.isoformat(), fingerprint, event_id])
    return str(uuid.uuid5(_VERSION_NAMESPACE, material))


def _fingerprint(properties: dict[str, Any]) -> str:
    # Compatibility codec only: never use this for neutral JSON-only identities.
    canonical = json.dumps(properties, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _instant_to_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return ensure_utc(value)
    to_datetime = getattr(value, "to_datetime", None)
    if callable(to_datetime):
        return ensure_utc(to_datetime())
    return None


def _valid_interval(valid_from: datetime) -> tuple[datetime, None]:
    return (ensure_utc(valid_from), None)


class GestaltGraphStore:
    """Own one single-writer handle; all vocabulary/index requirements are explicit.

    No repository indexes or count defaults are installed implicitly. Startup
    declares supplied indexes; ``prepare_reads`` is the writer-owned rebuild
    barrier. Reads only check readiness, without hidden writes.
    """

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
        cls, db: GraphDB, run_id: str, node_indexes: Sequence[str], edge_indexes: Sequence[str]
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
    def is_closed(self) -> bool:
        return self._closed

    def _ensure_open(self, operation: str) -> None:
        if self._closed:
            raise GraphClosedError(operation)

    def ensure_indexes(self) -> None:
        """Declare explicit property indexes; safe to call on every open."""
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
        """Verify declarations and freshness without modifying the database."""
        self._ensure_open("check index readiness")
        statistics = self._db.index_statistics()
        missing_nodes = set(self._node_indexes) - set(statistics.get("indexed_node_properties", ()))
        missing_edges = set(self._edge_indexes) - set(statistics.get("indexed_edge_properties", ()))
        stale = self.stale_indexes()
        if missing_nodes or missing_edges or stale:
            raise IndexNotReadyError(
                f"Indexes not ready: node={sorted(missing_nodes)}, "
                f"edge={sorted(missing_edges)}, stale={stale}; call prepare_reads() on the writer"
            )

    def prepare_reads(self) -> None:
        """Explicit writer-owned declaration/rebuild/readiness barrier."""
        self.ensure_indexes()
        if self.stale_indexes():
            self.rebuild_deferred()
        self.check_ready()

    def writer(
        self,
        *,
        profile: GraphProfile,
        policy: WritePolicy,
        limits: WriteLimits | None = None,
        history_limits: WriteHistoryLimits | None = None,
    ) -> GestaltGraphWriter:
        """Borrow policy-bound neutral publication; the store retains ownership."""
        from .gestaltdb_writes import GestaltGraphWriter

        return GestaltGraphWriter(
            self, profile=profile, policy=policy, limits=limits, history_limits=history_limits
        )

    def write_entities(
        self,
        entities: Iterable[EntityWrite],
        *,
        analysis_run_id: str,
        defer_indexes: bool = False,
    ) -> WriteReport:
        self._ensure_open("write entities")
        self._check_run(analysis_run_id)
        written = duplicates = 0
        mode = IndexMaintenanceMode.DEFER if defer_indexes else IndexMaintenanceMode.MAINTAIN
        for write in entities:
            if self._write_entity(write, mode):
                written += 1
            else:
                duplicates += 1
        return WriteReport(
            run_id=self._run_id, entities_written=written, entities_duplicate=duplicates
        )

    def write_relationships(
        self,
        relationships: Iterable[RelationshipWrite],
        *,
        analysis_run_id: str,
        defer_indexes: bool = False,
    ) -> WriteReport:
        self._ensure_open("write relationships")
        self._check_run(analysis_run_id)
        written = duplicates = 0
        mode = IndexMaintenanceMode.DEFER if defer_indexes else IndexMaintenanceMode.MAINTAIN
        for write in relationships:
            if self._write_relationship(write, mode):
                written += 1
            else:
                duplicates += 1
        return WriteReport(
            run_id=self._run_id,
            relationships_written=written,
            relationships_duplicate=duplicates,
        )

    def _check_run(self, analysis_run_id: str) -> None:
        if analysis_run_id != self._run_id:
            raise GraphError(
                f"Single writer holds run {self._run_id!r}; "
                f"refusing writes for run {analysis_run_id!r}"
            )

    def _write_entity(self, write: EntityWrite, mode: IndexMaintenanceMode) -> bool:
        properties = {**write.properties, **_provenance(write)}
        version_id = _version_id(
            write.logical_id, write.valid_from, write.event_id, _fingerprint(properties)
        )
        node = Node(node_id=write.logical_id, labels=list(write.labels), properties=properties)
        try:
            self._db.temporal.put_node_version(
                node,
                valid=_valid_interval(write.valid_from),
                version_id=version_id,
                metadata={"run_id": self._run_id, "event_id": write.event_id},
                index_mode=mode,
            )
        except TemporalVersionError as exc:
            if "already exists" not in str(exc):
                raise
            existing = self._db.temporal.get_node_version(version_id)
            if existing is None or dict(existing.node.properties) != properties:
                raise GraphError(
                    f"Conflicting write for version {version_id} "
                    f"({write.logical_id}); stored payload differs"
                ) from exc
            self._db.put_node(node)
            return False
        self._db.put_node(node)
        return True

    def _write_relationship(self, write: RelationshipWrite, mode: IndexMaintenanceMode) -> bool:
        properties = {"type": write.edge_type, **write.properties, **_provenance(write)}
        version_id = _version_id(
            write.edge_id, write.valid_from, write.event_id, _fingerprint(properties)
        )
        edge = Edge(
            edge_id=write.edge_id, source=write.source, target=write.target, properties=properties
        )
        try:
            self._db.temporal.put_edge_version(
                edge,
                valid=_valid_interval(write.valid_from),
                version_id=version_id,
                metadata={"run_id": self._run_id, "event_id": write.event_id},
                index_mode=mode,
            )
        except TemporalVersionError as exc:
            if "already exists" not in str(exc):
                raise
            existing = self._db.temporal.get_edge_version(version_id)
            if existing is None or dict(existing.edge.properties) != properties:
                raise GraphError(
                    f"Conflicting write for version {version_id} "
                    f"({write.edge_id}); stored payload differs"
                ) from exc
            self._db.put_edge(edge)
            return False
        self._db.put_edge(edge)
        return True

    def correct_entity(
        self,
        write: EntityWrite,
        *,
        supersedes_version_id: str,
        valid_from: datetime | None = None,
        defer_indexes: bool = False,
    ) -> str:
        self._ensure_open("correct an entity")
        self._check_run(write.run_id)
        properties = {**write.properties, **_provenance(write)}
        version_id = _version_id(
            write.logical_id,
            valid_from or write.valid_from,
            write.event_id,
            _fingerprint(properties),
        )
        node = Node(node_id=write.logical_id, labels=list(write.labels), properties=properties)
        mode = IndexMaintenanceMode.DEFER if defer_indexes else IndexMaintenanceMode.MAINTAIN
        self._db.temporal.correct_node_version(
            node,
            supersedes_version_id=supersedes_version_id,
            valid=_valid_interval(valid_from or write.valid_from),
            version_id=version_id,
            metadata={"run_id": self._run_id, "event_id": write.event_id},
            index_mode=mode,
        )
        self._db.put_node(node)
        return version_id

    def correct_relationship(
        self,
        write: RelationshipWrite,
        *,
        supersedes_version_id: str,
        valid_from: datetime | None = None,
        defer_indexes: bool = False,
    ) -> str:
        self._ensure_open("correct a relationship")
        self._check_run(write.run_id)
        properties = {"type": write.edge_type, **write.properties, **_provenance(write)}
        version_id = _version_id(
            write.edge_id, valid_from or write.valid_from, write.event_id, _fingerprint(properties)
        )
        edge = Edge(
            edge_id=write.edge_id, source=write.source, target=write.target, properties=properties
        )
        mode = IndexMaintenanceMode.DEFER if defer_indexes else IndexMaintenanceMode.MAINTAIN
        self._db.temporal.correct_edge_version(
            edge,
            supersedes_version_id=supersedes_version_id,
            valid=_valid_interval(valid_from or write.valid_from),
            version_id=version_id,
            metadata={"run_id": self._run_id, "event_id": write.event_id},
            index_mode=mode,
        )
        self._db.put_edge(edge)
        return version_id

    def node_as_of(self, logical_id: str, valid_time: datetime) -> dict[str, Any] | None:
        self.check_ready()
        found = self._db.temporal.get_node_as_of(logical_id, valid_time=ensure_utc(valid_time))
        return dict(found.node.properties) if found is not None else None

    def edge_as_of(self, edge_id: str, valid_time: datetime) -> dict[str, Any] | None:
        self.check_ready()
        found = self._db.temporal.get_edge_as_of(edge_id, valid_time=ensure_utc(valid_time))
        return dict(found.edge.properties) if found is not None else None

    def node_history(self, logical_id: str) -> tuple[VersionRecord, ...]:
        self.check_ready()
        return tuple(
            self._version_record(version, {} if version.node is None else version.node.properties)
            for version in self._db.temporal.iter_node_versions(logical_id)
        )

    def edge_history(self, edge_id: str) -> tuple[VersionRecord, ...]:
        self.check_ready()
        return tuple(
            self._version_record(version, {} if version.edge is None else version.edge.properties)
            for version in self._db.temporal.iter_edge_versions(edge_id)
        )

    @staticmethod
    def _version_record(version: Any, properties: Any) -> VersionRecord:
        valid = getattr(version, "valid", None)
        return VersionRecord(
            version_id=version.version_id,
            logical_id=version.logical_id,
            valid_from=_instant_to_datetime(getattr(valid, "start", None)),
            valid_to=_instant_to_datetime(getattr(valid, "end", None)),
            operation=str(getattr(version, "operation", "")),
            supersedes_version_id=getattr(version, "supersedes_version_id", None),
            properties=dict(properties),
        )

    def current_node(self, logical_id: str) -> dict[str, Any] | None:
        """Legacy mutable projection, not a scope-enforcing knowledge read."""
        self._ensure_open("read the current projection")
        found = self._db.get_node(self._db.node_key_to_bytes(logical_id))
        return dict(found.properties) if found is not None else None

    def find_nodes(
        self, label: str, property_name: str, value: Any, *, require_index: bool = True
    ) -> list[dict[str, Any]]:
        self.check_ready()
        statistics = self._db.index_statistics()
        if require_index and property_name not in statistics.get("indexed_node_properties", ()):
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

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._db.close()
