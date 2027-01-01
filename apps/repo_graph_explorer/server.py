"""Serve one built snapshot and the built React client on loopback only."""

import argparse
import json
import logging
import re
from contextlib import suppress
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from mimetypes import guess_type
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, urlsplit

from . import queries
from .queries import SnapshotSession

_LOG = logging.getLogger(__name__)
_ASSET = re.compile(r"/assets/([A-Za-z0-9_][A-Za-z0-9_.-]*)")
_DIST = Path(__file__).parent / "frontend" / "dist"


class ExplorerServer(ThreadingHTTPServer):
    def __init__(self, *args, session: SnapshotSession, **kwargs):
        # Browsers open idle and concurrent connections; serialize the local workspace.
        self.session = session
        self.snapshot_lock = Lock()
        super().__init__(*args, **kwargs)


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def __init__(self, *args, dist: Path, **kwargs):
        self.dist = dist
        super().__init__(*args, **kwargs)

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
        )
        with suppress(BrokenPipeError, ConnectionResetError):
            self.end_headers()
            self.wfile.write(body)

    def _json(self, status: int, value: dict) -> None:
        self._send(status, json.dumps(value, ensure_ascii=False).encode(), "application/json")

    def _api(self, route: str, query: str, body: dict | None) -> dict:
        session = self.server.session
        params = parse_qs(query, keep_blank_values=True, max_num_fields=16)

        def one(key, default=None):
            values = params.get(key, [])
            if len(values) > 1:
                raise ValueError(f"Only one {key} value is allowed")
            return values[0] if values and values[0] else default

        def many(key):
            return [value for value in params.get(key, []) if value] or None

        if route == "/api/summary":
            return queries.summary(session)
        if route == "/api/schema":
            return queries.schema(session)
        if route == "/api/examples":
            return {"examples": queries.EXAMPLES, "help": queries.cypher_help()}
        if route == "/api/search":
            return queries.search(
                session,
                one("q", ""),
                mode=one("mode", "hybrid"),
                label=one("label"),
                path_prefix=one("path_prefix"),
                source_kind=one("source_kind"),
                top_k=int(one("top_k", "10")),
            )
        if route == "/api/subgraph":
            hops = int(one("hops", "1"))
            return queries.subgraph(
                session,
                seeds=many("seed"),
                labels=many("label"),
                predicates=many("predicate"),
                hops=hops,
                fanout=int(one("fanout", "12")),
                limit=int(one("limit", "40")),
                cursor=one("cursor"),
            )
        if route == "/api/cypher":
            if body is None:
                raise ValueError("POST a JSON body with a query")
            return queries.run_cypher(session, str(body.get("query", "")), body.get("params"))
        if route == "/api/node":
            return queries.node_detail(session, one("id", ""))
        if route == "/api/neighborhood":
            return queries.neighborhood(
                session,
                one("id", ""),
                label=one("label", ""),
                predicate=one("predicate", ""),
                direction=one("direction", "both"),
                cursor=one("cursor"),
                limit=int(one("limit", "40")),
            )
        if route == "/api/source":
            return queries.read_source(
                session,
                one("path", ""),
                int(one("start", "1")),
                int(one("end", "1")),
                preview=one("preview") == "1",
            )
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
            self._json(403, {"error": "Requests must originate from this local app"})
            return
        if urlsplit(self.path).path != "/api/cypher":
            self._json(404, {"error": "Not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= 32768 or self.headers.get_content_type() != "application/json":
                raise ValueError("Expected a bounded JSON body")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object")
        except (ValueError, OSError, json.JSONDecodeError) as exc:
            self._json(400, {"error": str(exc)})
            return
        self._serve_api("/api/cypher", "", body)

    def _serve_api(self, route: str, query: str, body: dict | None) -> None:
        try:
            with self.server.snapshot_lock:
                result = self._api(route, query, body)
        except KeyError:
            self._json(404, {"error": "Unknown route"})
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
        except Exception:
            _LOG.exception("Snapshot request failed for %s", route)
            self._json(500, {"error": "Snapshot request failed; see the server log"})
        else:
            self._json(200, result)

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
            self._serve_api(url.path, url.query, None)
            return
        if url.path == "/":
            path = self.dist / "index.html"
        elif match := _ASSET.fullmatch(url.path):
            path = self.dist / "assets" / match[1]
        else:
            self._json(404, {"error": "Not found"})
            return
        if not path.is_file():
            self._json(
                404,
                {"error": "Frontend not built; run npm ci && npm run build in the frontend dir"},
            )
            return
        self._send(200, path.read_bytes(), guess_type(path.name)[0] or "application/octet-stream")


def make_server(workspace: Path, *, port: int, dist: Path = _DIST) -> ExplorerServer:
    session = SnapshotSession(workspace)
    handler = partial(Handler, dist=dist)
    return ExplorerServer(("127.0.0.1", port), handler, session=session)


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("snapshot", type=Path, help="Directory produced by repo_graph_explorer build")
    cli.add_argument("--port", type=int, default=8791)
    args = cli.parse_args()
    try:
        server = make_server(args.snapshot, port=args.port)
    except (ValueError, OSError) as exc:
        cli.exit(2, f"repo-graph-explorer: {exc}\n")
    with server:
        print(
            f"Repo Graph Explorer: {server.session.manifest.get('repository')} "
            f"-> http://127.0.0.1:{server.server_port}",
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.session.close()


if __name__ == "__main__":
    main()
