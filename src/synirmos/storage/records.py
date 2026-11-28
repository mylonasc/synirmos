"""Legacy graph-v1 write/report values, retained without JSON-only coercion.

New integrations use ``core.graph`` values. These compatibility values keep
native/legacy property types and persisted identity behavior unchanged.
"""

from datetime import datetime
from typing import Any

from ..core.models import FrozenModel


class EntityWrite(FrozenModel):
    logical_id: str
    labels: tuple[str, ...]
    properties: dict[str, Any]
    valid_from: datetime
    origin: str
    origin_id: str
    event_id: str
    run_id: str
    info_horizon: datetime
    evidence_ids: tuple[str, ...] = ()


class RelationshipWrite(FrozenModel):
    edge_id: str
    edge_type: str
    source: str
    target: str
    properties: dict[str, Any]
    valid_from: datetime
    origin: str
    origin_id: str
    event_id: str
    run_id: str
    info_horizon: datetime
    evidence_ids: tuple[str, ...] = ()


class MappedGraph(FrozenModel):
    entities: tuple[EntityWrite, ...] = ()
    relationships: tuple[RelationshipWrite, ...] = ()
    skipped: tuple[str, ...] = ()


class WriteReport(FrozenModel):
    run_id: str
    entities_written: int = 0
    entities_duplicate: int = 0
    relationships_written: int = 0
    relationships_duplicate: int = 0


class VersionRecord(FrozenModel):
    version_id: str
    logical_id: str
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    operation: str = ""
    supersedes_version_id: str | None = None
    properties: dict[str, Any] = {}
