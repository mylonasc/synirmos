"""Compare one-File ingestion across Synirmos and GestaltDB versions (see READ_PATH_PERFORMANCE.md)."""

from __future__ import annotations

import argparse
import cProfile
import json
import pstats
from contextlib import nullcontext
from datetime import UTC, datetime
from importlib.metadata import distribution, version
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from synirmos import KnowledgeBase, Ontology
from synirmos.core.graph import WriteLimits

# File counts in successive seed observations; a measured write targets the
# first File or a new ID. The narrow/deep cases have identical endpoints.
_NARROW = (1, 1)
_DEEP = (1,) + (2,) * 32 + (1,)
_CASES = {
    "narrow-update": (_NARROW, True),
    "wide-new": ((128,), False),
    "wide-update": ((128,), True),
    "deep-new": (_DEEP, False),
    "deep-update": (_DEEP, True),
}


def _emit(keys, out):
    for key in keys:
        out.entity("File", key=key, evidence=key)


def _probe(widths, overlap, profile=None):
    with (
        TemporaryDirectory() as root,
        KnowledgeBase.open(root, ontology=Ontology.structural()) as kb,
    ):
        options = dict(
            parser=_emit,
            source_instance="ingest-history-probe",
            observed_at=datetime.now(UTC),
            limits=WriteLimits.for_large_document(),
        )
        for i, width in enumerate(widths):
            kb.ingest([f"{i}-{j}.py" for j in range(width)], revision_id=f"seed-{i}", **options)
        target = "0-0.py" if overlap else "new.py"
        with profile if profile is not None else nullcontext():
            started = perf_counter_ns()
            report = kb.ingest([target], revision_id="probe", **options)
            elapsed_ms = (perf_counter_ns() - started) / 1_000_000
        # Guard against comparing a skipped write with a successful one.
        if (report.entities, report.supports.new, report.supports.supported) != (
            1,
            int(not overlap),
            int(overlap),
        ):
            raise RuntimeError(f"Unexpected probe result: {report}")
        return elapsed_ms


def _counters(profile):
    stats = pstats.Stats(profile).stats
    result = {}
    for name in ("open_temporal_view", "_get_commit_cached", "decode_version", "copy_payload"):
        result[name] = sum(
            counts[1]
            for (file, _, func), counts in stats.items()
            if file.endswith("/gestaltdb/_graph/temporal_reads.py") and func == name
        )
    # cProfile sees both the entry and resumed exit of this one-yield generator.
    result["view_opens"] = result.pop("open_temporal_view") // 2
    # The full decoded-commit path no longer counts every verified slot on
    # 0.18.3. The two hot loops expose their actual prefix visits separately.
    from gestaltdb._graph.temporal_reads import TemporalReader

    for metric, method in (
        ("view_prefix_slots", "_visible_view_marker"),
        ("strict_miss_slots", "_strict_miss_has_member"),
    ):
        result[metric] = (
            sum(
                counts[1]
                for (file, _, func), counts in stats.items()
                if file.endswith("/gestaltdb/_graph/temporal_reads.py") and func == method
            )
            if hasattr(TemporalReader, method)
            else None
        )
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--repeats", type=int, default=5, help="Unprofiled trials per case (default: 5)"
    )
    args = cli.parse_args()
    if args.repeats < 1:
        cli.error("--repeats must be positive")
    native = distribution("gestaltdb")
    results = {}
    for name, (widths, overlap) in _CASES.items():
        samples = [_probe(widths, overlap) for _ in range(args.repeats)]
        profile = cProfile.Profile()
        _probe(widths, overlap, profile)
        results[name] = {
            "median_ms": round(median(samples), 2),
            "samples_ms": [round(value, 2) for value in samples],
            **_counters(profile),
        }
    print(
        json.dumps(
            {
                "synirmos_version": version("synirmos"),
                "gestaltdb_version": native.version,
                "gestaltdb_direct_url": json.loads(native.read_text("direct_url.json") or "null"),
                "cases": results,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
