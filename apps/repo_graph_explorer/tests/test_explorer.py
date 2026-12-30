"""End-to-end checks of the snapshot builder, read layer, and HTTP boundary."""

import json
from pathlib import Path
from threading import Thread
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pygit2
import pytest

from apps.repo_graph_explorer import queries
from apps.repo_graph_explorer.__main__ import main
from apps.repo_graph_explorer.build import build
from apps.repo_graph_explorer.queries import SnapshotSession
from apps.repo_graph_explorer.server import make_server

pytest.importorskip("lancedb")

CORE = b'"""Core engine."""\n\n\nclass Engine:\n    """Runs the pipeline."""\n\n    def run(self, value):\n        """Run the engine on a value."""\n        return value + 1\n'
INIT = b'"""Package root."""\nfrom .core import Engine\n'
README = b"# Guide\n\nSee the engine [core module](src/pkg/core.py).\n"


@pytest.fixture(scope="module")
def snapshot(tmp_path_factory) -> Path:
    """One pinned snapshot of a two-commit fixture repo, shared by every test."""
    root = tmp_path_factory.mktemp("explorer")
    repo = root / "demo"
    repo.mkdir()
    git = pygit2.init_repository(str(repo))
    signature = pygit2.Signature("Fixture", "fixture@example.test", time=1_700_000_000)

    def commit(files, message, parents):
        index = pygit2.Index()
        for name, raw in files.items():
            entry = pygit2.IndexEntry(name, git.create_blob(raw), pygit2.enums.FileMode.BLOB)
            index.add(entry)
        return str(
            git.create_commit("HEAD", signature, signature, message, index.write_tree(git), parents)
        )

    first = commit(
        {"src/pkg/__init__.py": INIT, "src/pkg/core.py": CORE, "docs/README.md": README},
        "initial",
        [],
    )
    commit(
        {
            "src/pkg/__init__.py": INIT,
            "src/pkg/core.py": CORE,
            "docs/README.md": README + b"\n## Setup\n",
        },
        "docs: setup",
        [first],
    )
    workspace = root / "ws"
    manifest = build(str(repo), workspace, commits=5)
    assert manifest["index_ready"], manifest.get("gaps")
    return workspace


def test_snapshot_census_and_vocabulary(snapshot: Path):
    manifest = json.loads((snapshot / "snapshot.json").read_text(encoding="utf-8"))
    assert manifest["kind"] == "git"
    assert manifest["counts"]["listed"] == 3
    labels = {item["label"] for item in manifest["graph_summary"]["labels"]}
    assert {"Folder", "File", "FileVersion", "Class", "Method", "Commit", "Change"} <= labels
    session = SnapshotSession(snapshot)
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


def test_every_example_query_executes(snapshot: Path):
    session = SnapshotSession(snapshot)
    try:
        for example in queries.EXAMPLES:
            params = {"needle": "engine"} if "$needle" in example["query"] else None
            result = queries.run_cypher(session, example["query"], params)
            assert result["record_count"] >= 0, example["title"]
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


def test_http_routes_graph_search_cypher_and_source(snapshot: Path, tmp_path: Path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<h1>Repo Graph Explorer</h1>", encoding="utf-8")
    with make_server(snapshot, port=0, dist=dist) as server:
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
            schema = get("/api/schema")
            assert any(t["definition"] for t in schema["labels"])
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
            try:
                get("/api/source", path="src/pkg/core.py", start=0, end=6)
                raise AssertionError("bad line range must be rejected")
            except Exception as exc:
                assert "400" in str(exc)
        finally:
            server.shutdown()


def test_cli_reuses_completed_snapshot(snapshot: Path, capsys):
    assert main([str(snapshot), "--workspace", str(snapshot), "--reuse", "--build-only"]) == 0
    printed = capsys.readouterr().out
    assert "hybrid index ready" in printed
