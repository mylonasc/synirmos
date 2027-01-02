"""Offline probe: python -m scripts.experiments.seed_probe [--group-records 256] [--profile]."""

import argparse
import cProfile
import json
import os
import platform
import pstats
import resource
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import synirmos
from examples.plant_ontology.baselines import load_ci_fixture, seed_botanical_abox
from synirmos import KnowledgeBase
from synirmos.core.graph import WriteLimits
from synirmos.embeddings.hash import HashEmbeddings


def peak_rss_bytes() -> int:
    # Linux ru_maxrss can include the launcher's high-water mark across exec.
    if platform.system() == "Linux":
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) * 1024
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (
        1 if platform.system() == "Darwin" else 1024
    )


def run(profile: bool, group_records: int | None = None) -> dict:
    profiler = cProfile.Profile() if profile else None
    with (
        TemporaryDirectory() as tmp,
        KnowledgeBase.open(
            Path(tmp) / "kb",
            ontology=load_ci_fixture()["ontology"],
            embeddings=HashEmbeddings(dimension=64),
        ) as kb,
    ):
        start = perf_counter()
        if profiler:
            profiler.enable()
        seed_botanical_abox(
            kb,
            1000,
            at=datetime(2026, 6, 1, tzinfo=UTC),
            batch_size=500,
            limits=WriteLimits(max_records=4096, max_payload_bytes=32 << 20),
            batch_limits=WriteLimits(max_records=group_records, max_payload_bytes=32 << 20)
            if group_records is not None
            else None,
        )
        if profiler:
            profiler.disable()
        elapsed = perf_counter() - start
        result = {
            "python": platform.python_version(),
            "synirmos": version("synirmos"),
            "module": synirmos.__file__,
            "gestaltdb": version("gestaltdb"),
            "catalog": os.getenv("GESTALTDB_EXPERIMENTAL_TEMPORAL_CATALOG"),
            "fixture": "ci-2x500",
            "group_records": group_records,
            "temporal_commits": kb._graph._db.temporal.sequence()[0],
            "seed_s": elapsed,
            "domain_per_s": 2000 / elapsed,
            "peak_rss_bytes": peak_rss_bytes(),
            "data_bytes": sum(p.stat().st_size for p in Path(tmp).rglob("data.mdb")),
        }
        if profiler:
            result["calls"] = {
                name: stat[1]
                for (path, _, name), stat in pstats.Stats(profiler).stats.items()
                if path.endswith("/gestaltdb_writes.py")
                and name in {"stamped", "entity", "native_version_id", "_publish"}
            }
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile", action="store_true", help="Count calls separately from timing runs"
    )
    parser.add_argument(
        "--group-records", type=int, help="Physical cap; keep both observations identical"
    )
    args = parser.parse_args()
    print(json.dumps(run(args.profile, args.group_records), indent=2))
