"""Repository capability parity on the neutral path, not v1 API goldens."""

from itertools import chain

import pytest

from synirmos.core.graph import EntityWrite, GraphWriteBatch, RelationshipWrite, WriteLimits
from synirmos.core.models import CoverageGap, GraphSettings
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.sources.github import (
    HierarchyEdge,
    LabelAssignment,
    ProviderLabel,
    PullRequestEvidence,
)
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.batches import iter_write_batches
from synirmos.storage.mappings.repository import RepositoryMapper
from synirmos.storage.repository import (
    CHILD_OF,
    EDGE_INDEXES,
    HAS_LABEL,
    MEMBER_OF,
    MERGED_AS,
    NODE_INDEXES,
    OF_FILE,
    PARENT_COMMIT,
    TIP_OF,
)
from tests.repository_fixtures import (
    DAY_ONE,
    DAY_TWO,
    NOW,
    T0,
    commit,
    discovery,
    git_index,
    ids,
    selection,
    work_item,
    writer_policy,
)


def test_git_projection_preserves_structure_and_uses_explicit_capture_clocks():
    mapper = RepositoryMapper(ids())
    boundary = commit("b" * 40, committed_at=T0)
    tip = commit("c" * 40, parents=(boundary.sha,))
    records = list(mapper.git(git_index(selection((tip,), (boundary,))), captured_at=NOW))
    assert not any(isinstance(r, CoverageGap) for r in records)
    nodes = {r.entity_id: r for r in records if isinstance(r, EntityWrite)}
    edges = [r for r in records if isinstance(r, RelationshipWrite)]
    assert nodes[ids().commit(tip.sha)].properties.to_dict()["sha"] == tip.sha
    assert nodes[ids().commit(tip.sha)].visibility.timing.valid.start == DAY_ONE
    assert nodes[ids().commit(tip.sha)].visibility.timing.info_horizon == NOW
    assert nodes[ids().file("x.py")].visibility.timing.valid.start == T0
    assert nodes[ids().branch("main")].visibility.timing.valid.start == NOW
    assert {e.predicate_id for e in edges} == {PARENT_COMMIT, MEMBER_OF, OF_FILE, TIP_OF}
    assert all(e.source_id in nodes and e.target_id in nodes for e in edges)
    assert len({r.intent.version_key for r in records}) == len(records)
    assert records == list(mapper.git(git_index(selection((tip,), (boundary,))), captured_at=NOW))


def test_git_historical_availability_is_explicit_and_cannot_mismatch_capture():
    mapper = RepositoryMapper(ids())
    record = commit("c" * 40)
    index = git_index(selection((record,)))
    timing = RevisionTiming(
        valid=ValidInterval(start=DAY_ONE),
        observed_at=NOW,
        info_horizon=DAY_ONE,
        availability_evidence_ids=("verified:git-capture",),
    )
    writes = list(mapper.git(index, captured_at=NOW, availability={record.sha: timing}))
    assert writes[0].visibility.timing == timing
    with pytest.raises(ValueError, match="must match"):
        list(mapper.git(index, captured_at=DAY_TWO, availability={record.sha: timing}))


def test_missing_parent_snapshot_and_branch_endpoints_are_explicit_gaps():
    mapper = RepositoryMapper(ids())
    record = commit("c" * 40, parents=("z" * 40,))
    index = git_index(selection((record,)))
    index = index.model_copy(
        update={
            "snapshots": (
                *index.snapshots,
                index.snapshots[0].model_copy(
                    update={"commit_sha": "missing", "snapshot_id": "missing:snapshot"}
                ),
            ),
            "branches": (index.branches[0].model_copy(update={"tip_sha": "missing"}),),
        }
    )
    writes = list(mapper.git(index, captured_at=NOW))
    assert len([r for r in writes if isinstance(r, CoverageGap)]) == 3
    assert {r.predicate_id for r in writes if isinstance(r, RelationshipWrite)} == {
        MEMBER_OF,
        OF_FILE,
    }


def test_divergent_immutable_commits_and_label_catalogs_fail_instead_of_last_wins():
    mapper = RepositoryMapper(ids())
    record = commit("c" * 40)
    index = git_index(selection((record,), (record.model_copy(update={"message": "forged"}),)))
    with pytest.raises(ValueError, match="Conflicting immutable"):
        list(mapper.git(index, captured_at=NOW))
    with pytest.raises(ValueError, match="Conflicting label"):
        list(
            mapper.github(
                discovery(
                    provider_labels=(
                        ProviderLabel(name="bug", color="red"),
                        ProviderLabel(name="bug", color="blue"),
                    )
                )
            )
        )


def rich_discovery():
    return discovery(
        work_items=(work_item(10), work_item(11, kind="issue")),
        provider_labels=(
            ProviderLabel(name="bug", color="ff0000", description="catalog metadata"),
        ),
        label_assignments=(
            LabelAssignment(
                work_item_number=10,
                label_name="bug",
                observed_at=NOW,
                evidence_id="label:evidence",
                source_url="https://example.test/10",
            ),
        ),
        hierarchy_edges=(
            HierarchyEdge(
                parent_number=11,
                child_number=10,
                relation="sub-issue",
                in_scope=True,
                evidence_id="hierarchy:evidence",
            ),
        ),
        pull_requests=(
            PullRequestEvidence(
                number=10,
                title="Work 10",
                state="closed",
                merged=True,
                merged_at=DAY_TWO,
                merge_commit_sha="c" * 40,
                head_ref="feat",
                head_sha="h" * 40,
                base_ref="main",
                base_sha="b" * 40,
                url="https://example.test/pull/10",
            ),
        ),
    )


def test_github_label_catalog_is_not_overwritten_by_assignments_or_backdated():
    mapper = RepositoryMapper(ids())
    writes = list(mapper.github(rich_discovery(), commit_ids=(ids().commit("c" * 40),)))
    nodes = [r for r in writes if isinstance(r, EntityWrite)]
    assert len(nodes) == len({r.entity_id for r in nodes}) == 3
    label = next(r for r in nodes if r.labels == ("ProviderLabel",))
    assert label.properties.to_dict()["description"] == "catalog metadata"
    item = next(r for r in nodes if r.entity_id == ids().work_item("github", 10))
    assert item.properties.to_dict()["body"] == "Body 10"
    assert item.visibility.timing.valid.start == NOW  # current mutable fields, not created_at
    merge = next(
        r for r in writes if isinstance(r, RelationshipWrite) and r.predicate_id == MERGED_AS
    )
    assert merge.visibility.timing.valid.start == DAY_TWO
    assert merge.visibility.timing.info_horizon == NOW  # not merged_at
    assert {r.predicate_id for r in writes if isinstance(r, RelationshipWrite)} == {
        HAS_LABEL,
        CHILD_OF,
        MERGED_AS,
    }


def test_github_missing_endpoints_are_omitted_and_assignment_can_evidence_a_label():
    mapper = RepositoryMapper(ids())
    source = rich_discovery()
    source = source.model_copy(update={"work_items": (), "provider_labels": ()})
    writes = list(mapper.github(source))
    assert len([r for r in writes if isinstance(r, CoverageGap)]) == 3
    label = next(r for r in writes if isinstance(r, EntityWrite))
    assert label.labels == ("ProviderLabel",)
    assert label.evidence_ids == ("label:evidence",)
    assert not any(isinstance(r, RelationshipWrite) for r in writes)


def test_repository_round_trip_bounded_replay_reopen_and_branch_traversal(tmp_path):
    mapper = RepositoryMapper(ids())
    root = commit("b" * 40, committed_at=T0)
    tip = commit("c" * 40, parents=(root.sha,))
    index, source = git_index(selection((tip,), (root,))), rich_discovery()
    settings = GraphSettings(path=str(tmp_path / "graph"))

    def stream():
        return chain(
            mapper.git(index, captured_at=NOW),
            mapper.github(source, commit_ids=(ids().commit(tip.sha),)),
        )

    with GestaltGraphStore.create(
        settings, run_id="first", node_indexes=NODE_INDEXES, edge_indexes=EDGE_INDEXES
    ) as store:
        writer = store.writer(
            profile=mapper.profile, policy=writer_policy(mapper), limits=WriteLimits(max_records=2)
        )
        batches = list(
            iter_write_batches(
                stream(),
                context=mapper.context(run_id="first", capture_id="capture:one"),
                limits=writer.limits,
                payload_size=writer.encoded_payload_bytes,
            )
        )
        assert all(
            isinstance(b, GraphWriteBatch) and len(b.entities) + len(b.relationships) <= 2
            for b in batches
        )
        for batch in batches:
            writer.write(batch)
        count = len(tuple(store._db.temporal.iter_temporal_commits()))
        for batch in batches:
            writer.write(batch)
        assert len(tuple(store._db.temporal.iter_temporal_commits())) == count
        assert store.label_counts(("Commit", "WorkItem", "ProviderLabel")) == {
            "Commit": 2,
            "WorkItem": 2,
            "ProviderLabel": 1,
        }
        assert store.neighbors(ids().commit(tip.sha), PARENT_COMMIT) == [ids().commit(root.sha)]
        assert store.find_nodes("Commit", "sha", tip.sha)
    with GestaltGraphStore.open(
        settings, run_id="retry", node_indexes=NODE_INDEXES, edge_indexes=EDGE_INDEXES
    ) as store:
        writer = store.writer(profile=mapper.profile, policy=writer_policy(mapper))
        for batch in iter_write_batches(
            stream(),
            context=mapper.context(run_id="retry", capture_id="capture:one"),
            payload_size=writer.encoded_payload_bytes,
        ):
            writer.write(batch)
        assert len(tuple(store._db.temporal.iter_temporal_commits())) == count
        assert (
            store.current_node(ids().provider_label("github", "bug"))["description"]
            == "catalog metadata"
        )


def test_graph_settings_are_bounded_and_load_from_toml():
    from synirmos.core.config import load_config
    from tests.support import TEST_CONFIG

    assert load_config(TEST_CONFIG).graph == GraphSettings()
    assert GraphSettings().backend_options() == {"map_size": 256 * 1024 * 1024}
    assert GraphSettings(backend="pyrex").backend_options() == {}
    for updates in ({"path": " "}, {"backend": "sqlite"}, {"map_size_bytes": 1024}):
        with pytest.raises(ValueError):
            GraphSettings(**updates)
