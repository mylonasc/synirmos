"""One-pass full-scope winner selection equals per-id reads exactly (#88)."""

import pytest

from synirmos.core.context import ContextRequest, KnowledgeQuery
from synirmos.core.graph import Properties, VersionIntent, WriteOperation
from synirmos.core.limits import ReadLimits
from synirmos.storage.readers import GestaltReadSessionFactory
from tests.test_context import edge, edge_write_for, grant, record, visibility, write_for
from tests.test_read_reuse import _pin
from tests.test_read_reuse import world as world_fixture
from tests.test_read_sessions import graph as graph_fixture

world = world_fixture
graph = graph_fixture


def test_full_scan_read_matches_targeted_read_exactly(world):
    store, _receipt, _captured, _writers, _mappers = world
    scope = _pin(world)
    request = ContextRequest(subject_id="q", scope=scope)
    with GestaltReadSessionFactory(store).open(scope) as session:
        scan = session.reader.read(request)
        assert scan.entities and scan.relationships and scan.evidence
        targeted = session.reader.read(
            request.model_copy(
                update={
                    "query": KnowledgeQuery(
                        entity_ids=tuple(
                            [e.entity_id for e in scan.entities]
                            + [e.evidence_id for e in scan.evidence]
                        ),
                        relationship_ids=tuple(r.relationship_id for r in scan.relationships),
                    )
                }
            )
        )
    assert targeted.entities == scan.entities
    assert targeted.relationships == scan.relationships
    assert targeted.evidence == scan.evidence
    assert targeted.status == scan.status


def test_full_scan_selects_winners_in_one_native_pass_per_kind(world, monkeypatch):
    store, _receipt, _captured, _writers, _mappers = world
    scope = _pin(world)
    with GestaltReadSessionFactory(store).open(scope) as session:
        reader = session.reader
        calls: dict[str, list] = {"node": [], "edge": []}

        def counted(kind, original):
            def view(*logical_ids):
                calls[kind].append(logical_ids[0] if logical_ids else None)
                return original(*logical_ids)

            return view

        for name, kind in (("iter_node_versions", "node"), ("iter_edge_versions", "edge")):
            monkeypatch.setattr(reader._view, name, counted(kind, getattr(reader._view, name)))
        result = reader.read(ContextRequest(subject_id="q", scope=scope))
    assert result.entities and result.evidence
    # Exactly one unfiltered native pass per kind: no per-id history re-entry for
    # winner selection or for the evidence-cutoff lookups fed by that same pass.
    assert calls == {"node": [None], "edge": [None]}


def test_corrected_and_retracted_winners_match_between_scan_and_targeted(graph):
    store, publish = graph
    publish(write_for(record("a", visibility(), properties={"title": "first"})))
    publish(write_for(record("a", visibility(), properties={"title": "second"}, version="v:2")))
    publish(write_for(record("b", visibility())))
    link = edge_write_for(edge("a", "b", visibility()))
    publish(link)
    publish(
        link.model_copy(
            update={
                "intent": VersionIntent(
                    version_key="retract:link", operation=WriteOperation.RETRACT
                )
            }
        )
    )
    publish(write_for(record("c", visibility())))
    scope = grant(store=store)
    request = ContextRequest(subject_id="q", scope=scope)
    with GestaltReadSessionFactory(store).open(scope) as session:
        scan = session.reader.read(request)
        targeted = session.reader.read(
            request.model_copy(
                update={
                    "query": KnowledgeQuery(
                        entity_ids=("a", "b", "c"), relationship_ids=(link.relationship_id,)
                    )
                }
            )
        )
    assert [e.entity_id for e in scan.entities] == ["a", "b", "c"]
    corrected = next(e for e in scan.entities if e.entity_id == "a")
    assert corrected.properties == Properties({"title": "second"})
    assert scan.relationships == ()  # the retraction wins in the single pass
    assert targeted.entities == scan.entities
    assert targeted.relationships == scan.relationships


def test_paged_full_scan_round_trips_and_rejects_foreign_continuations(graph):
    store, publish = graph
    for name in ("a", "b", "c", "d"):
        publish(write_for(record(name, visibility())))
    scope = grant(store=store, limits=ReadLimits(max_results=2))
    with GestaltReadSessionFactory(store).open(scope) as session:
        page1 = session.reader.read(ContextRequest(subject_id="q", scope=scope))
        assert page1.status == "truncated" and page1.continuation
        page2 = session.reader.read(
            ContextRequest(subject_id="q", scope=scope, continuation=page1.continuation)
        )
        with pytest.raises(ValueError, match="Continuation does not match"):
            session.reader.read(
                ContextRequest(
                    subject_id="q", scope=scope, continuation="sha256:" + "0" * 64 + ":2"
                )
            )
    assert [e.entity_id for e in (*page1.entities, *page2.entities)] == ["a", "b", "c", "d"]
    assert page2.status == "complete"


def test_full_scan_digests_each_stored_projection_exactly_once(world, monkeypatch):
    """The digest cross-check replaces the two-sided rebuild: one canonicalization per version."""
    from synirmos.core.context import ContextRequest
    from synirmos.storage.backends import gestaltdb_writes as writes

    store, _receipt, _captured, _writers, _mappers = world
    scope = _pin(world)
    original = writes._entity_json
    counted: list = []

    def counting(entity):
        counted.append(entity)
        return original(entity)

    monkeypatch.setattr(writes, "_entity_json", counting)
    with GestaltReadSessionFactory(store).open(scope) as session:
        result = session.reader.read(ContextRequest(subject_id="q", scope=scope))
    assert result.entities and result.relationships
    versions = sum(len(commit.versions) for commit in store._db.temporal.iter_temporal_commits())
    assert versions > 1  # the corpus really is multi-version
    assert len(counted) == versions
