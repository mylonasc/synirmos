"""Exercise the Ollama HTTP contract without requiring a model server in CI."""

import json
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest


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
    assert "Ingested Wikipedia revision 1388271822: 6 chunks" in run.stdout
    assert "Chunk hit:" in run.stdout
    assert "Entity hits:" in run.stdout
    assert "Relation hit: demo:enables" in run.stdout
    assert "Evidence: Wikipedia revision 1388271822, bytes [0:86]" in run.stdout
    assert "Mixed entity/relation hits:" in run.stdout
    assert "Neighborhood graph (3 nodes, 3 edges):" in run.stdout
    html = (tmp_path / "rag-neighborhood.html").read_text(encoding="utf-8")
    assert "one-hop neighborhood" in html
    assert "demo:enables (search hit)" in html
    assert "MENTIONS" in html
    assert "Chunk: Retrieval-augmented generation" in html
    assert "large language models" in html
