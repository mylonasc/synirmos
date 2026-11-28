"""Repository compatibility facade over the source-neutral GestaltDB backend.

Legacy imports, graph-v1 values/IDs, repository indexes/counts and automatic
deferred-index repair remain supported here. New integrations use the backend
directly and establish index readiness explicitly; this is not a scoped reader.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any

from gestaltdb.graphdb import GraphDB

from ..core.models import GraphSettings
from ..core.protocols import GraphSink as GraphSinkProtocol
from .backends.gestaltdb import GestaltGraphStore
from .errors import GraphClosedError, GraphError
from .mappings.repository import map_discovery, map_git_index
from .records import EntityWrite, MappedGraph, RelationshipWrite, VersionRecord, WriteReport
from .repository import (
    CHILD_OF,
    EDGE_INDEXES,
    EDGE_TYPES,
    HAS_LABEL,
    MEMBER_OF,
    MERGED_AS,
    NODE_INDEXES,
    NODE_LABELS,
    OF_FILE,
    PARENT_COMMIT,
    TIP_OF,
)

__all__ = [
    "CHILD_OF",
    "HAS_LABEL",
    "MEMBER_OF",
    "MERGED_AS",
    "OF_FILE",
    "PARENT_COMMIT",
    "TIP_OF",
    "EntityWrite",
    "GraphClosedError",
    "GraphError",
    "GraphSink",
    "MappedGraph",
    "NODE_INDEXES",
    "EDGE_INDEXES",
    "RelationshipWrite",
    "VersionRecord",
    "WriteReport",
    "map_discovery",
    "map_git_index",
]


class GraphSink(GraphSinkProtocol):
    """Compose repository defaults and one owned store; persistence is not copied."""

    def __init__(self, db: GraphDB, *, run_id: str) -> None:
        self._store = GestaltGraphStore(
            db, run_id=run_id, node_indexes=NODE_INDEXES, edge_indexes=EDGE_INDEXES
        )

    @classmethod
    def create(
        cls, settings: GraphSettings | None, *, run_id: str, overwrite: bool | None = None
    ) -> GraphSink:
        resolved = settings or GraphSettings()
        db = GraphDB.create(
            resolved.path,
            backend=resolved.backend,
            overwrite=resolved.overwrite if overwrite is None else overwrite,
            backend_options=resolved.backend_options(),
        )
        return cls._initialized(db, run_id)

    @classmethod
    def open(cls, settings: GraphSettings | None, *, run_id: str) -> GraphSink:
        resolved = settings or GraphSettings()
        db = GraphDB.open(resolved.path, backend_options=resolved.backend_options())
        return cls._initialized(db, run_id)

    @classmethod
    def _initialized(cls, db: GraphDB, run_id: str) -> GraphSink:
        sink = cls(db, run_id=run_id)
        try:
            sink.ensure_indexes()
        except BaseException:
            sink.close()
            raise
        return sink

    def __enter__(self) -> GraphSink:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @property
    def run_id(self) -> str:
        return self._store.run_id

    @property
    def is_closed(self) -> bool:
        return self._store.is_closed

    def ensure_indexes(self) -> None:
        self._store.ensure_indexes()

    def stale_indexes(self) -> tuple[str, ...]:
        return self._store.stale_indexes()

    def rebuild_deferred(self) -> dict[str, int]:
        return self._store.rebuild_deferred()

    def _ensure_ready(self) -> None:
        # Only the compatibility facade retains hidden rebuild-on-read behavior.
        if self.stale_indexes():
            self.rebuild_deferred()

    def write_entities(
        self,
        entities: Iterable[EntityWrite],
        *,
        analysis_run_id: str,
        defer_indexes: bool = False,
    ) -> WriteReport:
        return self._store.write_entities(
            entities, analysis_run_id=analysis_run_id, defer_indexes=defer_indexes
        )

    def write_relationships(
        self,
        relationships: Iterable[RelationshipWrite],
        *,
        analysis_run_id: str,
        defer_indexes: bool = False,
    ) -> WriteReport:
        return self._store.write_relationships(
            relationships, analysis_run_id=analysis_run_id, defer_indexes=defer_indexes
        )

    def correct_entity(
        self,
        write: EntityWrite,
        *,
        supersedes_version_id: str,
        valid_from: datetime | None = None,
        defer_indexes: bool = False,
    ) -> str:
        return self._store.correct_entity(
            write,
            supersedes_version_id=supersedes_version_id,
            valid_from=valid_from,
            defer_indexes=defer_indexes,
        )

    def correct_relationship(
        self,
        write: RelationshipWrite,
        *,
        supersedes_version_id: str,
        valid_from: datetime | None = None,
        defer_indexes: bool = False,
    ) -> str:
        return self._store.correct_relationship(
            write,
            supersedes_version_id=supersedes_version_id,
            valid_from=valid_from,
            defer_indexes=defer_indexes,
        )

    def node_as_of(self, logical_id: str, valid_time: datetime) -> dict[str, Any] | None:
        self._ensure_ready()
        return self._store.node_as_of(logical_id, valid_time)

    def edge_as_of(self, edge_id: str, valid_time: datetime) -> dict[str, Any] | None:
        self._ensure_ready()
        return self._store.edge_as_of(edge_id, valid_time)

    def node_history(self, logical_id: str) -> tuple[VersionRecord, ...]:
        self._ensure_ready()
        return self._store.node_history(logical_id)

    def edge_history(self, edge_id: str) -> tuple[VersionRecord, ...]:
        self._ensure_ready()
        return self._store.edge_history(edge_id)

    def current_node(self, logical_id: str) -> dict[str, Any] | None:
        return self._store.current_node(logical_id)

    def find_nodes(self, label: str, property_name: str, value: Any) -> list[dict[str, Any]]:
        self._ensure_ready()
        return self._store.find_nodes(label, property_name, value, require_index=False)

    def neighbors(self, logical_id: str, edge_type: str, direction: str = "out") -> list[str]:
        self._ensure_ready()
        return self._store.neighbors(logical_id, edge_type, direction)

    def label_counts(self) -> dict[str, int]:
        self._ensure_ready()
        return self._store.label_counts(NODE_LABELS)

    def edge_counts(self, edge_types: Sequence[str] | None = None) -> dict[str, int]:
        self._ensure_ready()
        return self._store.edge_counts(EDGE_TYPES if edge_types is None else edge_types)

    def close(self) -> None:
        self._store.close()
