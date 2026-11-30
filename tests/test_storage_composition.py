"""Stage 4 composition tests: helpers collapse assembly, keep guarantees.

The manual paths stay pinned by the existing suites; these tests prove the
trusted helpers (`open_graph_store`, `publish_items`, `scoped_session`)
produce identical authorized behavior with fewer constructed objects.
"""

import pytest

from synirmos.core.context import ResultStatus
from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import ApprovalStatus, ScopeGrant, ScopeRequest, WriteLimits
from synirmos.core.models import CoverageGap, CoverageStatus
from synirmos.core.ports.knowledge import ReadSessionClosedError
from synirmos.core.temporal import ReadPoint
from synirmos.storage.composition import open_graph_store, publish_items, scoped_session
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.mappings.ontology_bundle import OntologyBundleMapper
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy
from tests.test_ontology_persistence import T1, T2
from tests.test_ontology_releases import versions


@pytest.fixture
def mapper():
    return OntologyBundleMapper()


@pytest.fixture
def policy(mapper):
    return WritePolicy(
        principal_id="test",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=(mapper.source_instance,),
        collection_ids=(mapper.collection_id,),
        approvals=(mapper.approval,),
    )


@pytest.fixture
def store(tmp_path, mapper):
    with open_graph_store(tmp_path / "g", profile=mapper.profile, run_id="t") as store:
        yield store


def issue_grant(store, mapper, policy, point):
    return ScopeGrant(
        principal_id=policy.principal_id,
        authorization_fingerprint=policy.authorization_fingerprint,
        source_instances=policy.source_instances,
        collection_ids=policy.collection_ids,
        approvals=policy.approvals,
        snapshot=GestaltReadSessionFactory(store).pin(
            point=point, graph_profile_fingerprint=mapper.profile.fingerprint
        ),
    )


def test_open_graph_store_derives_indexes_from_profile(tmp_path, mapper):
    with open_graph_store(tmp_path / "g", profile=mapper.profile, run_id="t") as store:
        store.check_ready()
        assert store._node_indexes == ("prov_run_id",)
        assert store._edge_indexes == ()


def test_publish_items_matches_the_manual_path(store, mapper, policy):
    release, _ = versions()
    publish_items(
        store,
        mapper.project(release),
        mapper=mapper,
        policy=policy,
        run_id="t",
        capture_id=release.version,
    )
    before = len(tuple(store._db.temporal.iter_temporal_commits()))
    publish_items(
        store,
        mapper.project(release),
        mapper=mapper,
        policy=policy,
        run_id="t",
        capture_id=release.version,
    )
    assert len(tuple(store._db.temporal.iter_temporal_commits())) == before
    point = ReadPoint(valid_time=T1, info_horizon=T1)
    grant = issue_grant(store, mapper, policy, point)
    with scoped_session(store, grant=grant, request=ScopeRequest(point=point)) as session:
        assert GraphOntologyContextProvider().select(reader=session.reader).release == release


def test_scoped_session_enforces_scope_and_closes(tmp_path, mapper, policy):
    release, _ = versions()
    with open_graph_store(tmp_path / "g", profile=mapper.profile, run_id="t") as store:
        publish_items(
            store,
            mapper.project(release),
            mapper=mapper,
            policy=policy,
            run_id="t",
            capture_id=release.version,
        )
        point = ReadPoint(valid_time=T1, info_horizon=T1)
        grant = issue_grant(store, mapper, policy, point)
        with scoped_session(
            store,
            grant=grant,
            request=ScopeRequest(point=point, source_instances=()),
        ) as session:
            with pytest.raises(ValueError, match="no approved"):
                GraphOntologyContextProvider().select(reader=session.reader)
        with pytest.raises(ReadSessionClosedError):
            _ = session.reader
        with scoped_session(
            store,
            grant=grant,
            request=ScopeRequest(point=point, approvals=(ApprovalStatus.PROPOSED,)),
        ) as proposed:
            with pytest.raises(ValueError, match="no approved"):
                GraphOntologyContextProvider().select(reader=proposed.reader)


def test_history_selection_replays_the_host_pin(store, mapper, policy):
    v1, v2 = versions()
    point = ReadPoint(valid_time=T2, info_horizon=T2)
    grants = []
    for release in (v1, v2):
        publish_items(
            store,
            mapper.project(release),
            mapper=mapper,
            policy=policy,
            run_id="t",
            capture_id=release.version,
        )
        grants.append(issue_grant(store, mapper, policy, point))
    for grant, expected in zip(grants, (v1, v2), strict=True):
        with scoped_session(store, grant=grant, request=ScopeRequest(point=point)) as session:
            assert session.scope.snapshot == grant.snapshot
            selected = GraphOntologyContextProvider().select(reader=session.reader)
            assert selected.release == expected
            assert selected.context.status is ResultStatus.COMPLETE


@pytest.mark.parametrize("handle_gap", [True, False])
def test_publication_handles_gaps_explicitly(store, mapper, policy, handle_gap):
    release, _ = versions()
    bundle, activation = mapper.project(release)
    gap = CoverageGap(
        code="missing", status=CoverageStatus.PARTIAL, message="Missing source page", source="test"
    )
    reported = []

    def publish():
        publish_items(
            store,
            (bundle, activation, gap),
            mapper=mapper,
            policy=policy,
            run_id="t",
            capture_id=release.version,
            limits=WriteLimits(max_records=1),
            on_gap=reported.append if handle_gap else None,
        )

    if handle_gap:
        publish()
        assert reported == [gap]
    else:
        with pytest.raises(ValueError, match="coverage gap requires a handler"):
            publish()
        assert len(tuple(store._db.temporal.iter_temporal_commits())) == 1
