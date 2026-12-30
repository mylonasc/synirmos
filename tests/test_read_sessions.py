"""Native snapshot pins, historical discovery and neutral-audit conformance."""

from contextlib import contextmanager
from dataclasses import replace

import pytest
from gestaltdb.temporal_engine import TemporalEngine

from synirmos.core.context import ContextRequest
from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import (
    GraphWriteBatch,
    VersionIntent,
    WriteContext,
    WriteOperation,
)
from synirmos.core.limits import ReadLimits, UnsupportedReadError
from synirmos.core.models import GraphSettings
from synirmos.core.ports.knowledge import ReadSessionClosedError
from synirmos.core.temporal import ReadPoint
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.document import document_profile
from synirmos.storage.errors import ReadIntegrityError
from synirmos.storage.readers import GestaltReadSessionFactory, current_commit
from tests.test_context import (
    LATER,
    NOW,
    edge,
    edge_write_for,
    grant,
    record,
    visibility,
    write_for,
)


@pytest.fixture
def graph(tmp_path):
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="test", node_indexes=("prov_run_id",)
    ) as store:
        profile = document_profile()
        writer = store.writer(profile=profile)
        number = 0

        def publish(*values):
            nonlocal number
            number += 1
            writer.write(
                GraphWriteBatch(
                    context=WriteContext(
                        run_id="test",
                        operation_id=f"op:{number}",
                        profile_fingerprint=profile.fingerprint,
                        mapping=profile.mapping,
                    ),
                    entities=tuple(v for v in values if hasattr(v, "entity_id")),
                    relationships=tuple(v for v in values if hasattr(v, "relationship_id")),
                )
            )
            store.prepare_reads()

        yield store, publish


def read(store, scope):
    with GestaltReadSessionFactory(store).open(scope) as session:
        return session.reader.read(ContextRequest(subject_id="q", scope=scope))


def test_current_commit_validates_visibility_without_copying_payloads(graph, monkeypatch):
    store, publish = graph
    empty = grant(store=store).snapshot
    point, profile = empty.point, empty.graph_profile_fingerprint
    assert current_commit(store, point, profile) == 0

    publish(write_for(record("a", visibility())), write_for(record("b", visibility())))
    pinned = grant(store=store).snapshot
    read_metadata = TemporalEngine.get_temporal_commit_metadata
    commits = []

    def tracked(self, commit_id):
        commits.append(commit_id)
        return read_metadata(self, commit_id)

    def unexpected(*args, **kwargs):
        pytest.fail("index status must not detach commit payloads")

    monkeypatch.setattr(TemporalEngine, "get_temporal_commit_metadata", tracked)
    monkeypatch.setattr(TemporalEngine, "get_temporal_commit", unexpected)
    assert current_commit(store, point, profile) == pinned.commit_horizon
    assert commits == [pinned.commit_horizon]


def test_empty_pin_is_explicit_stable_and_replayable_after_first_write(graph):
    store, publish = graph
    scope = grant(store=store)
    assert scope.snapshot.commit_horizon == 0
    with GestaltReadSessionFactory(store).open(scope) as session:
        request = ContextRequest(subject_id="q", scope=scope)
        assert session.reader.read(request).entities == ()
        publish(write_for(record("a", visibility())))
        assert session.reader.read(request).entities == ()
    assert read(store, scope).entities == ()
    assert grant(store=store, through_commit=0).snapshot == scope.snapshot
    assert [e.entity_id for e in read(store, grant(store=store)).entities] == ["a"]


def test_explicit_historical_prefix_does_not_become_latest(graph):
    store, publish = graph
    publish(write_for(record("a", visibility())))
    old = grant(store=store)
    publish(write_for(record("b", visibility())))
    assert old.snapshot == grant(store=store, through_commit=1).snapshot
    assert [e.entity_id for e in read(store, old).entities] == ["a"]
    assert [e.entity_id for e in read(store, grant(store=store)).entities] == ["a", "b"]


def test_audit_cache_is_session_local_and_verifies_each_version(graph, monkeypatch):
    store, publish = graph
    publish(write_for(record("a", visibility())), write_for(record("b", visibility())))
    scope = grant(store=store)
    request = ContextRequest(subject_id="q", scope=scope)
    calls = []

    def instrument(reader):
        native = reader._snapshot.temporal
        original = native.get_commit_cached

        def counted(commit_id):
            calls.append(commit_id)
            return original(commit_id)

        def unexpected(*args, **kwargs):
            pytest.fail("metadata-only reads should not detach commit payloads")

        monkeypatch.setattr(native, "get_commit_cached", counted)
        monkeypatch.setattr(native, "get_temporal_commit", unexpected)

    with GestaltReadSessionFactory(store).open(scope) as session:
        reader = session.reader
        instrument(reader)
        assert [e.entity_id for e in reader.read(request).entities] == ["a", "b"]
        publish(write_for(record("c", visibility())))
        assert [e.entity_id for e in reader.read(request).entities] == ["a", "b"]
        (version,) = reader._view.iter_node_versions("a")
        with pytest.raises(ReadIntegrityError, match="audit disagree"):
            reader._audit(replace(version, logical_id="not-a"))
        assert calls == [1]
        stats = reader.audit_cache_stats
        # One cold commit load; every later same-commit version reuses it.
        assert stats["misses"] == 1 and stats["hits"] >= 3
        assert stats["commits"] == 1 and stats["retained_bytes"] > 0
    assert not reader._audit_cache and reader._audit_cache_bytes == 0
    closed = reader.audit_cache_stats
    assert closed["commits"] == 0 and closed["retained_bytes"] == 0
    assert closed["hits"] == stats["hits"] and closed["misses"] == stats["misses"]

    with GestaltReadSessionFactory(store).open(scope) as session:
        instrument(session.reader)
        session.reader.read(request)
        assert calls == [1, 1]
        fresh = session.reader.audit_cache_stats
        assert fresh["misses"] == 1 and fresh["hits"] >= 1  # counters are session-local


@pytest.mark.parametrize("small_byte_budget", [False, True])
def test_audit_cache_skips_oversize_tables_and_evicts_lru(graph, monkeypatch, small_byte_budget):
    from synirmos.storage import readers

    store, publish = graph
    for entity_id in ("a", "b", "c"):
        publish(write_for(record(entity_id, visibility())))
    monkeypatch.setattr(readers, "_AUDIT_CACHE_MAX_COMMITS", 2)
    if small_byte_budget:
        monkeypatch.setattr(readers, "_AUDIT_CACHE_MAX_BYTES", 1)
    with GestaltReadSessionFactory(store).open(grant(store=store)) as session:
        reader = session.reader
        for logical_id in ("a", "b", "a", "c"):
            assert reader._node_winner(logical_id)[0].entity_id == logical_id
        assert tuple(reader._audit_cache) == (() if small_byte_budget else (1, 3))
        assert reader._audit_cache_bytes <= readers._AUDIT_CACHE_MAX_BYTES


@pytest.mark.parametrize(
    "field,value",
    [
        ("database_id", "wrong:database"),
        ("snapshot_id", "wrong:snapshot"),
        ("provenance_fingerprint", json_fingerprint("wrong")),
        ("graph_profile_fingerprint", json_fingerprint("wrong")),
        ("ontology_release", "wrong"),
        ("commit_horizon", 0),
        ("commit_horizon", None),
        ("point", ReadPoint(valid_time=LATER, info_horizon=LATER)),
    ],
)
def test_pin_tampering_is_rejected_and_native_views_close(graph, monkeypatch, field, value):
    store, publish = graph
    publish(write_for(record("a", visibility())))
    scope = grant(store=store)
    wrong = scope.model_copy(update={"snapshot": scope.snapshot.model_copy(update={field: value})})
    active = []
    native = store._db.current_read_view

    @contextmanager
    def counted(**kwargs):
        active.append(True)
        try:
            with native(**kwargs) as snapshot:
                yield snapshot
        finally:
            active.pop()

    monkeypatch.setattr(store._db, "current_read_view", counted)
    with pytest.raises(ValueError, match="pin"):
        GestaltReadSessionFactory(store).open(wrong)
    assert active == []
    assert read(store, scope).entities
    assert active == []


def test_wrong_database_and_future_commit_are_rejected(graph, tmp_path):
    store, publish = graph
    publish(write_for(record("a", visibility())))
    scope = grant(store=store)
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "other")), run_id="test"
    ) as other:
        wrong = scope.model_copy(
            update={"snapshot": scope.snapshot.model_copy(update={"commit_horizon": 0})}
        )
        with pytest.raises(ValueError, match="pin"):
            GestaltReadSessionFactory(other).open(wrong)
    with pytest.raises(ValueError, match="newer"):
        grant(store=store, through_commit=2)


def test_pinned_and_reopened_edges_survive_current_projection_deletion(graph, monkeypatch):
    store, publish = graph
    link = edge_write_for(edge("a", "b", visibility()))
    publish(write_for(record("a", visibility())), write_for(record("b", visibility())), link)
    scope = grant(store=store)
    factory = GestaltReadSessionFactory(store)
    with factory.open(scope) as session:
        reader = session.reader
        request = ContextRequest(subject_id="q", scope=scope)
        before = reader.read(request)
        publish(
            link.model_copy(
                update={
                    "intent": VersionIntent(
                        version_key="retract:link", operation=WriteOperation.RETRACT
                    )
                }
            )
        )
        assert store._db.get_edge(link.relationship_id) is None
        assert reader.read(request).relationships == before.relationships
    assert read(store, scope).relationships == before.relationships
    assert read(store, grant(store=store)).relationships == ()
    with pytest.raises(ReadSessionClosedError):
        reader.read(request)
    with pytest.raises(ReadSessionClosedError):
        session.__enter__()


@pytest.mark.parametrize("kind", ["node", "edge"])
@pytest.mark.parametrize("retraction_valid", [NOW, LATER])
def test_later_retractions_apply_only_at_justified_horizon_and_validity(
    graph, kind, retraction_valid
):
    store, publish = graph
    target = write_for(record("a", visibility()))
    if kind == "edge":
        publish(target, write_for(record("b", visibility())))
        target = edge_write_for(edge("a", "b", visibility()))
    publish(target)
    publish(
        target.model_copy(
            update={
                "visibility": visibility(valid=retraction_valid, observed=LATER),
                "intent": VersionIntent(
                    version_key="retract:target", operation=WriteOperation.RETRACT
                ),
            }
        )
    )
    for point, expected in [
        (ReadPoint(valid_time=NOW, info_horizon=NOW), True),
        (ReadPoint(valid_time=LATER, info_horizon=NOW), True),
        (ReadPoint(valid_time=NOW, info_horizon=LATER), retraction_valid == LATER),
        (ReadPoint(valid_time=LATER, info_horizon=LATER), False),
    ]:
        result = read(store, grant(store=store, point=point))
        assert bool(result.entities if kind == "node" else result.relationships) == expected


@pytest.mark.parametrize(
    "limits",
    [
        ReadLimits(max_candidates=0),
        ReadLimits(max_read_bytes=0),
        ReadLimits(max_memory_bytes=1),
        ReadLimits(deadline=NOW),
    ],
)
def test_unsupported_physical_guarantees_fail_before_opening_native_view(
    graph, monkeypatch, limits
):
    store, _ = graph
    scope = grant(store=store, limits=limits)

    def forbidden():
        pytest.fail("performed native work before capability negotiation")

    monkeypatch.setattr(store, "check_ready", forbidden)
    with pytest.raises(UnsupportedReadError):
        GestaltReadSessionFactory(store).open(scope)


def test_unknown_physical_work_is_not_zero(graph):
    store, publish = graph
    publish(write_for(record("a", visibility())))
    result = read(store, grant(store=store))
    assert result.entities
    assert result.usage.candidates is None and result.usage.read_bytes is None


def test_missing_graph_evidence_is_incomplete_not_silently_dropped(graph):
    store, publish = graph
    entity = write_for(record("a", visibility())).model_copy(update={"evidence_ids": ("ev",)})
    publish(entity)
    result = read(store, grant(store=store))
    assert result.status == "truncated" and result.gaps
    assert result.entities == () and result.continuation is None


def test_pin_replays_after_database_close_and_reopen(graph):
    store, publish = graph
    publish(write_for(record("a", visibility())))
    scope = grant(store=store)
    before = read(store, scope)
    publish(write_for(record("b", visibility())))
    settings = GraphSettings(path=str(store._db._store_path))
    store.close()
    with GestaltGraphStore.open(
        settings, run_id="reopen", node_indexes=("prov_run_id",)
    ) as reopened:
        assert read(reopened, scope).entities == before.entities
        assert grant(store=reopened, through_commit=1).snapshot == scope.snapshot


def test_missing_backend_snapshot_support_is_explicit(graph, monkeypatch):
    store, _ = graph

    @contextmanager
    def unsupported(**kwargs):
        raise NotImplementedError("not supported")
        yield

    monkeypatch.setattr(store._db, "current_read_view", unsupported)
    with pytest.raises(UnsupportedReadError, match="cannot pin"):
        grant(store=store)
