"""Stage 4 composition tests: helpers collapse assembly, keep guarantees."""

import pytest

from synirmos.core.context import ResultStatus
from synirmos.core.graph import WriteLimits
from synirmos.core.models import CoverageGap, CoverageStatus
from synirmos.core.ports.knowledge import ReadSessionClosedError
from synirmos.core.temporal import ReadPoint
from synirmos.storage.composition import open_graph_store, open_read_session, publish_items
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.mappings.ontology_bundle import OntologyBundleMapper
from tests.test_ontology_persistence import T1, T2
from tests.test_ontology_releases import versions


@pytest.fixture
def mapper():
    return OntologyBundleMapper()


@pytest.fixture
def store(tmp_path, mapper):
    with open_graph_store(tmp_path / "g", profile=mapper.profile, run_id="t") as store:
        yield store


def test_open_graph_store_derives_indexes_from_profile(tmp_path, mapper):
    with open_graph_store(tmp_path / "g", profile=mapper.profile, run_id="t") as store:
        store.check_ready()
        assert store._node_indexes == ("prov_run_id",)
        assert store._edge_indexes == ()


def test_publish_items_matches_the_manual_path(store, mapper):
    release, _ = versions()
    publish_items(
        store,
        mapper.project(release),
        mapper=mapper,
        run_id="t",
        capture_id=release.version,
    )
    before = len(tuple(store._db.temporal.iter_temporal_commits()))
    publish_items(
        store,
        mapper.project(release),
        mapper=mapper,
        run_id="t",
        capture_id=release.version,
    )
    assert len(tuple(store._db.temporal.iter_temporal_commits())) == before
    point = ReadPoint(valid_time=T1, info_horizon=T1)
    with open_read_session(
        store, point=point, graph_profile_fingerprint=mapper.profile.fingerprint
    ) as session:
        assert GraphOntologyContextProvider().select(reader=session.reader).release == release


def test_open_read_session_pins_and_closes(tmp_path, mapper):
    release, _ = versions()
    with open_graph_store(tmp_path / "g", profile=mapper.profile, run_id="t") as store:
        publish_items(
            store,
            mapper.project(release),
            mapper=mapper,
            run_id="t",
            capture_id=release.version,
        )
        point = ReadPoint(valid_time=T1, info_horizon=T1)
        with open_read_session(
            store,
            point=point,
            graph_profile_fingerprint=mapper.profile.fingerprint,
            through_commit=0,
        ) as session:
            with pytest.raises(ValueError, match="no approved"):
                GraphOntologyContextProvider().select(reader=session.reader)
        with pytest.raises(ReadSessionClosedError):
            _ = session.reader


def test_history_selection_replays_the_pinned_horizon(store, mapper):
    v1, v2 = versions()
    point = ReadPoint(valid_time=T2, info_horizon=T2)
    horizons = []
    for release in (v1, v2):
        publish_items(
            store,
            mapper.project(release),
            mapper=mapper,
            run_id="t",
            capture_id=release.version,
        )
        with open_read_session(
            store, point=point, graph_profile_fingerprint=mapper.profile.fingerprint
        ) as session:
            horizons.append(session.scope.snapshot.commit_horizon)
    for horizon, expected in zip(horizons, (v1, v2), strict=True):
        with open_read_session(
            store,
            point=point,
            graph_profile_fingerprint=mapper.profile.fingerprint,
            through_commit=horizon,
        ) as session:
            selected = GraphOntologyContextProvider().select(reader=session.reader)
            assert selected.release == expected
            assert selected.context.status is ResultStatus.COMPLETE


@pytest.mark.parametrize("handle_gap", [True, False])
def test_publication_handles_gaps_explicitly(store, mapper, handle_gap):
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
