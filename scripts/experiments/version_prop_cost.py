"""Probe: how expensive is reading the native version properties that
_verify_version compares? Run on the read_floor_breakdown corpus."""

from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmark_reads import (  # noqa: E402
    GestaltGraphStore,
    GestaltReadSessionFactory,
    GraphSettings,
    build_mappers,
    full_scope,
)


def timed(fn, repeats: int = 9) -> float:
    samples = []
    for _ in range(repeats):
        started = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - started)
    return statistics.median(samples)


def main() -> int:
    directory = Path("/tmp/synirmos-floor-corpus")
    mappers = build_mappers()[:3]
    store = GestaltGraphStore.open(GraphSettings(path=str(directory / "g")), run_id="props")
    scope = full_scope(store, mappers, mappers[1].release_id("v1"))
    session = GestaltReadSessionFactory(store).open(scope)
    reader = session.reader
    versions = [*reader._view.iter_node_versions(), *reader._view.iter_edge_versions()]
    n = len(versions)

    def props() -> int:
        total = 0
        for v in versions:
            total += len(v.version_id) + len(v.logical_id)
            total += len(v.operation) + len(str(v.valid))
            total += len(str(v.horizons)) + len(str(v.supersedes_version_id))
            total += len(str(v.reason)) + v.commit_id
            node = v.node if hasattr(v, "node") else v.edge
            total += len(node.properties)
        return total

    def identity_only() -> int:
        return sum(len(v.version_id) + len(v.logical_id) + v.commit_id for v in versions)

    t_all = timed(props)
    t_id = timed(identity_only)
    print(f"all compared props: {t_all * 1000:7.1f} ms ({t_all / n * 1e6:5.1f} us/v)")
    print(f"identity props only: {t_id * 1000:7.1f} ms ({t_id / n * 1e6:5.1f} us/v)")
    session.close()
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
