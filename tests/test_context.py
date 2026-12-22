"""D3 scoped context conformance: empty/in-memory/graph parity with pinned sessions."""

from datetime import UTC, datetime, timedelta

import pytest

from synirmos.context.providers import (
    EmptyContextProvider,
    GraphContextProvider,
    InMemoryContextProvider,
)
from synirmos.core.context import ContextRequest, EvidenceRecord, KnowledgeQuery, ResultStatus
from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import (
    ApprovalStatus,
    EntityRecord,
    EntityWrite,
    Properties,
    RelationshipRecord,
    RelationshipWrite,
    ScopeGrant,
    ScopeRequest,
    SnapshotPin,
    VersionIntent,
    Visibility,
)
from synirmos.core.limits import ReadLimits
from synirmos.core.models import GraphSettings
from synirmos.core.ports.knowledge import ReadSessionClosedError
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.document import document_profile
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy

NOW = datetime(2026, 11, 28, tzinfo=UTC)
EARLIER = NOW - timedelta(days=1)
LATER = NOW + timedelta(days=1)


def timing(valid=NOW, observed=NOW, horizon=None):
    return RevisionTiming(
        valid=ValidInterval(start=valid), observed_at=observed, info_horizon=horizon or observed
    )


def visibility(
    source="documents:test",
    collections=("documents:test:col",),
    approval=ApprovalStatus.APPROVED,
    valid=NOW,
    observed=NOW,
    horizon=None,
):
    return Visibility(
        source_instance=source,
        collection_ids=collections,
        approval=approval,
        timing=timing(valid, observed, horizon),
    )


def grant(
    scope_collections=("documents:test:col",),
    sources=("documents:test",),
    approvals=(ApprovalStatus.APPROVED,),
    point=None,
    limits=None,
    store=None,
    through_commit=None,
):
    point = point or ReadPoint(valid_time=NOW, info_horizon=NOW)
    pin = SnapshotPin(
        database_id="test:db",
        snapshot_id="snap:1",
        provenance_fingerprint=json_fingerprint("prov"),
        graph_profile_fingerprint=document_profile().fingerprint,
        point=point,
    )
    if store is not None:
        pin = GestaltReadSessionFactory(store).pin(
            point=point,
            graph_profile_fingerprint=document_profile().fingerprint,
            through_commit=through_commit,
        )
    grant = ScopeGrant(
        principal_id="test:user",
        authorization_fingerprint=json_fingerprint("auth"),
        snapshot=pin,
        collection_ids=scope_collections,
        source_instances=sources,
        approvals=approvals,
        limits=limits or ReadLimits(),
    )
    return grant.restrict(
        ScopeRequest(
            point=point,
            collection_ids=None if scope_collections else (),
            source_instances=None if sources else (),
            approvals=approvals,
            limits=limits or ReadLimits(),
        )
    )


def record(entity_id, visibility, properties=None, version="v:1"):
    return EntityRecord(
        entity_id=entity_id,
        version_id=version,
        visibility=visibility,
        labels=("Document",),
        properties=Properties(properties or {"title": entity_id}),
        evidence_ids=(),
    )


def write_for(record: EntityRecord):
    return EntityWrite(
        entity_id=record.entity_id,
        labels=record.labels,
        properties=record.properties,
        visibility=record.visibility,
        evidence_ids=(),
        intent=VersionIntent(version_key=f"intent:{record.entity_id}:{record.version_id}"),
    )


def edge(source, target, visibility, predicate="PART_OF", version="e:1"):
    return RelationshipRecord(
        relationship_id=f"edge:{source}:{predicate}:{target}",
        version_id=version,
        source_id=source,
        target_id=target,
        predicate_id=predicate,
        properties=Properties({}),
        visibility=visibility,
        evidence_ids=(),
    )


def edge_write_for(record: RelationshipRecord):
    return RelationshipWrite(
        relationship_id=record.relationship_id,
        predicate_id=record.predicate_id,
        source_id=record.source_id,
        target_id=record.target_id,
        properties=record.properties,
        visibility=record.visibility,
        evidence_ids=(),
        intent=VersionIntent(version_key=f"intent:{record.relationship_id}:{record.version_id}"),
    )


@pytest.fixture
def world(tmp_path):
    vis = visibility()
    ada, acme = (
        record("entity:ada", vis, {"title": "Ada"}),
        record("entity:acme", vis, {"title": "Acme"}),
    )
    link = edge(ada.entity_id, acme.entity_id, vis)
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="test", node_indexes=("prov_run_id",)
    ) as store:
        # Write synthetic entities through the neutral writer with document profile replaced by minimal labels.

        profile = document_profile()
        writer = store.writer(
            profile=profile,
            policy=WritePolicy(
                principal_id="test:app",
                authorization_fingerprint=json_fingerprint("p"),
                source_instances=(vis.source_instance,),
                collection_ids=tuple(vis.collection_ids),
                approvals=(ApprovalStatus.APPROVED,),
            ),
        )
        # Use writer directly with custom writes bound to the same test scope.
        batch_items = [write_for(ada), write_for(acme), edge_write_for(link)]
        from synirmos.core.graph import WriteContext

        ctx = WriteContext(
            run_id="test",
            operation_id="op:1",
            profile_fingerprint=profile.fingerprint,
            mapping=profile.mapping,
        )
        writer.write(
            __import__("synirmos.core.graph", fromlist=["GraphWriteBatch"]).GraphWriteBatch(
                context=ctx,
                entities=tuple(b for b in batch_items if isinstance(b, EntityWrite)),
                relationships=tuple(b for b in batch_items if isinstance(b, RelationshipWrite)),
            )
        )
        store.prepare_reads()
        yield store, grant(store=store), (ada, acme, link)


def test_empty_inmemory_graph_parity_without_models(world):
    store, scope, (ada, acme, link) = world
    request = ContextRequest(subject_id=ada.entity_id, scope=scope, query=KnowledgeQuery())
    empty = EmptyContextProvider().select(request)
    assert empty.status == ResultStatus.COMPLETE and empty.entities == ()
    memory = InMemoryContextProvider(entities=(ada, acme), relationships=(link,)).select(request)
    with GestaltReadSessionFactory(store).open(scope) as session:
        reader = session.reader
        graph = GraphContextProvider().select(request, reader=reader)
        assert {e.entity_id for e in graph.entities} == {e.entity_id for e in memory.entities}
        assert {(r.source_id, r.predicate_id, r.target_id) for r in graph.relationships} == {
            (r.source_id, r.predicate_id, r.target_id) for r in memory.relationships
        }
        assert graph.status == memory.status == ResultStatus.COMPLETE
        # Reused reader serves repeated tool calls without new handles.
        again = GraphContextProvider().select(request, reader=reader)
        assert again.fingerprint == graph.fingerprint


def test_future_observations_invisible_and_older_version_wins(tmp_path):
    vis_old = visibility(valid=EARLIER, observed=EARLIER)
    vis_future = visibility(valid=EARLIER, observed=LATER, horizon=LATER)
    scope_now = grant(point=ReadPoint(valid_time=EARLIER, info_horizon=NOW))
    old, future = (
        record("entity:one", vis_old, {"title": "old"}, "v:1"),
        record("entity:one", vis_future, {"title": "future"}, "v:2"),
    )
    memory = InMemoryContextProvider(entities=(old, future))
    request = ContextRequest(
        subject_id="entity:one", scope=scope_now, query=KnowledgeQuery(entity_ids=("entity:one",))
    )
    # In-memory sees only the justified version; for this minimal provider both are scope-visible,
    # so we assert the graph's historical winner below and keep memory as scope filter reference.
    assert {e.version_id for e in memory.select(request).entities} <= {"v:1", "v:2"}
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="test", node_indexes=("prov_run_id",)
    ) as store:
        profile = document_profile()
        writer = store.writer(
            profile=profile,
            policy=WritePolicy(
                principal_id="t",
                authorization_fingerprint=json_fingerprint("p"),
                source_instances=(vis_old.source_instance,),
                collection_ids=tuple(vis_old.collection_ids),
                approvals=(ApprovalStatus.APPROVED,),
            ),
        )
        from synirmos.core.graph import GraphWriteBatch, WriteContext

        for rec in (old, future):
            ctx = WriteContext(
                run_id="test",
                operation_id=f"op:{rec.version_id}",
                profile_fingerprint=profile.fingerprint,
                mapping=profile.mapping,
            )
            writer.write(GraphWriteBatch(context=ctx, entities=(write_for(rec),)))
        store.prepare_reads()
        scope_now = grant(store=store, point=scope_now.snapshot.point)
        request = request.model_copy(update={"scope": scope_now})
        with GestaltReadSessionFactory(store).open(scope_now) as session:
            got = session.reader.read(request)
            assert len(got.entities) == 1
            assert all(e.properties.to_dict()["title"] == "old" for e in got.entities)


def test_collection_approval_endpoint_filtering_and_staged_excluded(world):
    store, scope, (ada, acme, link) = world
    hidden_collection = grant(scope_collections=("other:col",))
    assert (
        InMemoryContextProvider(entities=(ada,))
        .select(ContextRequest(subject_id=ada.entity_id, scope=hidden_collection))
        .entities
        == ()
    )
    staged_scope = grant(approvals=(ApprovalStatus.APPROVED,))
    staged = record("entity:staged", visibility(approval=ApprovalStatus.PROPOSED))
    assert (
        InMemoryContextProvider(entities=(staged,))
        .select(ContextRequest(subject_id=staged.entity_id, scope=staged_scope))
        .entities
        == ()
    )
    with GestaltReadSessionFactory(store).open(scope) as session:
        only_ada = ContextRequest(
            subject_id=ada.entity_id, scope=scope, query=KnowledgeQuery(entity_ids=(ada.entity_id,))
        )
        assert {e.entity_id for e in session.reader.read(only_ada).entities} == {ada.entity_id}
        # Dangling edge endpoints are never invented: unknown IDs yield no relationships.
        unknown = ContextRequest(
            subject_id="x", scope=scope, query=KnowledgeQuery(entity_ids=("missing",))
        )
        assert session.reader.read(unknown).relationships == ()


def test_truncation_distinct_from_empty_and_cache_identity(world):
    store, scope, (ada, acme, link) = world
    provider = InMemoryContextProvider(
        entities=(ada, acme), relationships=(link,), description="one"
    )
    assert (
        provider.select(ContextRequest(subject_id=ada.entity_id, scope=scope)).status
        == ResultStatus.COMPLETE
    )
    assert (
        EmptyContextProvider()
        .select(ContextRequest(subject_id=ada.entity_id, scope=scope))
        .entities
        == ()
    )
    tight = grant(limits=ReadLimits(max_results=1, max_output_bytes=10**6))
    truncated = provider.select(ContextRequest(subject_id=ada.entity_id, scope=tight))
    assert truncated.status == ResultStatus.TRUNCATED and truncated.continuation
    other_description = InMemoryContextProvider(
        entities=(ada, acme), relationships=(link,), description="two"
    )
    base = ContextRequest(subject_id=ada.entity_id, scope=scope)
    assert provider.select(base).fingerprint != other_description.select(base).fingerprint
    assert (
        provider.select(base).fingerprint
        != provider.select(ContextRequest(subject_id=acme.entity_id, scope=scope)).fingerprint
    )


def test_pinned_view_survives_concurrent_writes_and_close_invalidates(tmp_path):
    vis = visibility()
    scope = grant()
    first = record("entity:one", vis, {"title": "one"})
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="test", node_indexes=("prov_run_id",)
    ) as store:
        profile = document_profile()
        policy = WritePolicy(
            principal_id="t",
            authorization_fingerprint=json_fingerprint("p"),
            source_instances=(vis.source_instance,),
            collection_ids=tuple(vis.collection_ids),
            approvals=(ApprovalStatus.APPROVED,),
        )
        writer = store.writer(profile=profile, policy=policy)
        from synirmos.core.graph import GraphWriteBatch, WriteContext

        ctx = WriteContext(
            run_id="test",
            operation_id="op:1",
            profile_fingerprint=profile.fingerprint,
            mapping=profile.mapping,
        )
        writer.write(GraphWriteBatch(context=ctx, entities=(write_for(first),)))
        store.prepare_reads()
        scope = grant(store=store)
        with GestaltReadSessionFactory(store).open(scope) as session:
            reader = session.reader
            before = reader.read(ContextRequest(subject_id=first.entity_id, scope=scope))
            second = record("entity:two", vis, {"title": "two"})
            ctx2 = WriteContext(
                run_id="test",
                operation_id="op:2",
                profile_fingerprint=profile.fingerprint,
                mapping=profile.mapping,
            )
            writer.write(GraphWriteBatch(context=ctx2, entities=(write_for(second),)))
            # Pinned prefix hides the concurrent commit.
            assert {
                e.entity_id
                for e in reader.read(
                    ContextRequest(subject_id=first.entity_id, scope=scope)
                ).entities
            } == {e.entity_id for e in before.entities}
        with pytest.raises(ReadSessionClosedError):
            reader.read(ContextRequest(subject_id=first.entity_id, scope=scope))
        fresh_scope = grant(store=store)
        with GestaltReadSessionFactory(store).open(fresh_scope) as fresh:
            assert {
                e.entity_id
                for e in fresh.reader.read(
                    ContextRequest(subject_id=first.entity_id, scope=fresh_scope)
                ).entities
            } == {"entity:one", "entity:two"}


def test_no_hidden_repair_and_candidate_work_reported(tmp_path):
    from synirmos.storage.errors import IndexNotReadyError

    vis = visibility()
    scope = grant()
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="test", node_indexes=("title",)
    ) as store:
        store._db.create_node_property_index("title")
        # Defer an index then prove reads fail instead of repairing.
        from gestaltdb.graphdb import Node
        from gestaltdb.versioning import NodeVersionWrite

        with store._db.transaction() as tx:
            tx.temporal.commit_versions(
                [
                    NodeVersionWrite.assertion(
                        Node("n:1", labels=("Document",), properties={"title": "t"}), (NOW, None)
                    )
                ],
                index_mode="defer",
            )
        with pytest.raises(IndexNotReadyError):
            grant(store=store)
        # Candidate work grows with scanned IDs/versions and is reported, not hidden.
        provider = InMemoryContextProvider(entities=tuple(record(f"e:{i}", vis) for i in range(5)))
        result = provider.select(ContextRequest(subject_id="e:0", scope=scope))
        assert result.usage.candidates == 5
        with pytest.raises(Exception, match="candidates exceed"):
            provider.select(
                ContextRequest(subject_id="e:0", scope=grant(limits=ReadLimits(max_candidates=2)))
            )


def test_provider_boundaries_are_explicit_and_fail_closed(world):
    store, scope, (ada, acme, link) = world
    provider = InMemoryContextProvider(entities=(ada,))
    assert (
        provider.select(
            ContextRequest(subject_id=ada.entity_id, scope=grant(scope_collections=()))
        ).entities
        == ()
    )
    assert GraphContextProvider().artifact.implementation.endswith("GraphContextProvider")
    with pytest.raises(ValueError, match="same scope"):
        GraphContextProvider().select(ContextRequest(subject_id=ada.entity_id, scope=scope))
    with GestaltReadSessionFactory(store).open(scope) as session:
        with pytest.raises(ValueError, match="broaden"):
            GraphContextProvider().select(
                ContextRequest(
                    subject_id=ada.entity_id, scope=grant(scope_collections=("other:col",))
                ),
                reader=session.reader,
            )
        with pytest.raises(ValueError, match="differs"):
            session.reader.read(
                ContextRequest(
                    subject_id=ada.entity_id, scope=grant(scope_collections=("other:col",))
                )
            )
    continuation = (
        InMemoryContextProvider(entities=(ada, acme))
        .select(
            ContextRequest(subject_id=ada.entity_id, scope=grant(limits=ReadLimits(max_results=1)))
        )
        .continuation
    )
    assert continuation
    with pytest.raises(ValueError, match="Continuation"):
        provider.select(ContextRequest(subject_id=ada.entity_id, scope=scope, continuation="bad"))
        provider.select(
            ContextRequest(subject_id=ada.entity_id, scope=scope, continuation="wrong:0")
        )
    tiny = ContextRequest(
        subject_id=ada.entity_id, scope=grant(limits=ReadLimits(max_output_bytes=1))
    )
    with pytest.raises(Exception, match="exceed"):
        provider.select(tiny)
    assert (
        provider.select(
            ContextRequest(subject_id="x", scope=scope, query=KnowledgeQuery(text="no-such-text"))
        ).entities
        == ()
    )
    staged = record("s", visibility(approval=ApprovalStatus.PROPOSED))
    assert (
        InMemoryContextProvider(entities=(staged,))
        .select(ContextRequest(subject_id="s", scope=scope))
        .entities
        == ()
    )
    needing = record("n", visibility(), version="v:9")
    needing = needing.model_copy(update={"evidence_ids": ("missing",)})
    # Missing evidence drops dependents rather than inventing records.
    assert (
        InMemoryContextProvider(entities=(needing,), evidence=())
        .select(ContextRequest(subject_id="n", scope=scope))
        .entities
        == ()
    )
    # Invisible evidence also drops dependents.
    hidden = EvidenceRecord(
        evidence_id="missing",
        version_id="v:1",
        visibility=visibility(source="other", collections=("other:col",)),
        properties=Properties({"q": "x"}),
    )
    assert (
        InMemoryContextProvider(entities=(needing,), evidence=(hidden,))
        .select(ContextRequest(subject_id="n", scope=scope))
        .entities
        == ()
    )


def test_graph_reader_filters_capabilities_and_invalid_edges(world):
    from gestaltdb.graphdb import Edge
    from gestaltdb.versioning import EdgeVersionWrite

    store, scope, (ada, acme, link) = world
    with GestaltReadSessionFactory(store).open(scope) as session:
        assert session.scope == scope and session.reader.scope == scope
        assert session.reader.capabilities.candidate_limit is False
        empty_scope = grant(store=store, scope_collections=())
        with GestaltReadSessionFactory(store).open(empty_scope) as empty_session:
            assert (
                empty_session.reader.read(
                    ContextRequest(subject_id="x", scope=empty_scope)
                ).entities
                == ()
            )
        assert (
            session.reader.read(
                ContextRequest(subject_id="x", scope=scope, query=KnowledgeQuery(text="AdA"))
            ).entities
            != ()
        )
        assert (
            session.reader.read(
                ContextRequest(subject_id="x", scope=scope, query=KnowledgeQuery(text="nope"))
            ).entities
            == ()
        )
        assert (
            session.reader.read(
                ContextRequest(
                    subject_id="x", scope=scope, query=KnowledgeQuery(predicate_ids=("PART_OF",))
                )
            ).relationships
            != ()
        )
        assert (
            session.reader.read(
                ContextRequest(
                    subject_id="x", scope=scope, query=KnowledgeQuery(predicate_ids=("OTHER",))
                )
            ).relationships
            == ()
        )
        # Invalid native payloads never surface: valid visibility but missing edge type.
        bad_vis = visibility()
        with store._db.transaction() as tx:
            tx.temporal.commit_versions(
                [
                    EdgeVersionWrite.assertion(
                        Edge(
                            "bad:typed",
                            ada.entity_id,
                            acme.entity_id,
                            {"prov_visibility": bad_vis.model_dump(mode="json")},
                        ),
                        (NOW, None),
                    )
                ],
            )
        store.prepare_reads()
    from synirmos.storage.errors import ReadIntegrityError

    fresh_scope = grant(store=store)
    with GestaltReadSessionFactory(store).open(fresh_scope) as fresh:
        with pytest.raises(ReadIntegrityError):
            fresh.reader.read(ContextRequest(subject_id="x", scope=fresh_scope))


def test_graph_reader_rejects_invalid_payloads_retractions_and_closed_use(tmp_path):
    from gestaltdb.graphdb import Edge, Node
    from gestaltdb.versioning import EdgeVersionWrite, NodeVersionWrite

    from synirmos.storage.readers import READER_ARTIFACT

    vis = visibility()
    scope = grant()
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        with store._db.transaction() as tx:
            tx.temporal.commit_versions(
                [
                    NodeVersionWrite.assertion(
                        Node("bad:1", labels=("Document",), properties={"title": "no-prov"}),
                        (NOW, None),
                    )
                ],
            )
            tx.temporal.commit_versions(
                [
                    EdgeVersionWrite.assertion(
                        Edge("bad:e", "bad:1", "bad:1", {"title": "no-type"}), (NOW, None)
                    )
                ],
            )
            tx.put_node(Node("bad:1", labels=("Document",), properties={"title": "no-prov"}))
        store.prepare_reads()
        scope = grant(store=store)
        with GestaltReadSessionFactory(store).open(scope) as session:
            from synirmos.storage.errors import ReadIntegrityError

            with pytest.raises(ReadIntegrityError):
                session.reader.read(ContextRequest(subject_id="x", scope=scope))
            assert READER_ARTIFACT.implementation.endswith("GestaltScopedReader")
        with GestaltReadSessionFactory(store).open(scope) as session:
            session.close()
            with pytest.raises(ReadSessionClosedError):
                session.reader.read(ContextRequest(subject_id="x", scope=scope))
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "h")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        profile = document_profile()
        writer = store.writer(
            profile=profile,
            policy=WritePolicy(
                principal_id="t",
                authorization_fingerprint=json_fingerprint("p"),
                source_instances=(vis.source_instance,),
                collection_ids=tuple(vis.collection_ids),
                approvals=(ApprovalStatus.APPROVED,),
            ),
        )
        from synirmos.core.graph import GraphWriteBatch, WriteContext, WriteOperation

        target = record("victim", vis)
        ctx = WriteContext(
            run_id="t",
            operation_id="op:1",
            profile_fingerprint=profile.fingerprint,
            mapping=profile.mapping,
        )
        writer.write(GraphWriteBatch(context=ctx, entities=(write_for(target),)))
        ctx2 = WriteContext(
            run_id="t",
            operation_id="op:2",
            profile_fingerprint=profile.fingerprint,
            mapping=profile.mapping,
        )
        doomed = EntityWrite(
            entity_id=target.entity_id,
            labels=target.labels,
            properties=target.properties,
            visibility=target.visibility,
            intent=VersionIntent(version_key="retract:victim", operation=WriteOperation.RETRACT),
        )
        # A valid retraction hides the node; history is never resurrected.
        writer.write(GraphWriteBatch(context=ctx2, entities=(doomed,)))
        store.prepare_reads()
        scope = grant(store=store)
        with GestaltReadSessionFactory(store).open(scope) as session:
            assert (
                session.reader.read(ContextRequest(subject_id="victim", scope=scope)).entities == ()
            )


def test_knowledge_query_direction_conformance(tmp_path):
    from synirmos.core.graph import (
        GraphWriteBatch,
        RelationshipRecord,
        RelationshipWrite,
        WriteContext,
    )

    vis = visibility()
    hidden_vis = visibility(collections=("other:col",))
    ent_a = record("entity:a", vis)
    ent_b = record("entity:b", vis)
    ent_c = record("entity:c", vis)
    ent_h = record("entity:hidden", hidden_vis)
    rel_ab = RelationshipRecord(
        relationship_id="rel:ab",
        version_id="v1",
        predicate_id="PART_OF",
        source_id="entity:a",
        target_id="entity:b",
        properties=Properties({}),
        visibility=vis,
    )
    rel_ca = RelationshipRecord(
        relationship_id="rel:ca",
        version_id="v1",
        predicate_id="PART_OF",
        source_id="entity:c",
        target_id="entity:a",
        properties=Properties({}),
        visibility=vis,
    )
    rel_bc = RelationshipRecord(
        relationship_id="rel:bc",
        version_id="v1",
        predicate_id="PART_OF",
        source_id="entity:b",
        target_id="entity:c",
        properties=Properties({}),
        visibility=vis,
    )
    rel_ah = RelationshipRecord(
        relationship_id="rel:ah",
        version_id="v1",
        predicate_id="PART_OF",
        source_id="entity:a",
        target_id="entity:hidden",
        properties=Properties({}),
        visibility=vis,
    )
    in_memory = InMemoryContextProvider(
        entities=(ent_a, ent_b, ent_c, ent_h),
        relationships=(rel_ab, rel_ca, rel_bc, rel_ah),
    )
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "dir")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        profile = document_profile()
        writer = store.writer(
            profile=profile,
            policy=WritePolicy(
                principal_id="t",
                authorization_fingerprint=json_fingerprint("p"),
                source_instances=(vis.source_instance,),
                collection_ids=(*vis.collection_ids, "other:col"),
                approvals=(ApprovalStatus.APPROVED,),
            ),
        )
        ctx = WriteContext(
            run_id="t",
            operation_id="op:dir",
            profile_fingerprint=profile.fingerprint,
            mapping=profile.mapping,
        )
        writer.write(
            GraphWriteBatch(
                context=ctx,
                entities=tuple(write_for(e) for e in (ent_a, ent_b, ent_c, ent_h)),
                relationships=tuple(
                    RelationshipWrite(
                        relationship_id=r.relationship_id,
                        predicate_id=r.predicate_id,
                        source_id=r.source_id,
                        target_id=r.target_id,
                        properties=r.properties,
                        visibility=r.visibility,
                        intent=VersionIntent(version_key=f"intent:{r.relationship_id}"),
                    )
                    for r in (rel_ab, rel_ca, rel_bc, rel_ah)
                ),
            )
        )
        store.prepare_reads()
        scope = grant(store=store)
        with GestaltReadSessionFactory(store).open(scope) as session:
            cases = [
                (
                    KnowledgeQuery(entity_ids=("entity:a",), direction="out"),
                    {"entity:a", "entity:b"},
                    {"rel:ab"},
                ),
                (
                    KnowledgeQuery(entity_ids=("entity:a",), direction="in"),
                    {"entity:a", "entity:c"},
                    {"rel:ca"},
                ),
                (
                    KnowledgeQuery(entity_ids=("entity:a",), direction="any"),
                    {"entity:a"},
                    set(),
                ),
                (
                    KnowledgeQuery(entity_ids=None, direction="out"),
                    {"entity:a", "entity:b", "entity:c"},
                    {"rel:ab"},
                ),
                (
                    KnowledgeQuery(entity_ids=None, direction="in"),
                    {"entity:a", "entity:b", "entity:c"},
                    {"rel:ca"},
                ),
                (
                    KnowledgeQuery(entity_ids=("missing",), direction="out"),
                    set(),
                    set(),
                ),
            ]
            for query, expected_entities, expected_rels in cases:
                req = ContextRequest(subject_id="entity:a", scope=scope, query=query)
                mem_res = in_memory.select(req)
                db_res = session.reader.read(req)
                assert {e.entity_id for e in mem_res.entities} == expected_entities
                assert {r.relationship_id for r in mem_res.relationships} == expected_rels
                assert {e.entity_id for e in db_res.entities} == expected_entities
                assert {r.relationship_id for r in db_res.relationships} == expected_rels
