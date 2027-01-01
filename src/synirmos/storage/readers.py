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
    ReadView,
    RelationshipRecord,
    SnapshotPin,
    WriteOperation,
)
from ..core.limits import ReadCapabilities, UnsupportedReadError
from ..core.models import ensure_utc
from ..core.paging import PreparedPages, prepare_pages, with_visible_evidence
from ..core.ports.knowledge import ReadSessionClosedError
from ..core.temporal import ReadPoint
from .backends.gestaltdb_writes import FORMAT, StoredWrite, _verify_version
from .errors import ReadIntegrityError
from .mappings.evidence import evidence_from_entity

READER_ARTIFACT = ArtifactSpec(
    implementation="synirmos.storage.readers:GestaltScopedReader",
    # v5: full-scope reads select winners in the single discovery pass and the
    # continuation selection digest binds length-prefixed canonical record bytes;
    # delivered records are unchanged, but continuation tokens from v4 do not carry over.
    implementation_version="5",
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
    del point, graph_profile_fingerprint
    store.check_ready()
    db = store._db
    try:
        ctx = db.current_read_view(capture_provenance=False)
    except NotImplementedError as exc:
        raise UnsupportedReadError("backend cannot pin native reads") from exc
    with ctx as snapshot:
        if not snapshot.store.snapshot_identity.verifiable:
            raise UnsupportedReadError("backend cannot verify its native snapshot")
        temporal = snapshot.temporal
        allocated, _ = temporal.sequence()
        if allocated <= 0:
            return 0
        # Walk metadata markers without deep-copying commit payloads (exact parity with
        # open_temporal_view: stops before any commit_key missing its visible marker).
        latest = 0
        get_meta = snapshot.store.get_metadata
        for commit_id in range(1, allocated + 1):
            if get_meta(temporal.visible_key(commit_id)) is not None:
                latest = commit_id
            elif get_meta(temporal.commit_key(commit_id)) is not None:
                break
        # Verify the commit without detaching versions: status only needs
        # visibility, not any node or edge payload.
        if latest and temporal.get_temporal_commit_metadata(latest) is None:
            with _native_view(
                store, ReadPoint(valid_time=datetime.now(), info_horizon=datetime.now()), None
            ) as (_, view):
                return view.provenance.commit_horizon
        return latest


class GestaltScopedReader:
    """Borrow authenticated history/audit reads from an owned native snapshot."""

    def __init__(self, store, scope: ReadView, snapshot, view) -> None:
        self._store, self._scope = store, scope
        self._snapshot, self._view = snapshot, view
        self._closed = False
        self._horizon_filter = False
        self._audit_cache: OrderedDict[int, tuple[Mapping, int]] = OrderedDict()
        self._audit_cache_bytes = 0
        self._audit_hits = 0
        self._audit_misses = 0
        self._targeted_evidence: dict[str, object] | None = None
        # Exact pinned-ontology policies verified against this session's fixed
        # pin. The reader owns the MVCC snapshot, so this memo cannot cross a
        # scope, pin or session; it dies (or is cleared) when the session ends.
        self.ontology_policy_memo: dict[str, object] = {}
        # Single in-flight paginated selection on this immutable MVCC snapshot,
        # cleared on the final page, on a new non-continuation read, or on close.
        self._active_pages: PreparedPages | None = None

    @property
    def scope(self) -> ReadView:
        return self._scope

    @property
    def capabilities(self) -> ReadCapabilities:
        return READ_CAPABILITIES

    def close(self) -> None:
        self._closed = True
        self._audit_cache.clear()
        self._audit_cache_bytes = 0
        self.ontology_policy_memo.clear()
        self._active_pages = None

    def belongs_to(self, store) -> bool:
        """Whether this borrowed reader is bound to the given graph store."""
        return self._store is store

    def is_at_head(self) -> bool:
        """Whether this pinned reader observes the store's newest commit horizon."""
        if self._closed:
            raise ReadSessionClosedError("borrowed reader is closed")
        self._store._ensure_open("inspect commit horizon")
        snapshot = self._scope.snapshot
        head = current_commit(self._store, snapshot.point, snapshot.graph_profile_fingerprint)
        return snapshot.commit_horizon == head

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

    def _collect_targeted_with_locality(
        self, edge_ids: list[str], request: ContextRequest, loaded_evidence: dict[str, object]
    ) -> tuple[list[EntityRecord], list[RelationshipRecord]]:
        """Resolve targeted records in commit-local groups to avoid cache thrashing.

        Loading a relationship together with its evidence and endpoints (and each
        entity together with its evidence) keeps records written in the same commit
        hot in GestaltDB's bounded commit cache without cross-call memoization.
        """
        query = request.query
        assert query.entity_ids is not None
        requested_eids = set(query.entity_ids)
        loaded_entities: dict[str, EntityRecord | None] = {}

        def load_evidence(ev_ids: tuple[str, ...]) -> None:
            for ev_id in ev_ids:
                if ev_id not in loaded_evidence:
                    loaded_evidence[ev_id] = self._evidence_at_cutoff(ev_id)

        def load_entity(eid: str) -> EntityRecord | None:
            if eid not in loaded_entities:
                rec, _ = self._node_winner(eid, includes=request.includes)
                if rec is not None and self._keep_entity(rec, request):
                    loaded_entities[eid] = rec
                    load_evidence(rec.evidence_ids)
                else:
                    loaded_entities[eid] = None
            return loaded_entities[eid]

        relationships: list[RelationshipRecord] = []
        for edge_id in edge_ids:
            rel, _ = self._edge_winner(edge_id, includes=request.includes)
            if rel is None or not request.admits_relationship(rel):
                continue
            if query.predicate_ids is not None and rel.predicate_id not in query.predicate_ids:
                continue
            if rel.source_id not in requested_eids or rel.target_id not in requested_eids:
                continue
            load_evidence(rel.evidence_ids)
            src = load_entity(rel.source_id)
            dst = load_entity(rel.target_id)
            if src is not None and dst is not None:
                relationships.append(rel)

        for eid in sorted(requested_eids):
            load_entity(eid)

        entities = [
            loaded_entities[eid]
            for eid in sorted(loaded_entities)
            if loaded_entities[eid] is not None
        ]
        return entities, relationships

    def _select_records(self, request: ContextRequest):
        if (
            request.query.entity_ids is not None
            and request.query.relationship_ids is not None
            and request.query.direction == "any"
        ):
            loaded_evidence: dict[str, object] = {}
            self._targeted_evidence = loaded_evidence
            try:
                entities, relationships = self._collect_relationships(
                    sorted(request.query.relationship_ids), request, []
                )
            finally:
                self._targeted_evidence = None
            needed = {i for item in (*entities, *relationships) for i in item.evidence_ids}
            evidence = [
                ev for ev_id in sorted(needed) if (ev := loaded_evidence.get(ev_id)) is not None
            ]
        else:
            evidence_winners = None
            if request.query.entity_ids is None:
                # A full-scope discovery pass selects every node winner in that same
                # pass; the per-id history lookups this replaces re-decoded the same
                # versions and re-entered the native index-freshness gate per id.
                node_winners, evidence_winners = self._node_winner_maps(request)
                entities = self._admit_entities(node_winners, request)
            else:
                entities = self._collect_entities(sorted(request.query.entity_ids), request)
            if request.query.relationship_ids is None:
                entities, relationships = self._admit_relationships(
                    self._edge_winner_map(), request, entities
                )
            else:
                entities, relationships = self._collect_relationships(
                    sorted(request.query.relationship_ids), request, entities
                )
            needed = {i for item in (*entities, *relationships) for i in item.evidence_ids}
            evidence = []
            for evidence_id in sorted(needed):
                if evidence_winners is None:
                    item = self._evidence_at_cutoff(evidence_id)
                else:
                    winner = evidence_winners.get(evidence_id)
                    record = None if winner is None else _materialize(*winner)
                    item = None if record is None else evidence_from_entity(record)
                if item is not None:
                    evidence.append(item)
        return with_visible_evidence(entities, relationships, evidence, self._scope)

    def read(self, request: ContextRequest) -> ContextResult:
        self._ensure(request)
        if self._scope.is_empty:
            if request.continuation is not None:
                raise ValueError("Continuation offset outside empty selection")
            return ContextResult.from_records(request=request, provider=READER_ARTIFACT)
        if (
            request.continuation is not None
            and self._active_pages is not None
            and request.model_copy(update={"continuation": None}) == self._active_pages.base_request
        ):
            page = self._active_pages.page(request)
            if page.continuation is None:
                self._active_pages = None
            return page
        self._active_pages = None
        entities, relationships, evidence, gaps = self._select_records(request)
        prepared = prepare_pages(
            request,
            READER_ARTIFACT,
            tuple(entities),
            tuple(relationships),
            tuple(evidence),
            None,
            read_bytes=None,
            gaps=gaps,
        )
        page = prepared.page(request)
        if page.continuation is not None:
            self._active_pages = prepared
        return page

    def _winner_maps(self, versions, *inclusions) -> tuple[dict, ...]:
        """One native pass selecting the winner per logical id under each policy.

        Winner state holds only the validated audit envelope and version id — the
        neutral record materializes from the envelope alone — so native payload
        objects are never retained, state stays linear in logical ids and dies
        with the call. Every iterated version still pays the full audit decode
        and cross-check; nothing about authentication is skipped or memoized.
        """

        best: list[dict] = [{} for _ in inclusions]
        for version in versions:
            audit = self._audit(version)
            visibility = audit.write.visibility
            key = _winner_key(visibility.timing, version)
            for admits, slot in zip(inclusions, best, strict=True):
                current = slot.get(version.logical_id)
                if admits(visibility) and (current is None or key > current[0]):
                    slot[version.logical_id] = (key, audit, version.version_id)
        return tuple(
            {logical_id: (audit, version_id) for logical_id, (_, audit, version_id) in slot.items()}
            for slot in best
        )

    def prepare_horizon_filter(self) -> bool:
        """Verify the native filter once for repeated scans of this exact snapshot.

        A missing legacy stamp leaves discovery unfiltered. No index is built
        here. Native result order never determines a logical record winner.
        """
        if self._closed:
            raise ReadSessionClosedError("borrowed reader is closed")
        self._store._ensure_open("prepare pinned horizon filter")
        if not self._horizon_filter:
            self._horizon_filter = self._verify_filter(
                self._view.iter_node_versions
            ) and self._verify_filter(self._view.iter_edge_versions)
        return self._horizon_filter

    def _verify_filter(self, versions) -> bool:
        cutoff = self._scope.snapshot.point.info_horizon
        selected = iter(versions(knowledge_horizon=cutoff))
        # Both iterators enumerate commit/ordinal order. Compare incrementally,
        # including backfills and tombstones; keep no per-version allow-list.
        for version in versions():
            audit = self._audit(version)
            if not audit.knowledge_stamped:
                return False
            if audit.write.visibility.available_at <= cutoff:
                hit = next(selected, None)
                if hit is None or (hit.commit_id, hit.version_id) != (
                    version.commit_id,
                    version.version_id,
                ):
                    raise ReadIntegrityError("native horizon index differs from audited history")
        if next(selected, None) is not None:
            raise ReadIntegrityError("native horizon index includes unexpected versions")
        return True

    def _discovery(self, versions):
        if self._horizon_filter:
            return versions(knowledge_horizon=self._scope.snapshot.point.info_horizon)
        return versions()

    def _node_winner_maps(self, request: ContextRequest) -> tuple[dict, dict]:
        """Node winners for the request policy and for evidence-cutoff reads."""

        return self._winner_maps(
            self._discovery(self._view.iter_node_versions),
            request.includes,
            self._scope.includes_evidence,
        )

    def _edge_winner_map(self) -> dict:
        (winners,) = self._winner_maps(
            self._discovery(self._view.iter_edge_versions), self._scope.includes
        )
        return winners

    def _keep_entity(self, record: EntityRecord, request: ContextRequest) -> bool:
        return (
            "Evidence" not in record.labels
            and request.admits_entity(record)
            and (
                not request.query.text
                or request.query.text.lower() in record.model_dump_json().lower()
            )
        )

    def _admit_entities(self, winners: dict, request: ContextRequest) -> list:
        kept = []
        for logical_id in sorted(winners):
            record = _materialize(*winners[logical_id])
            if record is not None and self._keep_entity(record, request):
                kept.append(record)
        return kept

    def _admit_relationships(
        self, winners: dict, request: ContextRequest, entities
    ) -> tuple[list, list]:
        raw_relationships = [_materialize(*winners[lid]) for lid in sorted(winners)]
        return self._select_relationships(raw_relationships, request, entities)

    def _collect_relationships(
        self, edge_ids, request: ContextRequest, entities
    ) -> tuple[list, list]:
        if self._targeted_evidence is not None:
            return self._collect_targeted_with_locality(edge_ids, request, self._targeted_evidence)
        raw_relationships = [
            self._edge_winner(edge_id, includes=request.includes)[0] for edge_id in edge_ids
        ]
        return self._select_relationships(raw_relationships, request, entities)

    def _select_relationships(
        self, raw_relationships, request: ContextRequest, entities
    ) -> tuple[list, list]:
        query = request.query
        entity_map = {e.entity_id: e for e in entities}
        kept = []
        if query.direction == "any":
            for record in raw_relationships:
                if record is None or not request.admits_relationship(record):
                    continue
                if (
                    query.predicate_ids is not None
                    and record.predicate_id not in query.predicate_ids
                ):
                    continue
                if record.source_id in entity_map and record.target_id in entity_map:
                    kept.append(record)
            return entities, kept
        anchors = (
            set(entity_map)
            if query.entity_ids is not None
            else ({request.subject_id} if request.subject_id in entity_map else set())
        )
        for record in raw_relationships:
            if record is None or not request.admits_relationship(record):
                continue
            if query.predicate_ids is not None and record.predicate_id not in query.predicate_ids:
                continue
            if query.direction == "out":
                if record.source_id not in anchors:
                    continue
                peer_id = record.target_id
            else:
                if record.target_id not in anchors:
                    continue
                peer_id = record.source_id
            if peer_id in entity_map:
                kept.append(record)
            elif query.entity_ids is not None:
                peer, _ = self._node_winner(peer_id, includes=request.includes)
                if (
                    peer is not None
                    and "Evidence" not in peer.labels
                    and request.admits_entity(peer)
                ):
                    entity_map[peer_id] = peer
                    kept.append(record)
        return sorted(entity_map.values(), key=lambda e: e.entity_id), kept

    def _collect_entities(self, node_ids, request) -> list:
        kept = []
        for logical_id in node_ids:
            record, _ = self._node_winner(logical_id, includes=request.includes)
            if record is not None and self._keep_entity(record, request):
                kept.append(record)
        return kept

    def _audit_intents(self, commit_id: int) -> Mapping:
        if cached := self._audit_cache.get(commit_id):
            self._audit_hits += 1
            self._audit_cache.move_to_end(commit_id)
            return cached[0]
        self._audit_misses += 1
        # Borrow immutable metadata from the validated commit without detaching
        # or copying version payloads.
        metadata = self._snapshot.temporal.get_temporal_commit_metadata(commit_id)
        section = None if metadata is None else metadata.get("synirmos_graph")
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

    def changed_ids_since(
        self, prev_commit: int
    ) -> tuple[frozenset[str], frozenset[str], frozenset[str], bool]:
        """Inspect commit audit payloads in ``(prev_commit, commit_horizon]`` in O(changed).

        Returns ``(entity_ids, relationship_ids, evidence_ids, requires_full_rebuild)``.
        Falls back cleanly (``requires_full_rebuild=True``) when ReviewedSameAs or
        document/section owner metadata changes could affect unchanged records.
        """
        if self._closed:
            raise ReadSessionClosedError("borrowed reader is closed")
        self._store._ensure_open("inspect changed commit IDs")
        horizon = self._scope.snapshot.commit_horizon
        if horizon is None or prev_commit < 0 or prev_commit > horizon:
            return frozenset(), frozenset(), frozenset(), True
        if prev_commit == horizon:
            return frozenset(), frozenset(), frozenset(), False

        entity_ids: set[str] = set()
        rel_ids: set[str] = set()
        evidence_ids: set[str] = set()
        requires_full = False

        for commit_id in range(prev_commit + 1, horizon + 1):
            intents = self._audit_intents(commit_id)
            for raw in intents.values():
                if not isinstance(raw, str):
                    return frozenset(), frozenset(), frozenset(), True
                audit = StoredWrite.model_validate_json(raw)
                write = audit.write
                if audit.kind == "node":
                    labels = getattr(write, "labels", ())
                    eid = write.entity_id
                    if "ReviewedSameAs" in labels:
                        requires_full = True
                        break
                    if "Evidence" in labels:
                        evidence_ids.add(eid)
                        if write.intent.operation == WriteOperation.RETRACT:
                            requires_full = True
                            break
                    else:
                        entity_ids.add(eid)
                else:
                    rid = write.relationship_id
                    rel_ids.add(rid)
                    if write.predicate_id == "PART_OF":
                        # Child/parent owner propagation can affect children when an owner changes
                        entity_ids.add(write.source_id)
                        entity_ids.add(write.target_id)
                    else:
                        entity_ids.add(write.source_id)
                        entity_ids.add(write.target_id)
            if requires_full:
                break

        return (
            frozenset(entity_ids),
            frozenset(rel_ids),
            frozenset(evidence_ids),
            requires_full,
        )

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

    def __init__(
        self,
        store,
        scope: ReadView,
        *,
        _stack: ExitStack | None = None,
        _snapshot: object | None = None,
        _view: object | None = None,
    ) -> None:
        # Negotiate before index checks, snapshot opening or native verification.
        READ_CAPABILITIES.require(scope.limits)
        if scope.snapshot.commit_horizon is None:
            raise ValueError(
                "an adapter-issued snapshot pin with explicit commit horizon is required"
            )
        if _stack is not None and _snapshot is not None and _view is not None:
            self._stack = _stack
            self._reader = GestaltScopedReader(store, scope, _snapshot, _view)
            self._scope, self._closed = scope, False
            return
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
    def scope(self) -> ReadView:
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

    def open(self, scope: ReadView) -> PinnedReadSession:
        return PinnedReadSession(self._store, scope)

    def open_pinned(
        self,
        *,
        point: ReadPoint,
        graph_profile_fingerprint: str,
        scope_builder,
        through_commit: int | None = None,
        ontology_release: str | None = None,
        rule_pack_id: str | None = None,
        event_end: datetime | None = None,
    ) -> PinnedReadSession:
        """Pin and open a read session in one native temporal view open (no duplicate scan)."""
        stack = ExitStack()
        try:
            snapshot, view = stack.enter_context(_native_view(self._store, point, through_commit))
            pin = _pin(
                view, point, graph_profile_fingerprint, ontology_release, rule_pack_id, event_end
            )
            scope = scope_builder(pin)
            return PinnedReadSession(
                self._store,
                scope,
                _stack=stack,
                _snapshot=snapshot,
                _view=view,
            )
        except BaseException:
            stack.close()
            raise
