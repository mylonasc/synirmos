"""End-to-end checks of the snapshot builder, read layer, and HTTP boundary."""

import json
import re
import sys
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from typing import NamedTuple
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest

from apps.repo_graph_explorer import queries
from apps.repo_graph_explorer.__main__ import main
from apps.repo_graph_explorer.build import build
from apps.repo_graph_explorer.queries import SnapshotSession
from apps.repo_graph_explorer.server import make_server
from apps.repo_graph_explorer.tests.fixture_repo import make_repo

pytest.importorskip("lancedb")


class Fixture(NamedTuple):
    workspace: Path
    repo: Path
    events: list


@pytest.fixture(scope="module")
def snapshot(tmp_path_factory) -> Fixture:
    """One pinned snapshot of a two-commit fixture repo, shared by every test."""
    root = tmp_path_factory.mktemp("explorer")
    repo = make_repo(root / "demo")
    workspace = root / "ws"
    events: list = []
    manifest = build(str(repo), workspace, commits=5, progress=events.append)
    assert manifest["index_ready"], manifest.get("gaps")
    return Fixture(workspace, repo, events)


def test_snapshot_census_and_vocabulary(snapshot: Fixture):
    manifest = json.loads((snapshot.workspace / "snapshot.json").read_text(encoding="utf-8"))
    assert manifest["kind"] == "git"
    assert manifest["counts"]["listed"] == 3
    labels = {item["label"] for item in manifest["graph_summary"]["labels"]}
    assert {"Folder", "File", "FileVersion", "Class", "Method", "Commit", "Change"} <= labels
    session = SnapshotSession(snapshot.workspace)
    try:
        schema = queries.schema(session)
        defined = {term["name"]: term["definition"] for term in schema["labels"]}
        assert defined["FileVersion"], "vocabulary terms carry tooltips"
        rows = (
            session.kb()
            .cypher("MATCH (c:Class)-[:DEFINES]->(m:Method) RETURN c.name AS cls, m.name AS method")
            .records
        )
        assert rows == [{"cls": "Engine", "method": "run"}]
    finally:
        session.close()


def test_every_example_query_executes(snapshot: Fixture):
    session = SnapshotSession(snapshot.workspace)
    try:
        for example in queries.EXAMPLES:
            result = queries.run_cypher(session, example["query"], example.get("params"))
            if result["record_count"]:
                assert result["graph"]["nodes"], example["title"]
            if example["title"] in {"Folder tree", "Classes and their methods", "Who imports what"}:
                assert result["graph"]["edges"], example["title"]
        proven = queries.run_cypher(
            session,
            "MATCH (v:FileVersion)-[r:OF_FILE]->(f:File) "
            "RETURN id(f) AS node_id, labels(f) AS node_labels, f.path AS name, "
            "id(v) AS src_id, type(r) AS predicate, id(f) AS dst_id",
        )
        assert proven["graph"]["nodes"] and proven["graph"]["edges"], (
            "projection draws nodes and edges"
        )
    finally:
        session.close()


def test_http_routes_graph_search_cypher_and_source(snapshot: Fixture, tmp_path: Path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<h1>Repo Graph Explorer</h1>", encoding="utf-8")
    with make_server(snapshot.workspace, port=0, dist=dist) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def get(route, **params):
            with urlopen(
                f"http://127.0.0.1:{server.server_port}{route}?{urlencode(params)}", timeout=20
            ) as response:
                assert response.headers["X-Content-Type-Options"] == "nosniff"
                if route == "/":
                    return response.read().decode()
                return json.load(response)

        def post(route, payload):
            request = Request(
                f"http://127.0.0.1:{server.server_port}{route}",
                data=json.dumps(payload).encode(),
                headers={"content-type": "application/json"},
            )
            with urlopen(request, timeout=20) as response:
                return json.load(response)

        try:
            assert "Repo Graph Explorer" in get("/")
            summary = get("/api/summary")
            assert summary["graph"]["nodes"] > 0 and summary["index_ready"]
            assert re.fullmatch(r"[0-9a-f]{64}", summary["snapshot_id"])
            assert summary["snapshot_id"] == SnapshotSession(snapshot.workspace).snapshot_id
            schema = get("/api/schema")
            assert any(t["definition"] for t in schema["labels"])
            terms = {term["name"]: term for term in schema["predicates"]}
            assert terms["DEFINES"]["ranges"] == ["CodeSymbol"]
            assert {"Class", "Method"} <= set(terms["DEFINES"]["compatible"]["ranges"])
            assert "File" not in terms["DEFINES"]["compatible"]["ranges"]
            assert terms["IMPORTS"]["compatible"]["ranges"] == ["ImportReference"]
            assert "compatible" not in terms["PART_OF"]
            examples = get("/api/examples")
            assert len(examples["examples"]) >= 8 and examples["help"]["safety"]

            search = get("/api/search", q="engine pipeline", top_k=5)
            assert search["mode"] == "hybrid" and search["entities"]
            hits = {(entity["name"], tuple(entity["labels"])) for entity in search["entities"]}
            assert ("Engine", ("Class",)) in hits
            located = [
                citation["source"] for citation in search["citations"] if citation.get("source")
            ]
            assert located, "hybrid hits carry pinned source spans"
            assert located[0]["path"] in {
                "src/pkg/core.py",
                "docs/README.md",
                "src/pkg/__init__.py",
            }

            browse = get("/api/subgraph", label="File", limit=10)
            assert browse["nodes"] and browse["page"]["total_matched_nodes"] == 3
            seed = browse["nodes"][0]["id"]
            neighborhood = get("/api/subgraph", seed=seed, hops=1, fanout=10)
            assert neighborhood["edges"], "seed expansion produces edges"
            node = get("/api/node", id=seed)
            assert "File" in node["labels"] and node["properties"]["path"]

            engine = get("/api/search", q="engine pipeline")["entities"]
            anchor = next(item["id"] for item in engine if item["labels"] == ["Class"])
            direct = get("/api/neighborhood", id=anchor)
            assert direct["nodes"][0]["id"] == anchor
            directions = {"out" if e["source_id"] == anchor else "in" for e in direct["edges"]}
            assert directions == {"in", "out"}
            visited = []
            options = {"id": anchor, "limit": 1}
            while True:
                page = get("/api/neighborhood", **options)
                assert page["nodes"][0]["id"] == anchor
                assert len(page["edges"]) == 1
                edge_id = page["edges"][0]["id"]
                assert edge_id not in visited
                visited.append(edge_id)
                if cursor := page["page"]["next_cursor"]:
                    options["cursor"] = cursor
                else:
                    break
            assert set(visited) == {edge["id"] for edge in direct["edges"]}
            methods = get(
                "/api/neighborhood", id=anchor, label="Method", direction="out", predicate="DEFINES"
            )
            assert [n["name"] for n in methods["nodes"]] == ["Engine", "run"]
            assert not get("/api/neighborhood", id=anchor, label="Method", direction="in")["edges"]

            projection = post(
                "/api/cypher",
                {
                    "query": "MATCH (c:Class)-[r]->(m) "
                    "RETURN id(c) AS src_id, type(r) AS predicate, id(m) AS dst_id"
                },
            )
            assert projection["graph"]["edges"], "src/predicate/dst columns draw edges"
            try:
                post("/api/cypher", {"query": "CREATE (n:Forbidden)"})
                raise AssertionError("write clause must be rejected")
            except Exception as exc:  # urllib raises HTTPError for the guarded 400
                assert "400" in str(exc)

            source = get("/api/source", path="src/pkg/core.py", start=4, end=6)
            assert "class Engine" in source["text"]
            preview = get("/api/source", path="src/pkg/core.py", start=4, end=43, preview=1)
            assert preview["end_line"] == 9 and "return value + 1" in preview["text"]
            try:
                get("/api/source", path="src/pkg/core.py", start=0, end=6)
                raise AssertionError("bad line range must be rejected")
            except Exception as exc:
                assert "400" in str(exc)
        finally:
            server.shutdown()


def test_build_progress_events_are_ordered_and_counted(snapshot: Fixture):
    phases = [event["phase"] for event in snapshot.events]
    for phase in ("acquire", "listing", "listed", "tree", "files", "commits", "index", "ready"):
        assert phase in phases, phases
    assert (
        phases.index("acquire")
        < phases.index("listed")
        < phases.index("tree")
        < phases.index("files")
        < phases.index("index")
        < phases.index("ready")
    )
    file_events = [event for event in snapshot.events if event["phase"] == "file"]
    assert file_events and all(event["total"] == 3 for event in file_events)
    assert file_events[-1]["done"] == 3 and file_events[-1]["detail"].startswith(("docs", "src"))
    commit_events = [event for event in snapshot.events if event["phase"] == "commit"]
    assert commit_events, "git history ingests report each commit"
    assert re.search(
        r"^[0-9a-f]{8} (docs: setup|initial) \(\d+ changes\)", commit_events[-1]["detail"]
    )


def test_index_free_http_search_applies_scope_and_reads_pinned_bytes(tmp_path: Path):
    repo = make_repo(tmp_path / "fixture")
    workspace = tmp_path / "no-index"
    assert main([str(repo), "--workspace", str(workspace), "--no-index", "--build-only"]) == 0
    assert not (workspace / "kb" / "index").exists()
    with make_server(workspace, port=0) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def get(route, **params):
            with urlopen(
                f"http://127.0.0.1:{server.server_port}{route}?{urlencode(params)}", timeout=20
            ) as response:
                return json.load(response)

        try:
            summary = get("/api/summary")
            assert not summary["index_ready"] and summary["embeddings"] is None
            scoped = get(
                "/api/search",
                q="pipeline",
                label="Class",
                path_prefix="src/pkg/",
                source_kind="code",
                top_k=1,
            )
            assert scoped["mode"] == "cypher-contains" and not scoped["entities"]
            (passage,) = scoped["passages"]
            owner = get("/api/node", id=passage["owner_id"])
            assert owner["properties"]["name"] == "Engine"
            (citation,) = scoped["citations"]
            assert passage["citation_ids"] == [citation["evidence_id"]]
            location = citation["source"]
            assert (location["path"], location["start_line"], location["end_line"]) == (
                "src/pkg/core.py",
                5,
                5,
            )
            source = get("/api/source", path=location["path"], start=5, end=5)
            assert source["commit"] == summary["commit"]
            assert source["text"] == '    """Runs the pipeline."""\n'
            for filters in [{"source_kind": "docs"}, {"path_prefix": "docs/"}, {"label": "Folder"}]:
                assert get("/api/search", q="pipeline", **filters)["status"] == "empty"
            broad = get("/api/search", q="pipeline")
            assert len(broad["passages"]) == 1
            literal = get("/api/search", q="core", label="File", source_kind="code")
            assert [entity["name"] for entity in literal["entities"]] == ["src/pkg/core.py"]
            assert len(get("/api/search", q=".py", label="File")["entities"]) == 2
            assert len(get("/api/search", q=".py", label="File", top_k=1)["entities"]) == 1
        finally:
            server.shutdown()
            server.session.close()
    assert not (workspace / "kb" / "index").exists(), "fallback must not repair or build an index"


def test_cli_prints_progress_logs(snapshot: Fixture, tmp_path: Path, capsys):
    out_ws = tmp_path / "cli-ws"
    assert main([str(snapshot.repo), "--workspace", str(out_ws), "--build-only"]) == 0
    printed = capsys.readouterr().out
    assert re.search(r"\[\s*\d+\.\ds\] acquire", printed)
    assert "files 3/3: parsed 3 files" in printed
    assert re.search(r"commit 2/2: [0-9a-f]{8} docs: setup \(\d+ changes\)", printed)
    assert "hybrid index ready" in printed
    assert "src/pkg/core.py (+5 entities" in printed or "src/pkg/core.py (+" in printed

    quiet_ws = tmp_path / "cli-ws-quiet"
    assert main([str(snapshot.repo), "--workspace", str(quiet_ws), "--quiet", "--build-only"]) == 0
    printed = capsys.readouterr().out
    assert "parsed 3 files" in printed
    assert "src/pkg/core.py (+" not in printed, "quiet suppresses per-file lines"


def test_cli_reuses_completed_snapshot(snapshot: Fixture, capsys):
    assert (
        main(
            [
                str(snapshot.workspace),
                "--workspace",
                str(snapshot.workspace),
                "--reuse",
                "--build-only",
            ]
        )
        == 0
    )
    printed = capsys.readouterr().out
    assert "reusing completed snapshot" in printed
    assert "hybrid index ready" in printed


# ------------------------------------------------------------------ LMDB map sizing
def _fake_env(map_size: int):
    class FakeEnv:
        def __init__(self) -> None:
            self.map_size = map_size
            self.grew_to: list[int] = []

        def info(self) -> dict:
            return {"map_size": self.map_size}

        def set_mapsize(self, size: int) -> None:
            self.grew_to.append(size)
            self.map_size = size

    return FakeEnv()


def _fake_kb(env) -> object:
    return SimpleNamespace(
        graph=SimpleNamespace(_db=SimpleNamespace(store=SimpleNamespace(env=env)))
    )


def test_map_growth_pauses_for_approval_then_retries(tmp_path):
    import lmdb

    from apps.repo_graph_explorer.build import _ingest_with_growth

    env = _fake_env(16 * 1024**2)
    events: list = []
    asked: list = []
    attempts = {"n": 0}

    def do_ingest():
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise lmdb.MapFullError("mdb_put: MDB_MAP_FULL")
        return "ok"

    def approver(current: int, proposed: int) -> bool:
        asked.append((current, proposed))
        return True

    assert _ingest_with_growth(_fake_kb(env), events.append, do_ingest, approver) == "ok"
    assert attempts["n"] == 2, "the same ingest is re-run after the approved growth"
    assert asked == [(16 * 1024**2, 32 * 1024**2)]
    assert env.grew_to == [32 * 1024**2]
    assert [event["phase"] for event in events] == ["lmdb"]


def test_map_growth_denied_or_capped_fails_closed():
    import lmdb

    from apps.repo_graph_explorer.build import (
        MAX_GRAPH_MAP_BYTES,
        GraphCapacityError,
        _ingest_with_growth,
    )

    def always_full():
        raise lmdb.MapFullError("mdb_put: MDB_MAP_FULL")

    env = _fake_env(16 * 1024**2)
    with pytest.raises(GraphCapacityError, match="growth was not approved"):
        _ingest_with_growth(_fake_kb(env), None, always_full, lambda current, proposed: False)
    assert env.grew_to == [], "denied growth must not touch the environment"

    at_ceiling = _fake_env(MAX_GRAPH_MAP_BYTES)
    asked: list = []
    with pytest.raises(GraphCapacityError, match="growth ceiling"):
        _ingest_with_growth(
            _fake_kb(at_ceiling),
            None,
            always_full,
            lambda current, proposed: asked.append((current, proposed)) or True,
        )
    assert asked == [], "the ceiling is checked before asking the approver"


def test_ask_approver_prompts_interactively_and_defaults_when_headless(monkeypatch, capsys):
    from apps.repo_graph_explorer.__main__ import _make_approver

    class _Stdin:
        def __init__(self, tty: bool) -> None:
            self._tty = tty

        def isatty(self) -> bool:
            return self._tty

    ask = _make_approver("ask")
    monkeypatch.setattr(sys, "stdin", _Stdin(True))
    monkeypatch.setattr("builtins.input", lambda _prompt="": "n")
    assert ask(8 * 1024**3, 16 * 1024**3) is False, "the user can refuse growth"
    monkeypatch.setattr("builtins.input", lambda _prompt="": "")
    assert ask(8 * 1024**3, 16 * 1024**3) is True, "bare Enter accepts the default"
    monkeypatch.setattr(sys, "stdin", _Stdin(False))
    assert ask(8 * 1024**3, 16 * 1024**3) is True, "headless runs fall back to growing"
    printed = capsys.readouterr().out
    assert "full at 8.0 GiB" in printed and "16.0 GiB" in printed


def test_cli_graph_map_size_persists_and_reader_reopens_it(snapshot: Fixture, tmp_path: Path):
    out_ws = tmp_path / "cli-ws-size"
    argv = [
        str(snapshot.repo),
        "--workspace",
        str(out_ws),
        "--graph-map-size",
        "64M",
        "--map-growth",
        "yes",
        "--build-only",
    ]
    assert main(argv) == 0
    manifest = json.loads((out_ws / "snapshot.json").read_text(encoding="utf-8"))
    assert manifest["graph_map_size_bytes"] == 64 * 1024**2
    session = SnapshotSession(out_ws)
    try:
        env = session.kb().graph._db.store.env
        assert env.info()["map_size"] == 64 * 1024**2, "readers reopen with the built size"
    finally:
        session.close()


def test_cli_grows_map_mid_build_after_approval(tmp_path: Path, capsys):
    repo = tmp_path / "big-repo"
    (repo / "src").mkdir(parents=True)
    filler = "x" * 800
    for index in range(40):
        methods = "\n\n".join(
            f'    def method{method}(self):\n        """Docstring {index}-{method}."""\n'
            f'        return {{"{filler}": {index * 100 + method}}}'
            for method in range(6)
        )
        (repo / "src" / f"mod{index:03d}.py").write_text(
            f'"""Module {index}."""\n\n\nclass Thing{index}:\n    """Thing {index}."""\n\n{methods}\n',
            encoding="utf-8",
        )
    out_ws = tmp_path / "ws-grow"
    argv = [
        str(repo),
        "--workspace",
        str(out_ws),
        "--graph-map-size",
        "16M",
        "--map-growth",
        "yes",
        "--commits",
        "0",
        "--quiet",
        "--build-only",
    ]
    assert main(argv) == 0
    printed = capsys.readouterr().out
    assert re.search(r"grew graph store to \d+(\.\d+)? (MiB|GiB)", printed), printed

    manifest = json.loads((out_ws / "snapshot.json").read_text(encoding="utf-8"))
    assert manifest["graph_map_size_bytes"] > 16 * 1024**2, "manifest carries the grown size"
    session = SnapshotSession(out_ws)
    try:
        env = session.kb().graph._db.store.env
        assert env.info()["map_size"] == manifest["graph_map_size_bytes"]
        result = queries.search(session, "Docstring", top_k=5)
        assert result["entities"], "the grown store is fully readable"
    finally:
        session.close()
