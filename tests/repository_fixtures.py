"""Synthetic captured repository records shared by neutral mapping tests."""

from datetime import UTC, datetime

from synirmos.core.contracts import json_fingerprint
from synirmos.core.ids import IdFactory
from synirmos.core.models import TimeWindow
from synirmos.sources.git import (
    BranchObservation,
    CommitRecord,
    GitIndex,
    GitSelection,
    TreeEntryRecord,
)
from synirmos.sources.github import GitHubDiscovery, GitHubWorkItem, RevisionAvailability
from synirmos.storage.write_policy import WritePolicy

NOW = datetime(2026, 9, 20, 12, tzinfo=UTC)
T0 = datetime(2026, 9, 14, 9, tzinfo=UTC)
DAY_ONE = datetime(2026, 9, 14, 10, tzinfo=UTC)
DAY_TWO = datetime(2026, 9, 14, 11, tzinfo=UTC)
REPOSITORY_URL = "https://github.com/mylonasc/tf_gnns"
WINDOW = TimeWindow(start=datetime(2026, 9, 13, tzinfo=UTC), end=datetime(2026, 9, 15, tzinfo=UTC))


def ids():
    return IdFactory(REPOSITORY_URL)


def commit(sha, *, parents=(), committed_at=DAY_ONE):
    return CommitRecord(
        sha=sha,
        parents=parents,
        tree_sha="t" * 40,
        message=f"commit {sha[:8]}",
        author_name="Author",
        author_email="author@example.test",
        authored_at=committed_at,
        committer_name="Committer",
        committer_email="committer@example.test",
        committed_at=committed_at,
        source_url=f"{REPOSITORY_URL}/commit/{sha}",
        is_merge=len(parents) > 1,
    )


def selection(selected, boundary=()):
    return GitSelection(
        anchor="a" * 40, window=WINDOW, selected_commits=selected, boundary_commits=boundary
    )


def git_index(selection_):
    return GitIndex(
        selection=selection_,
        snapshots=tuple(
            TreeEntryRecord(
                snapshot_id=f"snap:{r.sha[:8]}:x.py",
                commit_sha=r.sha,
                path="x.py",
                object_id="o" * 40,
                mode=0o100644,
                kind="blob",
                size=10,
                is_binary=False,
                is_lfs_pointer=False,
                content_status="inspected",
                is_baseline=r in selection_.boundary_commits,
                source_url=f"{REPOSITORY_URL}/blob/{r.sha}/x.py",
            )
            for r in (*selection_.selected_commits, *selection_.boundary_commits)
        ),
        branches=(
            BranchObservation(
                name="main",
                ref="refs/heads/main",
                tip_sha=selection_.selected_commits[-1].sha,
                contains_anchor=True,
            ),
        ),
    )


def work_item(number, **updates):
    return GitHubWorkItem(
        **(
            dict(
                number=number,
                kind="pull_request",
                title=f"Work {number}",
                state="closed",
                state_reason=None,
                body=f"Body {number}",
                author="mylonasc",
                created_at=DAY_ONE,
                updated_at=DAY_TWO,
                closed_at=DAY_TWO,
                url=f"{REPOSITORY_URL}/issues/{number}",
                labels=(),
                comments=(),
                timeline=(),
                revisions=RevisionAvailability(work_item_number=number),
                observed_at=NOW,
                source_hash="0" * 64,
            )
            | updates
        )
    )


def discovery(**updates):
    return GitHubDiscovery(
        **(
            dict(
                repository="mylonasc/tf_gnns",
                observed_at=NOW,
                offline=True,
                work_items=(),
                pull_requests=(),
                provider_labels=(),
                label_assignments=(),
                hierarchy_edges=(),
                absences=(),
                gaps=(),
                fetches=(),
                counters={},
                truncated=False,
            )
            | updates
        )
    )


def writer_policy(mapper):
    return WritePolicy(
        principal_id="fixture:application",
        authorization_fingerprint=json_fingerprint("fixture:policy"),
        source_instances=tuple(mapper.source_instance(s) for s in ("git", "github", "linking")),
        collection_ids=(mapper.collection_id,),
        approvals=(mapper.approval,),
    )
