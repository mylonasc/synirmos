"""Time a fresh Explorer snapshot of a local Git repo, optionally under cProfile."""

from __future__ import annotations

import argparse
import cProfile
import json
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from apps.repo_graph_explorer import build as explorer


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("repository", type=Path, help="Local Git checkout or bare clone")
    cli.add_argument("workspace", type=Path, help="New snapshot directory")
    cli.add_argument("--ref", required=True, help="Pinned Git revision")
    cli.add_argument("--commits", type=int, default=20)
    cli.add_argument("--no-index", action="store_true")
    cli.add_argument(
        "--profile", type=Path, help="Write cProfile stats; don't compare to wall runs"
    )
    args = cli.parse_args()

    stages: Counter[str] = Counter()
    file_count = 0
    phase = "tree"
    start = perf_counter()

    def on_progress(event: dict) -> None:
        nonlocal phase
        if event["phase"] == "tree":
            phase = "files"
        elif event["phase"] == "commits":
            phase = "history"

    def parse_file(*a, **kw):
        nonlocal file_count
        before = perf_counter()
        result = parse(*a, **kw)
        stages["source_parse"] += perf_counter() - before
        file_count += 1
        return result

    def ingest_observation(*a, **kw):
        before = perf_counter()
        result = ingest(*a, **kw)
        stages[f"{phase}_ingest"] += perf_counter() - before
        return result

    def sync_index(*a, **kw):
        before = perf_counter()
        result = index(*a, **kw)
        stages["index"] += perf_counter() - before
        return result

    parse = explorer.parse_enriched
    ingest = explorer._ingest_with_growth
    index = explorer._sync_hybrid_index
    with (
        patch.object(explorer, "parse_enriched", parse_file),
        patch.object(explorer, "_ingest_with_growth", ingest_observation),
        patch.object(explorer, "_sync_hybrid_index", sync_index),
    ):
        options = dict(
            ref=args.ref, commits=args.commits, hybrid_index=not args.no_index, progress=on_progress
        )
        if args.profile:
            profile = cProfile.Profile()
            manifest = profile.runcall(
                explorer.build, str(args.repository), args.workspace, **options
            )
        else:
            manifest = explorer.build(str(args.repository), args.workspace, **options)
        elapsed = perf_counter() - start
    if args.profile:
        profile.dump_stats(args.profile)
    stages["other"] = elapsed - sum(stages.values())

    print(
        json.dumps(
            {
                "synirmos": version("synirmos"),
                "gestaltdb": version("gestaltdb"),
                "commit": manifest["commit"],
                "files_parsed": file_count,
                "commits_ingested": manifest["commits_ingested"],
                "index_ready": manifest["index_ready"],
                "profiled": bool(args.profile),
                "total_s": elapsed,
                "stages_s": dict(stages),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
