"""Exercise the Ollama HTTP contract without requiring a model server in CI.

The smoke uses ``--extractor rule`` so it stays hermetic: no torch and no
GLiNER checkpoint download. The default GLiNER path is covered by the
extractor unit tests and verified locally against the pinned asset.
"""

import json
import subprocess
import sys
from datetime import UTC, datetime
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from threading import Thread

import pytest


def _demo_module():
    script = Path(__file__).resolve().parents[1] / "document_hybrid_search.py"
    spec = spec_from_file_location("document_hybrid_search", script)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_demo_predicate_filters_match_their_releases():
    """Pin the live-only bug class: prefilter ID sets must be plain ID strings.

    The subprocess smoke covers the rule path; the GLiNER path needs torch and
    a checkpoint, so this hermetic check keeps both prefilter ID sets aligned
    with the releases they filter without running any model.
    """
    demo = _demo_module()
    assert demo.GLINER_PREDICATE_IDS and all(
        isinstance(item, str) and item.strip() for item in demo.GLINER_PREDICATE_IDS
    )
    release = demo.gliner_release(datetime(2026, 11, 29, tzinfo=UTC))
    assert release.version == demo.GLINER_SCHEMA_RELEASE
    assert set(demo.GLINER_PREDICATE_IDS) == {item.property_id for item in release.properties}
    assert demo.PREDICATE in demo.RULE_SCHEMA.allowed_predicates


def test_wikipedia_document_to_hybrid_search(tmp_path):
    pytest.importorskip("lancedb")
    pytest.importorskip("langchain_ollama")
    script = Path(__file__).resolve().parents[1] / "document_hybrid_search.py"
    calls = []

    class OllamaFixture(BaseHTTPRequestHandler):
        def reply(self, value):
            data = json.dumps(value).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            assert self.path == "/api/tags"
            self.reply({"models": [{"name": "qwen3-embedding:latest", "digest": "a" * 64}]})

        def do_POST(self):
            assert self.path == "/api/embed"
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(request)
            self.reply({"embeddings": [[1.0, 0.0, 0.0, 0.0] for _ in request["input"]]})

    with ThreadingHTTPServer(("127.0.0.1", 0), OllamaFixture) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            run = subprocess.run(
                [
                    sys.executable,
                    str(script),
                    "--base-url",
                    f"http://127.0.0.1:{server.server_port}",
                    "--dimension",
                    "4",
                    "--extractor",
                    "rule",
                ],
                cwd=tmp_path,
                capture_output=True,
                text=True,
                timeout=60,
            )
        finally:
            server.shutdown()
            thread.join()

    assert run.returncode == 0, run.stdout + run.stderr
    assert len(calls) == 5  # document batch plus four real client requests for hybrid queries
    assert len(calls[0]["input"]) > 6
    assert all(request["model"] == "qwen3-embedding:latest" for request in calls)
    assert all(
        request["dimensions"] == 4 and request["options"]["num_gpu"] == 0 for request in calls
    )
    assert "Ingested Wikipedia revision 1388271822: 3 chunks" in run.stdout
    assert "Published 2 entities and 1 relations with the rule extractor" in run.stdout
    assert "Chunk hit:" in run.stdout
    assert "Entity hits (" in run.stdout
    assert "Relation hit: demo:enables" in run.stdout
    assert "Evidence: Wikipedia revision 1388271822, bytes [0:86]" in run.stdout
    assert "Mixed entity/relation hits:" in run.stdout
    assert "Full graph and selection graph:" in run.stdout
    html = (tmp_path / "rag-neighborhood.html").read_text(encoding="utf-8")

    class GraphPanels(HTMLParser):
        panels = {}

        def handle_starttag(self, tag, attrs):
            if tag == "iframe":
                attributes = dict(attrs)
                self.panels[attributes["title"]] = attributes["srcdoc"]

    page = GraphPanels()
    page.feed(html)
    assert set(page.panels) == {"Full graph", "Selection graph: one-hop neighborhood"}
    full = page.panels["Full graph"]
    selection = page.panels["Selection graph: one-hop neighborhood"]
    assert "NEXT_CHUNK" in full and "NEXT_CHUNK" not in selection
    assert "3 nodes, 3 edges" in html
    for graph in (full, selection):
        assert "demo:enables (search hit)" in graph
        assert "MENTIONS" in graph
        assert "Chunk: Retrieval-augmented generation" in graph
        assert "large language models" in graph


def test_wikipedia_document_to_hybrid_search_with_openai_provider(tmp_path):
    pytest.importorskip("lancedb")
    pytest.importorskip("langchain_openai")
    script = Path(__file__).resolve().parents[1] / "document_hybrid_search.py"
    calls = []

    class OpenAIFixture(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.path.endswith("/embeddings")
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(request)
            raw_input = request["input"]
            inputs = [raw_input] if isinstance(raw_input, str) else list(raw_input)
            body = json.dumps(
                {
                    "object": "list",
                    "data": [
                        {
                            "object": "embedding",
                            "index": index,
                            "embedding": [1.0, 0.0, 0.0, 0.0],
                        }
                        for index in range(len(inputs))
                    ],
                    "model": request["model"],
                    "usage": {"prompt_tokens": len(inputs), "total_tokens": len(inputs)},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), OpenAIFixture) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            run = subprocess.run(
                [
                    sys.executable,
                    str(script),
                    "--provider",
                    "openai",
                    "--base-url",
                    f"http://127.0.0.1:{server.server_port}/v1",
                    "--model",
                    "text-embedding-3-small",
                    "--dimension",
                    "4",
                    "--extractor",
                    "rule",
                ],
                cwd=tmp_path,
                env={**__import__("os").environ, "OPENAI_API_KEY": "sk-test-unused"},
                capture_output=True,
                text=True,
                timeout=60,
            )
        finally:
            server.shutdown()
            thread.join()

    assert run.returncode == 0, run.stdout + run.stderr
    assert len(calls) == 5
    assert all(request["model"] == "text-embedding-3-small" for request in calls)
    assert all(request["dimensions"] == 4 for request in calls)
    assert "openai embeddings: text-embedding-3-small (4 dimensions)" in run.stdout
    assert "Relation hit: demo:enables" in run.stdout
