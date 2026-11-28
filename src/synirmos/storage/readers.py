"""Scoped GestaltDB reads with pinned history prefixes; no hidden repair or broadening."""

from __future__ import annotations

from ..core.context import ContextRequest, ContextResult
from ..core.contracts import ArtifactSpec, json_fingerprint
from ..core.graph import EntityRecord, GraphScope, Properties, RelationshipRecord
from ..core.limits import ReadCapabilities
from ..core.ports.knowledge import ReadSessionClosedError

READER_ARTIFACT = ArtifactSpec(
    implementation="synirmos.storage.readers:GestaltScopedReader",
    implementation_version="1",
    config_fingerprint=json_fingerprint(
        {"scope_enforced": True, "history": "pinned-through-commit-v1"}
    ),
)


def _domain_properties(properties: dict) -> dict:
    return {k: v for k, v in properties.items() if not k.startswith("prov_") and k != "type"}


def _visibility_of(props: dict):
    from ..core.graph import Visibility

    try:
        return Visibility.model_validate(props["prov_visibility"])
    except Exception:
        return None


def _entity_from_version(version, payload) -> EntityRecord | None:
    if payload is None:
        return None
    visibility = _visibility_of(dict(payload.properties))
    if visibility is None:
        return None
    props = dict(payload.properties)
    return EntityRecord(
        entity_id=version.logical_id,
        version_id=version.version_id,
        labels=tuple(payload.labels),
        properties=Properties(_domain_properties(props)),
        visibility=visibility,
        evidence_ids=tuple(props.get("prov_evidence_ids", ())),
    )


def _edge_from_version(version, payload) -> RelationshipRecord | None:
    if payload is None:
        return None
    visibility = _visibility_of(dict(payload.properties))
    if visibility is None:
        return None
    props = dict(payload.properties)
    if not props.get("type", ""):
        return None
    return RelationshipRecord(
        relationship_id=version.logical_id,
        version_id=version.version_id,
        source_id=payload.source,
        target_id=payload.target,
        predicate_id=props["type"],
        properties=Properties(_domain_properties(props)),
        visibility=visibility,
        evidence_ids=tuple(props.get("prov_evidence_ids", ())),
    )


class GestaltScopedReader:
    """Enforce one GraphScope over pinned temporal versions; never repair indexes."""

    def __init__(self, store, scope: GraphScope, *, through_commit: int | None) -> None:
        self._store = store
        self._scope = scope
        self._through = through_commit
        self._closed = False
        self._capabilities = ReadCapabilities(candidate_limit=True, read_byte_limit=True)

    @property
    def scope(self) -> GraphScope:
        return self._scope

    @property
    def capabilities(self) -> ReadCapabilities:
        return self._capabilities

    def close(self) -> None:
        self._closed = True

    def _ensure(self, request: ContextRequest) -> None:
        if self._closed:
            raise ReadSessionClosedError("borrowed reader is closed")
        if request.scope != self._scope:
            raise ValueError("request scope differs from the pinned session scope")
        self._capabilities.require(request.scope.limits)
        self._store.check_ready()

    def read(self, request: ContextRequest) -> ContextResult:
        from ..context.providers import page_records

        self._ensure(request)
        if self._scope.is_empty:
            return ContextResult.from_records(request=request, provider=READER_ARTIFACT)
        node_ids, edge_ids = self._discover_ids(request)
        entities, scanned = self._collect_entities(node_ids, request)
        relationships, more = self._collect_relationships(edge_ids, request, entities)
        candidates = len(node_ids) + len(edge_ids) + scanned + more
        entities = [e for e in entities if not e.evidence_ids]
        relationships = [r for r in relationships if not r.evidence_ids]
        return page_records(
            request, READER_ARTIFACT, tuple(entities), tuple(relationships), (), candidates
        )

    def _discover_ids(self, request: ContextRequest) -> tuple[list[str], list[str]]:
        db = self._store._db
        if request.query.entity_ids is not None:
            nodes = list(request.query.entity_ids)
            edges = _all_edge_ids(db)
        else:
            nodes = _all_node_ids(db)
            edges = _all_edge_ids(db)
        return nodes, edges

    def _collect_entities(self, node_ids, request) -> tuple[list, int]:
        kept, scanned = [], 0
        for logical_id in sorted(set(node_ids)):
            record, versions = self._node_winner(logical_id)
            scanned += versions
            if record is None or not self._scope.includes(record.visibility):
                continue
            if (
                request.query.entity_ids is not None
                and record.entity_id not in request.query.entity_ids
            ):
                continue
            if (
                request.query.text
                and request.query.text.lower() not in record.model_dump_json().lower()
            ):
                continue
            kept.append(record)
        return sorted(kept, key=lambda e: e.entity_id), scanned

    def _collect_relationships(self, edge_ids, request, entities) -> tuple[list, int]:
        kept, scanned, entity_ids = [], 0, {e.entity_id for e in entities}
        for edge_id in sorted(set(edge_ids)):
            record, versions = self._edge_winner(edge_id)
            scanned += versions
            if record is None or not self._scope.includes(record.visibility):
                continue
            if (
                request.query.predicate_ids is not None
                and record.predicate_id not in request.query.predicate_ids
            ):
                continue
            if (
                request.query.entity_ids is not None
                and record.source_id not in request.query.entity_ids
                and record.target_id not in request.query.entity_ids
            ):
                continue
            if record.source_id not in entity_ids or record.target_id not in entity_ids:
                continue
            kept.append(record)
        return sorted(kept, key=lambda r: r.relationship_id), scanned

    def _node_winner(self, logical_id: str) -> tuple[EntityRecord | None, int]:
        versions = list(
            self._store._db.temporal.iter_node_versions(logical_id, through_commit=self._through)
        )
        winner, key, retracted = None, None, False
        for version in sorted(versions, key=lambda v: (v.commit_id, v.commit_ordinal)):
            record = _entity_from_version(version, version.node)
            if record is None:
                if winner is not None:
                    retracted = True
                continue
            candidate = (
                record.visibility.timing.valid.start,
                record.visibility.timing.info_horizon,
                version.commit_id,
                version.commit_ordinal,
            )
            if self._scope.includes(record.visibility) and (key is None or candidate > key):
                winner, key, retracted = record, candidate, False
        if retracted and winner is not None and _retracted_after(versions, key):
            return None, len(versions)
        return winner, len(versions)

    def _edge_winner(self, edge_id: str) -> tuple[RelationshipRecord | None, int]:
        versions = list(
            self._store._db.temporal.iter_edge_versions(edge_id, through_commit=self._through)
        )
        winner, key = None, None
        for version in sorted(versions, key=lambda v: (v.commit_id, v.commit_ordinal)):
            record = _edge_from_version(version, version.edge)
            if record is None:
                winner, key = None, None
                continue
            candidate = (
                record.visibility.timing.valid.start,
                record.visibility.timing.info_horizon,
                version.commit_id,
                version.commit_ordinal,
            )
            if self._scope.includes(record.visibility) and (key is None or candidate > key):
                winner, key = record, candidate
        return winner, len(versions)


def _all_node_ids(db) -> list[str]:
    return [k.decode() if isinstance(k, bytes) else str(k) for k in db.get_node_keys_generator()]


def _all_edge_ids(db) -> list[str]:
    return [r.decode() if isinstance(r, bytes) else str(r) for r in db.iter_edge_ids()]


def _retracted_after(versions, key) -> bool:
    if key is None:
        return False
    return any(
        v.node is None and (v.commit_id, v.commit_ordinal) > (key[2], key[3]) for v in versions
    )


class PinnedReadSession:
    """Own the pinned through-commit; borrowed readers die on close."""

    def __init__(self, store, scope: GraphScope) -> None:
        store.check_ready()
        commits = list(store._db.temporal.iter_temporal_commits())
        self._store, self._scope = store, scope
        self._through = max((c.commit_id for c in commits), default=None)
        self._closed = False
        self._reader = GestaltScopedReader(store, scope, through_commit=self._through)

    @property
    def scope(self) -> GraphScope:
        return self._scope

    @property
    def reader(self) -> GestaltScopedReader:
        if self._closed:
            raise ReadSessionClosedError("session is closed")
        return self._reader

    def __enter__(self) -> PinnedReadSession:
        if self._closed:
            raise ReadSessionClosedError("session is closed")
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._reader.close()


class GestaltReadSessionFactory:
    def __init__(self, store) -> None:
        self._store = store

    def open(self, scope: GraphScope) -> PinnedReadSession:
        return PinnedReadSession(self._store, scope)
