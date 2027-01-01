"""One command: acquire a Python repository, build its snapshot, serve the UI."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from .build import (
    DEFAULT_GRAPH_MAP_BYTES,
    MANIFEST_NAME,
    MAX_GRAPH_MAP_BYTES,
    GraphCapacityError,
    _slug,
    build,
    human_bytes,
)
from .server import make_server

_SIZE_SUFFIXES = {"K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}
_MIN_MAP_BYTES = 16 * 1024 * 1024  # GraphSettings floor for the embedded store


def _parse_size(value: str) -> int:
    """Parse a byte count like ``8G``, ``512M`` or plain bytes for --graph-map-size."""
    text = value.strip().upper()
    multiplier = _SIZE_SUFFIXES.get(text[-1:], 1)
    digits = text[:-1] if multiplier > 1 else text
    try:
        size = int(float(digits) * multiplier)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid size {value!r}; use e.g. 8G, 512M or bytes"
        ) from None
    if not _MIN_MAP_BYTES <= size <= MAX_GRAPH_MAP_BYTES:
        raise argparse.ArgumentTypeError(
            f"size {value!r} out of range "
            f"({_MIN_MAP_BYTES // 1024**2} MiB … {MAX_GRAPH_MAP_BYTES // 1024**3} GiB)"
        )
    return size


def _make_approver(mode: str):
    """Return a ``map_growth_approver`` for the chosen ``--map-growth`` policy."""
    if mode == "yes":
        return lambda current, proposed: True
    if mode == "no":
        return lambda current, proposed: False

    def ask(current: int, proposed: int) -> bool:
        # Pause the build at the exact point the map filled and ask before growing.
        question = (
            f"\nLMDB graph store is full at {human_bytes(current)}. "
            f"Grow the map to {human_bytes(proposed)} and continue? [Y/n] "
        )
        if not sys.stdin.isatty():
            print(
                f"{question}(no terminal; defaulting to grow — pass --map-growth no to refuse)",
                flush=True,
            )
            return True
        try:
            answer = input(question).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\n(no answer; refusing growth)", flush=True)
            return False
        return answer in {"", "y", "yes"}

    return ask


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
        "--no-index",
        action="store_true",
        help="Skip the hybrid index; use read-only literal search",
    )
    cli.add_argument(
        "--quiet",
        action="store_true",
        help="Print only phase summaries; suppress per-file progress lines",
    )
    cli.add_argument(
        "--graph-map-size",
        type=_parse_size,
        default=DEFAULT_GRAPH_MAP_BYTES,
        metavar="SIZE",
        help=(
            "Initial LMDB reservation for the graph store, e.g. 8G, 512M or bytes "
            f"(default: {DEFAULT_GRAPH_MAP_BYTES // 1024**3}G; it is virtual address space, "
            "not disk)"
        ),
    )
    cli.add_argument(
        "--map-growth",
        choices=("ask", "yes", "no"),
        default="ask",
        help=(
            "What to do if the graph store fills up mid-build: pause and ask (default), "
            "grow automatically, or fail (ask falls back to grow when there is no terminal)"
        ),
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
                hybrid_index=not args.no_index,
                progress=_make_logger(args.quiet),
                graph_map_size_bytes=args.graph_map_size,
                map_growth_approver=_make_approver(args.map_growth),
            )
        except GraphCapacityError as exc:
            cli.exit(2, f"repo-graph-explorer: {exc}\n")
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
