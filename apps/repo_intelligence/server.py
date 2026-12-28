"""Serve one existing demo snapshot and the built React client on loopback."""

import argparse
import json
import logging
import os
import re
from contextlib import suppress
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from mimetypes import guess_type
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, urlsplit

import pygit2

from examples.onto_kg.repo_demo import read_lines, related, search, snapshot_info

_LOG = logging.getLogger(__name__)
_ASSET = re.compile(r"/assets/([A-Za-z0-9_][A-Za-z0-9_.-]*)")
_ENTITY = re.compile(r"entity:[0-9a-f]{64}")
_DIST = Path(__file__).parent / "frontend" / "dist"


class SnapshotServer(ThreadingHTTPServer):
    def __init__(self, *args, **kwargs):
        # Browsers open idle connections and concurrent requests. Serialize access to the
        # local workspace, not the network connections or delivery of static files.
        self.snapshot_lock = Lock()
        self.qa_lock = Lock()
        self.qa = None
        super().__init__(*args, **kwargs)


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def __init__(self, *args, workspace: Path, dist: Path, snapshot: dict, **kwargs):
        self.workspace, self.dist, self.snapshot = workspace, dist, snapshot
        super().__init__(*args, **kwargs)

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'",
        )
        # The client can cancel an older search while the server completes the read.
        with suppress(BrokenPipeError, ConnectionResetError):
            self.end_headers()
            self.wfile.write(body)

    def _json(self, status: int, value: dict) -> None:
        self._send(status, json.dumps(value, ensure_ascii=False).encode(), "application/json")

    def _api(self, route: str, query: str) -> dict:
        params = parse_qs(query, keep_blank_values=True, max_num_fields=12)

        def one(key, default=None):
            values = params.get(key, [])
            if len(values) > 1:
                raise ValueError(f"Only one {key} value is allowed")
            return values[0] if values else default

        def need(key):
            value = one(key)
            if not value:
                raise ValueError(f"Missing {key}")
            return value

        if route == "/api/snapshot":
            return {**self.snapshot, "qa_enabled": self.server.qa is not None}
        if route == "/api/search":
            kind = one("kind")
            if kind not in (None, "code", "docs"):
                raise ValueError("kind must be code or docs")
            return search(self.workspace, need("q"), kind=kind, path=one("path"))
        if route == "/api/related":
            entity = need("id")
            if not _ENTITY.fullmatch(entity):
                raise ValueError("Use an entity ID returned by search")
            options = {"predicates": tuple(params["predicate"])} if "predicate" in params else {}
            return related(self.workspace, entity, hops=int(one("hops", "1")), **options)
        if route == "/api/source":
            return read_lines(self.workspace, need("path"), int(need("start")), int(need("end")))
        raise KeyError(route)

    def _allowed_hosts(self):
        port = self.server.server_port
        return (f"localhost:{port}", f"127.0.0.1:{port}")

    def do_POST(self):  # noqa: N802 -- BaseHTTPRequestHandler API
        hosts = self._allowed_hosts()
        origin = self.headers.get("Origin")
        if self.headers.get("Host") not in hosts or (
            origin and origin not in {f"http://{host}" for host in hosts}
        ):
            self._json(403, {"error": "QA requests must originate from this local app"})
            return
        if self.path != "/api/qa":
            self._json(404, {"error": "Not found"})
            return
        if self.server.qa is None:
            self._json(503, {"error": "Start the server with --chat-model to enable agentic QA"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= 8192 or self.headers.get_content_type() != "application/json":
                raise ValueError("Expected a bounded JSON question")
            body = json.loads(self.rfile.read(length))
            question = body.get("question") if isinstance(body, dict) else None
            if not isinstance(question, str) or not 1 <= len(question.strip()) <= 2000:
                raise ValueError("Question must contain 1 to 2000 characters")
        except (ValueError, OSError) as exc:
            self._json(400, {"error": str(exc)})
            return
        if not self.server.qa_lock.acquire(blocking=False):
            self._json(409, {"error": "A QA request is already running"})
            return
        try:
            result = self.server.qa(question)
        except Exception as exc:
            _LOG.error("QA failed (%s)", type(exc).__name__)
            self._json(502, {"error": "QA failed; check the chat/embedding provider configuration"})
        else:
            self._json(200, {**result, "commit": self.snapshot["commit"]})
        finally:
            self.server.qa_lock.release()

    def do_GET(self):  # noqa: N802 -- BaseHTTPRequestHandler API
        if self.headers.get("Host") not in self._allowed_hosts():
            self._json(403, {"error": "Open this app using localhost or 127.0.0.1"})
            return
        try:
            url = urlsplit(self.path)
        except ValueError:
            self._json(400, {"error": "Invalid request URL"})
            return
        if url.path.startswith("/api/"):
            try:
                with self.server.snapshot_lock:
                    result = self._api(url.path, url.query)
                if result.get("commit") != self.snapshot["commit"]:
                    raise ValueError("Snapshot changed; restart the app")
            except KeyError:
                self._json(404, {"error": "Unknown route or snapshot record"})
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except (OSError, pygit2.GitError):
                self._json(503, {"error": "Snapshot or its Git objects are unavailable"})
            except Exception:
                _LOG.exception("Snapshot request failed")
                self._json(500, {"error": "Snapshot request failed; see the server log"})
            else:
                self._json(200, result)
            return
        if url.path == "/":
            path = self.dist / "index.html"
        elif match := _ASSET.fullmatch(url.path):
            path = self.dist / "assets" / match[1]
        else:
            self._json(404, {"error": "Not found"})
            return
        if not path.is_file():
            self._json(404, {"error": "Frontend not built; run npm ci and npm run build"})
            return
        self._send(200, path.read_bytes(), guess_type(path.name)[0] or "application/octet-stream")


def make_server(workspace: Path, *, port: int, dist: Path = _DIST) -> SnapshotServer:
    workspace = workspace.resolve(strict=True)
    snapshot = snapshot_info(workspace)
    handler = partial(Handler, workspace=workspace, dist=dist, snapshot=snapshot)
    return SnapshotServer(("127.0.0.1", port), handler)


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("snapshot", type=Path, help="Directory created by repo_demo build")
    cli.add_argument("--port", type=int, default=8780)
    cli.add_argument(
        "--chat-model",
        default=os.getenv("REPO_CHAT_MODEL"),
        help="Enable agentic QA with this OpenAI-compatible model",
    )
    args = cli.parse_args()
    try:
        server = make_server(args.snapshot, port=args.port)
    except (ValueError, OSError) as exc:
        cli.exit(2, f"repo-intelligence: {exc}\n")
    with server:
        if args.chat_model:
            from examples.onto_kg.repo_demo_models import openai_chat
            from examples.onto_kg.repo_demo_qa import make_repo_agent
            from synirmos.integrations.qa_agent import ask

            if not snapshot_info(args.snapshot)["linked"]:
                cli.exit(2, "repo-intelligence: rebuild the snapshot to enable QA symbol links\n")
            try:
                agent = make_repo_agent(
                    args.snapshot.resolve(), openai_chat(args.chat_model), lock=server.snapshot_lock
                )
            except ValueError as exc:
                cli.exit(2, f"repo-intelligence: {exc}\n")
            server.qa = partial(ask, agent)
        print(f"Repository Intelligence: http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
