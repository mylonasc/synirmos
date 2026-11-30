"""Stage 4 composition tests: helpers collapse assembly, keep guarantees.

The manual paths stay pinned by the existing suites; these tests prove the
trusted helpers (`open_graph_store`, `publish_items`, `scoped_session`)
produce identical authorized behavior with fewer constructed objects.
"""

import pytest

from synirmos.core.context import ResultStatus
from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import ApprovalStatus
from synirmos.core.ports.knowledge import ReadSessionClosedError
from synirmos.core.temporal import ReadPoint
from synirmos.storage.composition import open_graph_store, publish_items, scoped_session
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider, load_active_release
from synirmos.storage.mappings.ontology_bundle import OntologyBundleMapper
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
    with scoped_session(
        store,
        profile=mapper.profile,
        point=point,
        source_instances=(mapper.source_instance,),
        collection_ids=(mapper.collection_id,),
        principal_id="test",
        authorization_fingerprint=json_fingerprint("p"),
    ) as session:
        assert load_active_release(store, session.scope) == release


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
        with scoped_session(
            store,
            profile=mapper.profile,
            point=point,
            source_instances=("other:source",),
            collection_ids=(mapper.collection_id,),
            principal_id="test",
            authorization_fingerprint=json_fingerprint("p"),
        ) as session:
            with pytest.raises(ValueError, match="no approved"):
                load_active_release(store, session.scope)
        with pytest.raises(ReadSessionClosedError):
            _ = session.reader
        with scoped_session(
            store,
            profile=mapper.profile,
            point=point,
            source_instances=(mapper.source_instance,),
            collection_ids=(mapper.collection_id,),
            principal_id="test",
            authorization_fingerprint=json_fingerprint("p"),
            approvals=(ApprovalStatus.PROPOSED,),
        ) as proposed:
            with pytest.raises(ValueError, match="no approved"):
                GraphOntologyContextProvider().select(reader=proposed.reader)


def test_history_selection_survives_the_helpers(tmp_path, mapper, policy):
    v1, v2 = versions()
    with open_graph_store(tmp_path / "h", profile=mapper.profile, run_id="t") as store:
        for release in (v1, v2):
            publish_items(
                store,
                mapper.project(release),
                mapper=mapper,
                policy=policy,
                run_id="t",
                capture_id=release.version,
            )
        for valid, expected in ((T1, v1), (T2, v2)):
            point = ReadPoint(valid_time=valid, info_horizon=valid)
            with scoped_session(
                store,
                profile=mapper.profile,
                point=point,
                source_instances=(mapper.source_instance,),
                collection_ids=(mapper.collection_id,),
                principal_id="test",
                authorization_fingerprint=json_fingerprint("p"),
            ) as session:
                assert session.scope.snapshot.point == point
                selected = GraphOntologyContextProvider().select(reader=session.reader)
                assert selected.release == expected
                assert selected.context.status is ResultStatus.COMPLETE
