"""Offline viewer-export checks: deterministic payload, bounds, and CLI outputs."""

import json
import runpy
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from synirmos.core.analysis import AnalysisResult, DecisionStatus, Provenance
from synirmos.core.ids import IdFactory
from synirmos.core.models import CoverageGap, CoverageStatus, TimeWindow
from synirmos.processing.labeling import (
    DeterministicLabeler,
    extract_snapshot_features,
    extract_work_item_features,
    seed_registry,
)
from synirmos.processing.repository.content import ContentExtractor
from synirmos.processing.repository.linking import infer_topical_links, resolve_textual_links
from synirmos.sources.git import (
    BranchObservation,
    CommitRecord,
    FileChangeRecord,
    GitIndex,
    GitSelection,
    TreeEntryRecord,
)
from synirmos.sources.github import (
    GitHubDiscovery,
    GitHubWorkItem,
    PullRequestEvidence,
    RevisionAvailability,
)

EXAMPLE = Path(__file__).resolve().parents[1]
VIEWER = runpy.run_path(str(EXAMPLE / "viewer.py"))

NOW = datetime(2026, 11, 30, tzinfo=UTC)
REPO_URL = "https://github.com/example/repo.git"


def commit(sha, message, parents=(), day=14):
    at = datetime(2026, 9, day, 12, tzinfo=UTC)
    return CommitRecord(
        sha=sha,
        parents=tuple(parents),
        tree_sha="t" * 40,
        message=message,
        author_name="t",
        author_email="t@example.org",
        authored_at=at,
        committer_name="t",
        committer_email="t@example.org",
        committed_at=at,
        source_url=f"https://github.com/example/repo/commit/{sha}",
        is_merge=bool(parents) and len(parents) > 1,
    )


def snapshot(commit_sha, path, oid, *, baseline=False):
    return TreeEntryRecord(
        snapshot_id=f"snap:{commit_sha[:8]}:{path}",
        commit_sha=commit_sha,
        path=path,
        object_id=oid,
        mode=0o100644,
        kind="blob",
        size=64,
        is_binary=False,
        is_lfs_pointer=False,
        content_status="inspected",
        is_baseline=baseline,
        source_url=f"https://github.com/example/repo/blob/{commit_sha}/{path}",
    )


def mini_slice():
    ids = IdFactory(REPO_URL)
    c1, c2 = "a" * 40, "b" * 40
    selection = GitSelection(
        anchor=c2,
        window=TimeWindow(
            start=datetime(2026, 9, 13, tzinfo=UTC), end=datetime(2026, 9, 15, tzinfo=UTC)
        ),
        selected_commits=(
            commit(c1, "Initial <script>alert(1)</script>"),
            commit(c2, "Add thing, see #10", parents=(c1,)),
        ),
        boundary_commits=(),
    )
    blobs = {
        "oid-readme": b"# Title\n\n## Section One\n\nBody text.\n",
        "oid-mod": b"import os\n\nVALUE = 1\n\n\ndef thing():\n    return VALUE\n",
    }
    index = GitIndex(
        selection=selection,
        snapshots=(
            snapshot(c2, "README.md", "oid-readme"),
            snapshot(c2, "pkg/mod.py", "oid-mod"),
        ),
        changes=(
            FileChangeRecord(
                change_id="change:c1:README.md",
                commit_sha=c1,
                parent_sha=None,
                comparison="root-empty-tree",
                path="README.md",
                status="added",
                source_url="https://example.invalid/c1",
            ),
            FileChangeRecord(
                change_id="change:c1:pkg/mod.py",
                commit_sha=c1,
                parent_sha=None,
                comparison="root-empty-tree",
                path="pkg/mod.py",
                status="added",
                source_url="https://example.invalid/c1",
            ),
            FileChangeRecord(
                change_id="change:c2:pkg/mod.py",
                commit_sha=c2,
                parent_sha=c1,
                comparison="first-parent",
                path="pkg/mod.py",
                status="modified",
                source_url="https://example.invalid/c2",
            ),
        ),
        branches=(
            BranchObservation(name="main", ref="refs/heads/main", tip_sha=c2, contains_anchor=True),
        ),
    )
    content = ContentExtractor(blobs.get, ids).extract(index)
    work_item = GitHubWorkItem(
        number=10,
        kind="pull_request",
        title="Example PR",
        state="merged",
        body="Body text",
        author="t",
        created_at=datetime(2026, 9, 14, 10, tzinfo=UTC),
        updated_at=datetime(2026, 9, 14, 11, tzinfo=UTC),
        closed_at=datetime(2026, 9, 14, 11, tzinfo=UTC),
        url="https://github.com/example/repo/pull/10",
        revisions=RevisionAvailability(work_item_number=10),
        observed_at=NOW,
        source_hash="s" * 16,
    )
    pull = PullRequestEvidence(
        number=10,
        title="Example PR",
        state="merged",
        merged=True,
        merged_at=datetime(2026, 9, 14, 11, tzinfo=UTC),
        merge_commit_sha=c2,
        head_sha="c" * 40,
        base_sha="d" * 40,
        url="https://github.com/example/repo/pull/10",
    )
    discovery = GitHubDiscovery(
        repository="example/repo",
        observed_at=NOW,
        offline=True,
        work_items=(work_item,),
        pull_requests=(pull,),
    )
    texts = [
        (ids.commit(c2), "Add thing, see #10", f"commit:{c2}", "https://example.invalid/c"),
        (ids.commit(c2), "names pkg/mod.py", f"commit:{c2}", "https://example.invalid/c"),
    ]
    text_report = resolve_textual_links(
        texts,
        ids=ids,
        items={10: ids.work_item("github", 10)},
        commits={c1, c2},
        files={"README.md", "pkg/mod.py"},
        repository="example/repo",
        run_id="viewer-test",
        horizon=NOW,
    )
    workflow = extract_work_item_features(item=work_item, subject_id="workitem:github:10")
    labeler = DeterministicLabeler()
    registry = seed_registry(at=NOW)
    file_assignments = {}
    for snap in content.snapshots:
        features = extract_snapshot_features(
            snap, content.content_for(snap.snapshot_id), subject_id=snap.snapshot_id
        )
        file_assignments[snap.snapshot_id] = [
            labeler.assign(
                features, registry, subject_id=snap.snapshot_id, run_id="t", info_horizon=NOW
            )
        ]
    item_assignments = {
        "workitem:github:10": [
            labeler.assign(
                workflow, registry, subject_id=workflow.subject_id, run_id="t", info_horizon=NOW
            )
        ]
    }
    topic_report = infer_topical_links(
        item_assignments, file_assignments, ids=ids, run_id="t", horizon=NOW
    )
    assignments = [
        a
        for mapping in (item_assignments, file_assignments)
        for group in mapping.values()
        for a in group
    ]
    topic_result = AnalysisResult.create(
        subject_id="workitem:github:10",
        kind="topic",
        status=DecisionStatus.ACCEPTED,
        value={"topic_id": "topic:test-topic"},
        provenance=Provenance(
            method="test-labeler", method_version="1", run_id="t", info_horizon=NOW
        ),
    )
    from synirmos.processing.labeling import TopicAssignment

    assignments.append(
        TopicAssignment(
            subject_id="workitem:github:10",
            kind="derived",
            action="reuse",
            topic_id="topic:test-topic",
            topic_name="Test Topic",
            confidence=0.9,
            rationale="synthetic topic",
            matched_terms=("test",),
            registry_version=1,
            result=topic_result,
        )
    )
    topic_names = {a.topic_id: a.topic_name or a.topic_id for a in assignments if a.topic_id}

    class Data:
        pass

    data = Data()
    data.ids = ids
    data.index = index
    data.discovery = discovery
    data.content = content
    data.links = (*text_report.links, *topic_report.links)
    data.assignments = tuple(assignments)
    data.known_items = {10: ids.work_item("github", 10)}
    data.topic_names = topic_names
    data.gaps = (
        CoverageGap(
            code="viewer-test-gap",
            status=CoverageStatus.PARTIAL,
            message="test",
            source="test",
            source_ids=(),
        ),
    )

    class Config:
        class repository:
            full_name = "example/repo"
            url = REPO_URL
            anchor = c2

            class window:
                start = datetime(2026, 9, 13, tzinfo=UTC)
                end = datetime(2026, 9, 15, tzinfo=UTC)

    data.config = Config()
    return data, NOW


def test_viewer_payload_is_deterministic_and_resolves_aliases():
    data, horizon = mini_slice()
    build = VIEWER["build_viewer_payload"]
    first = build(data, run_id="viewer-test", horizon=horizon)
    second = build(data, run_id="viewer-test", horizon=horizon)
    assert first == second
    assert first["format"] == "repository-viewer-v1"
    kinds = {node["id"]: node["kind"] for node in first["nodes"]}
    assert {
        "Repository",
        "Branch",
        "Commit",
        "WorkItem",
        "File",
        "Section",
        "Symbol",
        "Module",
        "Topic",
        "Diff",
        "Folder",
    } <= set(kinds.values())
    assert "snapshot" not in kinds.values()
    assert all(node.get("t") is None or 0.0 <= node["t"] <= 1.0 for node in first["nodes"])
    assert any(edge["relation"] == "TOUCHES" and edge["hierarchical"] for edge in first["edges"])
    assert any(edge["relation"] == "CHANGES" and edge["hierarchical"] for edge in first["edges"])
    assert any(
        edge["relation"] == "ABOUT" and edge.get("alias_of") == "workitem:github:10"
        for edge in first["edges"]
    )
    assert any(
        edge["relation"] == "MENTIONS" and edge["target"].startswith("workitem:")
        for edge in first["edges"]
    )
    assert any(edge["relation"] == "HAS_SECTION" for edge in first["edges"])
    assert any(edge["relation"] == "HAS_SYMBOL" for edge in first["edges"])
    assert any(edge["relation"] == "IMPORTS" for edge in first["edges"])
    canonical = next(n for n in first["nodes"] if n["kind"] == "WorkItem")
    assert canonical["label"].startswith("#10")
    assert any(
        edge["relation"] == "ABOUT"
        and edge["source"] == canonical["id"]
        and edge["target"] == "topic:test-topic"
        and edge.get("alias_of") == "workitem:github:10"
        for edge in first["edges"]
    )
    assert first["meta"]["gaps"] == ["viewer-test-gap"]


def test_viewer_payload_bounds_report_omissions():
    data, horizon = mini_slice()
    payload = VIEWER["build_viewer_payload"](
        data, run_id="viewer-test", horizon=horizon, max_nodes=6, max_edges=4
    )
    assert len(payload["nodes"]) <= 6
    assert len(payload["edges"]) <= 4
    assert payload["meta"]["omitted"]
    assert all(
        edge["source"] in {n["id"] for n in payload["nodes"]}
        and edge["target"] in {n["id"] for n in payload["nodes"]}
        for edge in payload["edges"]
    )


def test_viewer_html_is_self_contained_and_escaped():
    data, horizon = mini_slice()
    payload = VIEWER["build_viewer_payload"](data, run_id="viewer-test", horizon=horizon)
    html = VIEWER["render_viewer_html"](payload)
    assert '<script src="https://cdn.jsdelivr.net/npm/d3@7"></script>' in html
    assert "D3 failed to load (offline?)" in html
    assert "forceSimulation" in html and "time spread" in html
    assert "</script>alert(1)" not in html
    assert "<script>alert(1)<\\/script>" in html
    assert "Add thing, see #10" in html
    assert "viewer-test-gap" in html


def test_viewer_cli_writes_outputs_offline(tmp_path):
    pytest.importorskip("pygit2")
    import pygit2

    checkout = tmp_path / "repo"
    repo = pygit2.init_repository(str(checkout))
    repo.config["user.name"] = "t"
    repo.config["user.email"] = "t@example.org"
    (checkout / "README.md").write_text("# Title\n\n## Section One\n\nBody.\n", encoding="utf-8")
    pkg = checkout / "pkg"
    pkg.mkdir()
    (pkg / "mod.py").write_text(
        "import os\n\n\ndef thing():\n    return os.name\n", encoding="utf-8"
    )
    repo.index.add_all()
    repo.index.write()
    tree = repo.index.write_tree()
    when = datetime(2026, 9, 14, 12, tzinfo=UTC)
    sig = pygit2.Signature("t", "t@example.org", int(when.timestamp()), 0)
    sha = str(repo.create_commit("HEAD", sig, sig, "Add thing, see #10", tree, []))

    config_text = (EXAMPLE / "config.toml").read_text(encoding="utf-8")
    anchor_line = next(line for line in config_text.splitlines() if line.startswith("anchor = "))
    config_text = config_text.replace(anchor_line, f'anchor = "{sha}"')
    config_path = tmp_path / "config.toml"
    config_path.write_text(config_text, encoding="utf-8")

    output = tmp_path / "viewer-out"
    completed = subprocess.run(
        [
            sys.executable,
            str(EXAMPLE / "build_viewer.py"),
            "--checkout",
            str(checkout),
            "--cache",
            str(EXAMPLE / "tests" / "data"),
            "--config",
            str(config_path),
            "--output",
            str(output),
        ],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads((output / "viewer.json").read_text(encoding="utf-8"))
    assert payload["format"] == "repository-viewer-v1"
    assert any(node["kind"] == "Symbol" for node in payload["nodes"])
    assert any(node["kind"] == "Section" for node in payload["nodes"])
    assert any(node["kind"] == "Diff" for node in payload["nodes"])
    assert any(node["kind"] == "Folder" for node in payload["nodes"])
    assert any(node["kind"] == "Module" for node in payload["nodes"])
    assert any(
        edge["relation"] == "MENTIONS" and edge["target"].startswith("workitem:")
        for edge in payload["edges"]
    )
    html = (output / "viewer.html").read_text(encoding="utf-8")
    assert "Temporal repository graph" in html
