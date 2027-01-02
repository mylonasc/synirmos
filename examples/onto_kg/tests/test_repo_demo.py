"""Offline acceptance for the Git-to-agent repo demo; no remote or models required."""

import sys
from pathlib import Path

import pygit2
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from examples.onto_kg.repo_demo import (  # noqa: E402
    _stderr_progress,
    build,
    read_lines,
    related,
    search,
)
from synirmos import KnowledgeBase, ProgressUpdate  # noqa: E402

pytest.importorskip("lancedb")

URL = "https://github.com/example/widgets"
MODULE = "widgets/models.py"
DOCS = "docs/api.rst"
ORIGINAL = b'\xef\xbb\xbf# caf\xc3\xa9\r\nraised_if_imported = __import__("no_such_module")\r\n\r\nclass LegacyWidget:\r\n    value = "oldbodyuniqueterm"\r\n'
DOC_SOURCE = b"Widget family\r\n=============\r\n\r\n.. automodule:: widgets.models\r\n"


def _repo(tmp_path):
    repo = pygit2.init_repository(str(tmp_path / "repo"))
    repo.set_head("refs/heads/main")
    signature = pygit2.Signature("Fixture", "fixture@example.test", time=1_700_000_000)

    def commit(files, parents=(), ref="HEAD"):
        index = pygit2.Index()
        for path, body in files.items():
            index.add(pygit2.IndexEntry(path, repo.create_blob(body), pygit2.enums.FileMode.BLOB))
        return repo.create_commit(
            ref, signature, signature, "fixture", index.write_tree(repo), list(parents)
        )

    unchanged = {DOCS: DOC_SOURCE, "README.md": b"# Widget quickstart\n\nsharedtutorialterm\n"}
    first = commit(
        {**unchanged, MODULE: ORIGINAL, "widgets/removed.py": b"class DeletedWidget: pass\n"}
    )
    newest = commit(
        {**unchanged, MODULE: b'class NewWidget:\n    value = "newbodyuniqueterm"\n'}, (first,)
    )
    branch = commit(
        {**unchanged, MODULE: b"class BranchWidget: pass\n"}, (first,), "refs/heads/other"
    )
    # Leave tracked paths absent, except for a phantom dirty file with content different from Git.
    workdir = Path(repo.workdir)
    (workdir / "widgets").mkdir()
    (workdir / MODULE).write_text("class WorkingTreeOnly: pass\n", encoding="utf-8")
    return workdir, str(first), str(newest), str(branch)


def test_repo_context_joins_rst_to_code_and_cites_original_bytes(tmp_path):
    repo, old, _, _ = _repo(tmp_path)
    workspace = tmp_path / "old"
    summary = build(repo, workspace, ref=old, url=URL)
    assert summary["counts"]["python"] == 2
    assert summary["gaps"] == {}

    docs = search(workspace, "Widget family", kind="docs", path=DOCS)
    section = next(e["id"] for e in docs["entities"] if e["name"] == "Widget family")
    graph = related(workspace, section, hops=2, predicates=("DOCUMENTS", "DEFINES"))
    assert any(e["name"] == "LegacyWidget" for e in graph["entities"])
    documents = next(r for r in graph["relations"] if r["predicate"] == "DOCUMENTS")
    directive = next(c for c in graph["citations"] if c["evidence_id"] in documents["citation_ids"])
    assert directive["source"]["path"] == DOCS
    assert directive["source"]["start_line"] == directive["source"]["end_line"] == 4
    assert directive["source"]["url"] == f"{URL}/blob/{old}/{DOCS}#L4-L4"

    code = search(workspace, "oldbodyuniqueterm", kind="code", path=MODULE)
    passage = next(p for p in code["passages"] if "oldbodyuniqueterm" in p["text"])
    assert passage["metadata"]["kind"] == "code-body"
    assert passage["metadata"]["ordinal"] == 0
    assert any(c.get("source", {}).get("path") == MODULE for c in code["citations"])
    assert read_lines(workspace, MODULE, 4, 5)["text"] == ORIGINAL.decode().split("\r\n", 3)[3]


def test_demo_does_not_mix_git_refs_or_current_worktree(tmp_path):
    repo, old, newest, branch = _repo(tmp_path)
    for ref, sha, name in (
        (old, old, "LegacyWidget"),
        ("HEAD", newest, "NewWidget"),
        ("other", branch, "BranchWidget"),
    ):
        workspace = tmp_path / name
        assert build(repo, workspace, ref=ref, url=URL)["commit"] == sha
        result = search(workspace, name, kind="code", path=MODULE)
        assert any(e["name"] == name for e in result["entities"])
        for other in {"LegacyWidget", "NewWidget", "BranchWidget", "WorkingTreeOnly"} - {name}:
            assert not search(workspace, other, kind="code", path=MODULE)["entities"]
        assert search(workspace, "sharedtutorialterm", kind="docs")["passages"]
    with pytest.raises(ValueError, match="Path is not among"):
        read_lines(tmp_path / "NewWidget", "widgets/removed.py", 1, 1)
    with pytest.raises(FileExistsError):
        build(repo, tmp_path / "LegacyWidget", ref="HEAD", url=URL)


def test_failed_build_is_not_a_ready_snapshot(tmp_path, monkeypatch):
    repo, _, _, _ = _repo(tmp_path)
    workspace = tmp_path / "incomplete"

    def fail(*args, **kwargs):
        raise ValueError("index build failed")

    monkeypatch.setattr(KnowledgeBase, "sync_index", fail)
    with pytest.raises(ValueError, match="index build failed"):
        build(repo, workspace, url=URL)
    with pytest.raises(ValueError, match="Not a ready snapshot"):
        search(workspace, "NewWidget")


def test_repo_build_reports_structured_progress(tmp_path, capsys):
    repo, old, _, _ = _repo(tmp_path)
    workspace = tmp_path / "progress"
    events: list[ProgressUpdate] = []

    def _on_progress(update: ProgressUpdate) -> None:
        events.append(update)
        _stderr_progress(update)

    summary = build(repo, workspace, ref=old, url=URL, on_progress=_on_progress)
    assert summary["counts"]["python"] == 2
    ingest_done = [e for e in events if e.operation == "ingest" and e.phase == "completed"]
    assert {e.source_key for e in ingest_done} == {MODULE, "widgets/removed.py", DOCS, "README.md"}
    sync_phases = [e.phase for e in events if e.operation == "sync_index"]
    assert sync_phases[0] == "started"
    assert sync_phases[-1] == "completed"
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "ingest:completed" in captured.err
    assert "sync_index:completed" in captured.err
