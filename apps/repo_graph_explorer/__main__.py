"""One command: acquire a Python repository, build its snapshot, serve the UI."""

from __future__ import annotations

import argparse
import time
from pathlib import Path

from .build import MANIFEST_NAME, _slug, build
from .server import make_server


def _make_logger(quiet: bool):
    """Render build progress events as timestamped log lines on stdout."""
    started = time.monotonic()
    state = {"step": 0}

    def log(event: dict) -> None:
        phase, done, total = event["phase"], event.get("done"), event.get("total")
        if phase == "file":
            # Throttle per-file lines to ~40 rows so big repos stay readable;
            # --quiet keeps only the phase summaries.
            if quiet or not total:
                return
            if not state["step"]:
                state["step"] = max(1, -(-total // 40))
            if done % state["step"] and done != total:
                return
        elapsed = time.monotonic() - started
        counter = f" {done}/{total}" if done is not None and total else ""
        print(f"[{elapsed:6.1f}s] {phase}{counter}: {event.get('detail', '')}", flush=True)

    return log


def main(argv: list[str] | None = None) -> int:
    cli = argparse.ArgumentParser(
        prog="python -m apps.repo_graph_explorer",
        description=(
            "Acquire a Python repository (Git URL, local Git checkout, or plain directory), "
            "build an ontology-grounded structural snapshot with Synirmos, and serve the "
            "Repo Graph Explorer UI (full-text search, Cypher, graph navigation) on localhost."
        ),
    )
    cli.add_argument(
        "source",
        nargs="?",
        help="GitHub/Git URL or local directory to ingest (omit with --serve-only)",
    )
    cli.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="Snapshot directory (default: ./<repo-name>-snapshot)",
    )
    cli.add_argument("--ref", default="HEAD", help="Git ref to pin (default: HEAD)")
    cli.add_argument(
        "--commits",
        type=int,
        default=20,
        help="Commits of Git history to ingest; 0 disables (default: 20)",
    )
    cli.add_argument("--clone-depth", type=int, default=64, help="Shallow clone depth for URLs")
    cli.add_argument(
        "--reuse",
        action="store_true",
        help="Serve the completed snapshot already present in a non-empty workspace",
    )
    cli.add_argument(
        "--serve-only", action="store_true", help="Skip building; requires a completed --workspace"
    )
    cli.add_argument("--build-only", action="store_true", help="Build the snapshot and exit")
    cli.add_argument(
        "--quiet",
        action="store_true",
        help="Print only phase summaries; suppress per-file progress lines",
    )
    cli.add_argument("--port", type=int, default=8791, help="HTTP port (default: 8791)")
    args = cli.parse_args(argv)

    if args.serve_only:
        if args.workspace is None or not (args.workspace / MANIFEST_NAME).is_file():
            cli.exit(2, "--serve-only requires --workspace pointing at a completed snapshot\n")
        workspace = args.workspace
    else:
        if args.source is None:
            cli.exit(2, "provide a repository URL or path, or use --serve-only\n")
        workspace = args.workspace or Path.cwd() / f"{_slug(args.source)}-snapshot"
        try:
            manifest = build(
                args.source,
                workspace,
                ref=args.ref,
                commits=args.commits,
                clone_depth=args.clone_depth,
                reuse=args.reuse,
                progress=_make_logger(args.quiet),
            )
        except (ValueError, OSError, RuntimeError) as exc:
            cli.exit(2, f"repo-graph-explorer: {exc}\n")
        counts = manifest["counts"]
        print(
            f"Snapshot {manifest['repository']} @ {(manifest.get('commit') or 'directory')[:40]}: "
            f"{counts.get('listed', 0)} files listed, {counts.get('entities', 0)} entities, "
            f"{counts.get('relationships', 0)} relationships, {counts.get('passages', 0)} passages; "
            f"hybrid index {'ready' if manifest.get('index_ready') else 'unavailable'}",
            flush=True,
        )
        for label, items in (manifest.get("gaps") or {}).items():
            if items:
                print(f"  gaps[{label}]: {len(items)}", flush=True)

    if args.build_only:
        return 0
    try:
        server = make_server(workspace, port=args.port)
    except (ValueError, OSError) as exc:
        cli.exit(2, f"repo-graph-explorer: {exc}\n")
    with server:
        print(
            f"Repo Graph Explorer: {server.session.manifest.get('repository')} "
            f"-> http://127.0.0.1:{server.server_port}  (Ctrl-C to stop)",
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.", flush=True)
        finally:
            server.session.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
