"""Authenticated neutral history reads owned by one native MVCC session."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
from datetime import datetime
from sys import getsizeof

from ..core.context import ContextRequest, ContextResult
from ..core.contracts import ArtifactSpec, json_fingerprint
from ..core.graph import (
    EntityRecord,
    GraphScope,
    RelationshipRecord,
    SnapshotPin,
    WriteOperation,
)
from ..core.limits import ReadCapabilities, UnsupportedReadError
from ..core.models import ensure_utc
from ..core.ports.knowledge import ReadSessionClosedError
from ..core.temporal import ReadPoint
from .backends.gestaltdb_writes import FORMAT, StoredWrite, _verify_version
from .errors import ReadIntegrityError
from .mappings.evidence import evidence_from_entity

READER_ARTIFACT = ArtifactSpec(
    implementation="synirmos.storage.readers:GestaltScopedReader",
    implementation_version="4",
    config_fingerprint=json_fingerprint(
        {
            "history": "native-mvcc-authenticated-audit-v2",
            "evidence": "evidence-at-information-cutoff",
        }
    ),
)
# Native snapshot opening authenticates history; native iteration materializes
# commits/candidates. Do not claim physical work/byte/RSS/deadline guarantees.
READ_CAPABILITIES = ReadCapabilities()
_AUDIT_CACHE_MAX_COMMITS = 256
_AUDIT_CACHE_MAX_BYTES = 32 * 1024 * 1024


def _winner_key(timing, version) -> tuple:
    return (
        timing.valid.start,
        timing.info_horizon,
        timing.observed_at,
        version.commit_id,
        version.commit_ordinal,
    )


def _materialize(audit: StoredWrite, version_id: str):
    if audit.write.intent.operation == WriteOperation.RETRACT:
        return None
    model = EntityRecord if audit.kind == "node" else RelationshipRecord
    return model(**audit.write.model_dump(exclude={"intent"}), version_id=version_id)


@contextmanager
def _native_view(store, point: ReadPoint, through_commit: int | None):
    store.check_ready()
    db = store._db
    with ExitStack() as stack:
        try:
            snapshot = stack.enter_context(db.current_read_view(capture_provenance=False))
        except NotImplementedError as exc:
            raise UnsupportedReadError("backend cannot pin native reads") from exc
        if not snapshot.store.snapshot_identity.verifiable:
            raise UnsupportedReadError("backend cannot verify its native snapshot")
        # No mutable payloads participate in knowledge selection. Temporal
        # provenance authenticates the prefix; do not hash unrelated current data.
        view = stack.enter_context(
            snapshot.temporal.open_read_view(
                snapshot,
                manifest=db.manifest,
                database_id=db.database_id,
                valid_time=point.valid_time,
                through_commit=through_commit,
            )
        )
        yield snapshot, view


def _pin(
    view, point, profile_fingerprint, ontology_release, rule_pack_id=None, event_end=None
) -> SnapshotPin:
    provenance = view.provenance
    fields = {
        "database_id": provenance.database_id,
        "provenance_fingerprint": "sha256:" + provenance.token,
        "point": point.model_dump(mode="json"),
        "commit_horizon": provenance.commit_horizon,
        "ontology_release": ontology_release,
        "graph_profile_fingerprint": profile_fingerprint,
    }
    if rule_pack_id is not None:
        fields["rule_pack_id"] = rule_pack_id
    if event_end is not None:
        fields["event_end"] = ensure_utc(event_end).isoformat()
    return SnapshotPin(
        snapshot_id="synirmos:temporal-v2:" + json_fingerprint(fields).removeprefix("sha256:"),
        **fields,
    )


def current_commit(store, point: ReadPoint, graph_profile_fingerprint: str) -> int:
    """Newest commit prefix a fresh view sees; lets review detect a stale pin."""
    with _native_view(store, point, None) as (_, view):
        return view.provenance.commit_horizon


class GestaltScopedReader:
    """Borrow authenticated history/audit reads from an owned native snapshot."""

    def __init__(self, store, scope: GraphScope, snapshot, view) -> None:
        self._store, self._scope = store, scope
        self._snapshot, self._view = snapshot, view
        self._closed = False
        self._audit_cache: OrderedDict[int, tuple[Mapping, int]] = OrderedDict()
        self._audit_cache_bytes = 0
        self._audit_hits = 0
        self._audit_misses = 0
        # Exact pinned-ontology policies verified against this session's fixed
        # pin. The reader owns the MVCC snapshot, so this memo cannot cross a
        # scope, pin or session; it dies (or is cleared) when the session ends.
        self.ontology_policy_memo: dict[str, object] = {}

    @property
    def scope(self) -> GraphScope:
        return self._scope

    @property
    def capabilities(self) -> ReadCapabilities:
        return READ_CAPABILITIES

    def close(self) -> None:
        self._closed = True
        self._audit_cache.clear()
        self._audit_cache_bytes = 0
        self.ontology_policy_memo.clear()

    @property
    def audit_cache_stats(self) -> dict:
        """Session-local audit-table cache occupancy and hit/miss counts."""

        return {
            "hits": self._audit_hits,
            "misses": self._audit_misses,
            "commits": len(self._audit_cache),
            "retained_bytes": self._audit_cache_bytes,
        }

    def _ensure(self, request: ContextRequest) -> None:
        if self._closed:
            raise ReadSessionClosedError("borrowed reader is closed")
        self._store._ensure_open("read pinned history")
        if request.scope != self._scope:
            raise ValueError("request scope differs from the pinned session scope")
        self.capabilities.require(request.scope.limits)

    def read(self, request: ContextRequest) -> ContextResult:
        from ..context.providers import page_records, with_visible_evidence

        self._ensure(request)
        if self._scope.is_empty:
            if request.continuation is not None:
                raise ValueError("Continuation offset outside empty selection")
            return ContextResult.from_records(request=request, provider=READER_ARTIFACT)
        node_ids, edge_ids = self._discover_ids(request)
        entities = self._collect_entities(node_ids, request)
        relationships = self._collect_relationships(edge_ids, request, entities)
        needed = {i for item in (*entities, *relationships) for i in item.evidence_ids}
        evidence = []
        for evidence_id in sorted(needed):
            item = self._evidence_at_cutoff(evidence_id)
            if item is not None:
                evidence.append(item)
        entities, relationships, evidence, gaps = with_visible_evidence(
            entities, relationships, evidence, self._scope
        )
        return page_records(
            request,
            READER_ARTIFACT,
            tuple(entities),
            tuple(relationships),
            tuple(evidence),
            None,
            read_bytes=None,
            gaps=gaps,
        )

    def _discover_ids(self, request: ContextRequest) -> tuple[list[str], list[str]]:
        nodes = (
            request.query.entity_ids
            if request.query.entity_ids is not None
            else {v.logical_id for v in self._view.iter_node_versions()}
        )
        edges = (
            request.query.relationship_ids
            if request.query.relationship_ids is not None
            else {v.logical_id for v in self._view.iter_edge_versions()}
        )
        return sorted(nodes), sorted(edges)

    def _collect_entities(self, node_ids, request) -> list:
        kept = []
        for logical_id in node_ids:
            record, _ = self._node_winner(logical_id, includes=request.includes)
            if (
                record is not None
                and "Evidence" not in record.labels
                and request.admits_entity(record)
                and (
                    not request.query.text
                    or request.query.text.lower() in record.model_dump_json().lower()
                )
            ):
                kept.append(record)
        return kept

    def _collect_relationships(self, edge_ids, request, entities) -> list:
        kept, entity_ids = [], {e.entity_id for e in entities}
        for edge_id in edge_ids:
            record, _ = self._edge_winner(edge_id, includes=request.includes)
            if record is None or not request.admits_relationship(record):
                continue
            if (
                request.query.predicate_ids is not None
                and record.predicate_id not in request.query.predicate_ids
            ):
                continue
            if record.source_id in entity_ids and record.target_id in entity_ids:
                kept.append(record)
        return kept

    def _audit_intents(self, commit_id: int) -> Mapping:
        if cached := self._audit_cache.get(commit_id):
            self._audit_hits += 1
            self._audit_cache.move_to_end(commit_id)
            return cached[0]
        self._audit_misses += 1
        # Keep only the neutral audit table, detached by the native accessor.
        commit = self._snapshot.temporal.get_temporal_commit(commit_id)
        section = None if commit is None else commit.metadata.get("synirmos_graph")
        if not isinstance(section, Mapping) or section.get("format") != FORMAT:
            raise ReadIntegrityError("unsupported/missing neutral graph audit format")
        intents = section.get("intents")
        if not isinstance(intents, Mapping):
            raise ReadIntegrityError("missing neutral audit payload")
        # Bound retained table/string size, not temporary native decoding or RSS.
        # Unexpected unrelated items do not prevent per-version verification,
        # but a table with such items is never retained.
        if all(type(k) is str and type(v) is str for k, v in intents.items()):
            table = dict(intents)
            size = getsizeof(table) + sum(
                getsizeof(key) + getsizeof(raw) for key, raw in table.items()
            )
            if size <= _AUDIT_CACHE_MAX_BYTES:
                while (
                    len(self._audit_cache) >= _AUDIT_CACHE_MAX_COMMITS
                    or self._audit_cache_bytes + size > _AUDIT_CACHE_MAX_BYTES
                ):
                    _, (_, dropped) = self._audit_cache.popitem(last=False)
                    self._audit_cache_bytes -= dropped
                self._audit_cache[commit_id] = (table, size)
                self._audit_cache_bytes += size
        return intents

    def _audit(self, version) -> StoredWrite:
        raw = self._audit_intents(version.commit_id).get(version.version_id)
        if not isinstance(raw, str):
            raise ReadIntegrityError("missing neutral audit payload")
        try:
            audit = StoredWrite.model_validate_json(raw)
            _verify_version(audit, version)
        except (ValueError, RuntimeError) as exc:
            raise ReadIntegrityError("native version and neutral audit disagree") from exc
        return audit

    def _winner(self, versions, *, includes=None):
        includes = self._scope.includes if includes is None else includes
        winner, key, count = None, None, 0
        for version in versions:
            count += 1
            audit = self._audit(version)
            write = audit.write
            if not includes(write.visibility):
                continue
            candidate = _winner_key(write.visibility.timing, version)
            if key is None or candidate > key:
                winner, key = (audit, version.version_id), candidate
        return (None if winner is None else _materialize(*winner)), count

    def _node_winner(self, logical_id: str, *, includes=None) -> tuple[EntityRecord | None, int]:
        return self._winner(self._view.iter_node_versions(logical_id), includes=includes)

    def _edge_winner(self, edge_id: str, *, includes=None) -> tuple[RelationshipRecord | None, int]:
        return self._winner(self._view.iter_edge_versions(edge_id), includes=includes)

    def _evidence_at_cutoff(self, evidence_id: str):
        record, _ = self._node_winner(evidence_id, includes=self._scope.includes_evidence)
        return None if record is None else evidence_from_entity(record)

    def _reasoning_version(self, record):
        """Audit native metadata only for an already admitted neutral event record."""
        self._ensure(ContextRequest(subject_id="reasoning:version", scope=self._scope))
        if not self._scope.includes(record.visibility):
            raise ReadIntegrityError("reasoning record is outside the pinned event scope")
        lookup = (
            self._view.get_edge_version
            if isinstance(record, RelationshipRecord)
            else self._view.get_node_version
        )
        version = lookup(record.version_id)
        if version is None or self._audit(version).write.model_dump(
            exclude={"intent"}
        ) != record.model_dump(exclude={"version_id"}):
            raise ReadIntegrityError("reasoning record differs from the audited pinned version")
        return version


class PinnedReadSession:
    """Own native MVCC + temporal views; borrowed readers cannot outlive them."""

    def __init__(self, store, scope: GraphScope) -> None:
        # Negotiate before index checks, snapshot opening or native authentication.
        READ_CAPABILITIES.require(scope.limits)
        if scope.snapshot.commit_horizon is None:
            raise ValueError(
                "an adapter-issued snapshot pin with explicit commit horizon is required"
            )
        self._stack = ExitStack()
        try:
            snapshot, view = self._stack.enter_context(
                _native_view(store, scope.snapshot.point, scope.snapshot.commit_horizon)
            )
            expected = _pin(
                view,
                scope.snapshot.point,
                scope.snapshot.graph_profile_fingerprint,
                scope.snapshot.ontology_release,
                scope.snapshot.rule_pack_id,
                scope.snapshot.event_end,
            )
            if expected != scope.snapshot:
                raise ValueError("snapshot pin does not match database/history/profile/point")
            self._reader = GestaltScopedReader(store, scope, snapshot, view)
        except BaseException:
            self._stack.close()
            raise
        self._scope, self._closed = scope, False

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
            self._stack.close()


class GestaltReadSessionFactory:
    def __init__(self, store) -> None:
        self._store = store

    def pin(
        self,
        *,
        point: ReadPoint,
        graph_profile_fingerprint: str,
        through_commit: int | None = None,
        ontology_release: str | None = None,
        rule_pack_id: str | None = None,
        event_end: datetime | None = None,
    ) -> SnapshotPin:
        """Capture exact native temporal provenance for the trusted grant issuer.

        None explicitly captures latest; zero means empty, never unbounded. This
        authenticates a native history prefix and has no hard physical-work cap.
        The pin is reproducible after append/reopen; it grants no authorization.
        """
        with _native_view(self._store, point, through_commit) as (_, view):
            return _pin(
                view, point, graph_profile_fingerprint, ontology_release, rule_pack_id, event_end
            )

    def open(self, scope: GraphScope) -> PinnedReadSession:
        return PinnedReadSession(self._store, scope)
