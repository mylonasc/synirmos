"""Exercise the standalone HTTP boundary using a real, offline Git snapshot."""

import json
from threading import Thread
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pygit2
import pytest

from apps.repo_intelligence.server import make_server
from examples.onto_kg.repo_demo import build

pytest.importorskip("lancedb")


def test_http_reads_pinned_docs_graph_and_source(tmp_path):
    repo_path = tmp_path / "repo"
    git = pygit2.init_repository(str(repo_path), bare=True)
    signature = pygit2.Signature("Fixture", "fixture@example.test", time=1_700_000_000)
    files = {
        "models.py": b"class Widget:\n    pass\n",
        "api.rst": b"Model guide\n===========\n\n.. automodule:: models\n",
    }
    index = pygit2.Index()
    for name, raw in files.items():
        index.add(pygit2.IndexEntry(name, git.create_blob(raw), pygit2.enums.FileMode.BLOB))
    commit = str(
        git.create_commit("HEAD", signature, signature, "snapshot", index.write_tree(git), [])
    )
    snapshot = tmp_path / "indexed"
    build(repo_path, snapshot, ref=commit, url="https://github.com/example/widgets")
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<h1>Repository Intelligence</h1>", encoding="utf-8")
    with make_server(snapshot, port=0, dist=dist) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def get(route, **params):
            with urlopen(
                f"http://127.0.0.1:{server.server_port}{route}?{urlencode(params)}", timeout=10
            ) as response:
                assert response.headers["X-Content-Type-Options"] == "nosniff"
                if route == "/":
                    return response.read().decode()
                return json.load(response)

        try:
            assert "Repository Intelligence" in get("/")
            info = get("/api/snapshot")
            assert info["commit"] == commit
            assert "git_dir" not in info and "files" not in info
            docs = get("/api/search", q="Model guide", kind="docs", path="api.rst")
            section = next(e for e in docs["entities"] if e["name"] == "Model guide")
            graph = get("/api/related", id=section["id"], predicate="DOCUMENTS")
            edge = next(r for r in graph["relations"] if r["predicate"] == "DOCUMENTS")
            proof = next(c for c in graph["citations"] if c["evidence_id"] in edge["citation_ids"])
            source = proof["source"]
            opened = get(
                "/api/source",
                path=source["path"],
                start=source["start_line"],
                end=source["end_line"],
            )
            assert opened["commit"] == commit
            assert opened["start_line"] == opened["end_line"] == 4
            assert opened["text"] == ".. automodule:: models\n"
            assert info["qa_enabled"] is False
            server.qa = lambda question: {"answer": question, "tool_calls": []}
            base = f"http://127.0.0.1:{server.server_port}"
            request = Request(
                f"{base}/api/qa",
                data=json.dumps({"question": "Where is Widget?"}).encode(),
                headers={"Content-Type": "application/json", "Origin": base},
            )
            with urlopen(request, timeout=10) as response:
                assert json.load(response) == {
                    "answer": "Where is Widget?",
                    "tool_calls": [],
                    "commit": commit,
                }
        finally:
            server.shutdown()
            thread.join(timeout=5)
