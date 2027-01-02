"""Measure support reads and writer admission separately on repeated evidence (#248)."""

import argparse
import cProfile
import json
import os
import pstats
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from synirmos import KnowledgeBase
from synirmos.core.graph import WriteLimits
from synirmos.enrichment import Enricher


def run(shape: str, depth: int, profile=None):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with TemporaryDirectory() as tmp, KnowledgeBase.open(Path(tmp)) as kb:
        for revision in range(depth + 1):
            out = Enricher("probe", f"rev:{revision}")
            count = 65 if shape == "shared" else 128
            nodes = [
                out.entity("Item", key=f"item:{n}", evidence=f"node:{n}") for n in range(count)
            ]
            for n in range(64):
                a, b = (0, n + 1) if shape == "shared" else (2 * n, 2 * n + 1)
                out.relate(nodes[a], "REFERS_TO", nodes[b], evidence=f"edge:{n}")
            batch = out.finish()
            with profile if revision == depth and profile else nullcontext():
                t = perf_counter()
                report = kb.ingest(
                    batch,
                    observed_at=start + timedelta(seconds=revision),
                    limits=WriteLimits.for_large_document(),
                )
                elapsed = (perf_counter() - t) * 1000
        if report.supports.supported != count + 64:
            raise RuntimeError(f"Unexpected supports: {report.supports}")
        return elapsed


def measure(shape, depth, repeats):
    times = [run(shape, depth) for _ in range(repeats)]
    profile = cProfile.Profile()
    run(shape, depth, profile)
    stats = pstats.Stats(profile).stats

    def calls(module, name):
        return sum(
            v[1]
            for (path, _, fn), v in stats.items()
            if path.endswith("/" + module + ".py") and fn == name
        )

    return dict(
        median_ms=round(median(times), 2),
        range_ms=[round(min(times), 2), round(max(times), 2)],
        existence_checks=calls("gestaltdb", "existing_current_ids"),
        support_pages=calls("local_supports", "read_page"),
        support_audits=calls("readers", "_audit"),
        writer_audits=calls("gestaltdb_writes", "audit"),
        retry_batches=calls("temporal_engine", "get_versions_through_batch"),
        native_decodes=calls("temporal_reads", "decode_version"),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    print(
        json.dumps(
            dict(
                gestaltdb=version("gestaltdb"),
                catalog=os.getenv("GESTALTDB_EXPERIMENTAL_TEMPORAL_CATALOG"),
                cases={
                    f"{shape}-{depth}": measure(shape, depth, args.repeats)
                    for shape in ("shared", "distinct")
                    for depth in (1, 4)
                },
            ),
            indent=2,
        )
    )
