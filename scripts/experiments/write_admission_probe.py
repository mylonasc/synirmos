"""Isolate writer admission from parser, support merging and hybrid indexing (#248)."""

from __future__ import annotations

import argparse
import cProfile
import json
import os
import pstats
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from synirmos.core.graph import (
    EntityWrite,
    GraphWriteBatch,
    RelationshipWrite,
    VersionIntent,
    Visibility,
    WriteContext,
    WriteLimits,
)
from synirmos.core.models import GraphSettings
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.document import PART_OF, document_profile


@dataclass(frozen=True)
class Case:
    seed_width: int
    seed_batches: int = 1
    new_node: bool = False
    endpoints: int = 0


CASES = {
    "one-existing": Case(1),
    "medium-new": Case(32, new_node=True),
    "wide-new": Case(512, new_node=True),
    "wide-existing": Case(512),
    "deep-existing": Case(1, seed_batches=16),
    "shared-endpoints": Case(512, endpoints=2),
    "distinct-endpoints": Case(512, endpoints=8),
}


def run(case: Case, profile: cProfile.Profile | None = None) -> float:
    at = datetime.now(UTC)
    visibility = Visibility(
        source_instance="probe:write-admission",
        collection_ids=("collection:write-admission",),
        timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
    )
    graph_profile = document_profile()
    limits = WriteLimits.for_large_document()
    context = WriteContext(
        run_id="run:write-admission-probe",
        operation_id="operation:write-admission-probe",
        mapping=graph_profile.mapping,
        profile_fingerprint=graph_profile.fingerprint,
    )

    def node(n: int, revision: int) -> EntityWrite:
        return EntityWrite(
            entity_id=f"document:{n}",
            labels=("Document",),
            visibility=visibility,
            intent=VersionIntent(version_key=f"node:{n}:rev:{revision}"),
        )

    def edge(n: int) -> RelationshipWrite:
        start = (n * 2) % case.endpoints
        return RelationshipWrite(
            relationship_id=f"relation:{n}",
            source_id=f"document:{start}",
            target_id=f"document:{start + 1}",
            predicate_id=PART_OF,
            visibility=visibility,
            intent=VersionIntent(version_key=f"edge:{n}"),
        )

    with (
        TemporaryDirectory() as root,
        GestaltGraphStore.create(
            GraphSettings(path=root), run_id=context.run_id, node_indexes=("prov_run_id",)
        ) as store,
    ):
        writer = store.writer(profile=graph_profile, limits=limits)
        for revision in range(case.seed_batches):
            writer.write(
                GraphWriteBatch(
                    context=context,
                    limits=limits,
                    entities=tuple(node(n, revision) for n in range(case.seed_width)),
                )
            )
        probe = GraphWriteBatch(
            context=context,
            limits=limits,
            entities=()
            if case.endpoints
            else (node(case.seed_width if case.new_node else 0, case.seed_batches),),
            relationships=tuple(edge(n) for n in range(4)) if case.endpoints else (),
        )
        with profile if profile is not None else nullcontext():
            start = perf_counter()
            writer.write(probe)
            elapsed_ms = (perf_counter() - start) * 1000
        if store._db.temporal.sequence()[0] != case.seed_batches + 1:
            raise RuntimeError("Expected one new temporal commit")
        return elapsed_ms


def breakdown(profile: cProfile.Profile) -> dict:
    stats = pstats.Stats(profile).stats

    def metric(file: str, method: str, caller: str | None = None) -> dict:
        totals = [
            counts
            for (path, _, name), counts in stats.items()
            if path.endswith("/" + file) and name == method
        ]
        rows = (
            [row[1:4] for row in totals]
            if caller is None
            else [
                row[1:4]
                for total in totals
                for (_, _, name), row in total[4].items()
                if name == caller
            ]
        )
        return {
            "calls": sum(row[0] for row in rows),
            "cumulative_ms": round(sum(row[2] for row in rows) * 1000, 2),
        }

    return {
        "retry_lookup": metric("temporal_engine.py", "get_versions_through_batch", "_fresh"),
        "strict_miss_slots": metric("temporal_reads.py", "_strict_miss_has_member")["calls"],
        "destination_prefetch": metric("gestaltdb_writes.py", "prefetch_destinations", "_fresh"),
        "endpoint_prefetch": metric("gestaltdb_writes.py", "prefetch_destinations", "_endpoints"),
        "audit": metric("gestaltdb_writes.py", "audit"),
        "commit_metadata": metric("temporal_engine.py", "get_temporal_commit_metadata"),
        "horizon_resolution": metric("temporal_reads.py", "system_horizon", "_stream"),
        "native_version_decodes": metric("temporal_reads.py", "decode_version")["calls"],
        "publish": metric("gestaltdb_writes.py", "_publish"),
    }


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--repeats", type=int, default=5)
    args = cli.parse_args()
    if args.repeats < 1:
        cli.error("--repeats must be positive")
    results = {}
    for name, case in CASES.items():
        samples = [run(case) for _ in range(args.repeats)]
        profile = cProfile.Profile()
        run(case, profile)
        results[name] = {"median_ms": round(median(samples), 2), **breakdown(profile)}
    print(
        json.dumps(
            {
                "gestaltdb": version("gestaltdb"),
                "writer_catalog": os.getenv("GESTALTDB_EXPERIMENTAL_TEMPORAL_CATALOG"),
                "cases": results,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
