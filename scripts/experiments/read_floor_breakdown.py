"""#88 follow-up: how close is the whole-graph scan to the hardware floor?

Publishes the same matching corpus as ``scripts/benchmark_reads.py`` into a
persistent LMDB directory, then attributes scan cost across production code
paths (each stage = a real call on the same pinned session, timed):

  A raw LMDB byte scan (no decoding)            -> page-cache supply-rate floor
  B native discovery only (iterate versions,    -> version-envelope decode +
    no audit, no materialise)                      per-id grouping in native
  C B + audit decode+verify for every version   -> neutral StoredWrite audit
  D one-pass winner maps (both kinds)           -> selection bookkeeping
  E full reader.read()                          -> materialise + sort + paging
  F GraphOntologyContextProvider().select(...)  -> the 1.15 s number from #88

Plus micro-throughputs for the primitives that set the floor (SHA-256,
StoredWrite.model_validate_json on a real envelope) and store/byte counts.
This is a bounded diagnostic, not a capacity claim (#71 owns the SLO matrix).

Run: ``uv run python scripts/experiments/read_floor_breakdown.py [keep-dir]``
"""

from __future__ import annotations

import hashlib
import shutil
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmark_reads import (  # noqa: E402
    GestaltGraphStore,
    GestaltReadSessionFactory,
    GraphOntologyContextProvider,
    GraphSettings,
    full_scope,
    publish_workload,
)


def timed(fn, repeats: int) -> tuple[float, float, float]:
    samples = []
    for _ in range(repeats):
        started = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - started)
    return statistics.median(samples), min(samples), max(samples)


def main() -> int:
    keep = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/synirmos-floor-corpus")
    if keep.exists():
        shutil.rmtree(keep)
    keep.mkdir(parents=True)
    built = publish_workload(keep, sentences=150)
    built.pop("captured")
    mappers = built.pop("mappers")
    print(
        f"published: chunks={built['chunks']} publications={built['publication_count']} "
        f"evidence={built['evidence_records']} publish_s={built['publish_seconds']}"
    )

    store = GestaltGraphStore.open(GraphSettings(path=built["database"]), run_id="floor")
    scope = full_scope(store, mappers, built["activation_id"])
    session = GestaltReadSessionFactory(store).open(scope)
    reader = session.reader
    store_native = store._db.store

    def raw_scan() -> int:
        total = 0
        with store_native.env.begin() as txn:
            for sub in (store_native.nodes_db, store_native.edges_db, store_native.metadata_db):
                cursor = txn.cursor(sub)
                for key, value in cursor:
                    total += len(key) + len(value)
        return total

    def discovery() -> int:
        view = reader._view
        count = 0
        for _version in view.iter_node_versions():
            count += 1
        for _version in view.iter_edge_versions():
            count += 1
        return count

    def audit_all() -> int:
        view = reader._view
        count = 0
        for version in view.iter_node_versions():
            reader._audit(version)
            count += 1
        for version in view.iter_edge_versions():
            reader._audit(version)
            count += 1
        return count

    version_count = discovery()
    node_count = sum(1 for _ in reader._view.iter_node_versions())
    edge_count = version_count - node_count

    def selection() -> int:
        # Same request the whole-graph select builds, reused for the raw maps.
        from synirmos.core.context import ContextRequest

        request = ContextRequest(subject_id="floor:selection", scope=reader.scope)
        nodes, _evidence = reader._node_winner_maps(request)
        edges = reader._edge_winner_map()
        return len(nodes) + len(edges)

    def full_read() -> int:
        from synirmos.core.context import ContextRequest

        result = reader.read(ContextRequest(subject_id="floor:read", scope=reader.scope))
        return len(result.entities) + len(result.relationships) + len(result.evidence)

    def provider_select() -> int:
        GraphOntologyContextProvider().select(reader=reader)
        return 0

    stages = [
        ("A raw LMDB byte scan (no decode)", raw_scan),
        ("B native version discovery only", discovery),
        ("C B + audit decode+verify all versions", audit_all),
        ("D one-pass winner maps (nodes+edges)", selection),
        ("E full reader.read() (one pass both kinds)", full_read),
        ("F provider.select (the #88 scan path)", provider_select),
    ]

    repeats = 5
    print(f"\n=== scan stage attribution (seconds; median of {repeats}) ===")
    totals_bytes = raw_scan()
    for label, fn in stages:
        median, fastest, slowest = timed(fn, repeats)
        print(f"{label:44s} median={median:7.3f} min={fastest:7.3f} max={slowest:7.3f}")

    print(f"\nversions={version_count} (nodes={node_count} edges={edge_count})")
    print(f"lmdb value+key bytes scanned: {totals_bytes:,}")

    envelope = next(iter(reader._view.iter_node_versions()))
    audit = reader._audit(envelope)
    raw_audit = audit.model_dump_json().encode("utf-8")
    micro = 300
    started = time.perf_counter()
    for _ in range(micro):
        from synirmos.storage.backends.gestaltdb_writes import StoredWrite

        StoredWrite.model_validate_json(audit.model_dump_json())
    per_validate = (time.perf_counter() - started) / micro
    started = time.perf_counter()
    blob = raw_audit * 200
    for _ in range(20):
        hashlib.sha256(blob).digest()
    sha_rate = len(blob) * 20 / (time.perf_counter() - started)
    print(
        f"audit envelope json bytes ~{len(raw_audit):,}; model_validate_json ~{per_validate * 1e6:.0f} us"
    )
    print(f"sha256 throughput {sha_rate / 1e6:,.0f} MiB/s")

    session.close()
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
