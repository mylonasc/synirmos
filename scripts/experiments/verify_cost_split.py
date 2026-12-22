"""Split _verify_version's ~120 us/version into its parts. Run against the
corpus from read_floor_breakdown.py. uv run python
scripts/experiments/verify_cost_split.py"""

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
    store = GestaltGraphStore.open(GraphSettings(path=str(directory / "g")), run_id="verify")
    scope = full_scope(store, mappers, mappers[1].release_id("v1"))
    session = GestaltReadSessionFactory(store).open(scope)
    reader = session.reader

    versions = [*reader._view.iter_node_versions(), *reader._view.iter_edge_versions()]
    commits = {v.commit_id for v in versions}
    tables = {}
    for cid in commits:
        commit = reader._snapshot.temporal.get_temporal_commit(cid)
        tables[cid] = dict(commit.metadata["synirmos_graph"]["intents"])
    pairs = [(v, tables[v.commit_id][v.version_id]) for v in versions]
    raws = [raw for _v, raw in pairs]

    from synirmos.storage.backends.gestaltdb_writes import StoredWrite, _entity_json

    audits = [StoredWrite.model_validate_json(raw) for raw in raws]
    actuals = [v.node if hasattr(v, "node") else v.edge for v in versions]

    def entity_build() -> int:
        return sum(1 for a in audits if a.entity() is not None)

    def native_build() -> int:
        return sum(1 for a in audits if a.native() is not None)

    def json_actual() -> int:
        return sum(1 for e in actuals if _entity_json(e))

    n = len(audits)
    t_entity = timed(entity_build)
    t_native = timed(native_build)
    t_json = timed(json_actual)
    print(
        f"entity() {t_entity * 1000:7.1f} ms ({t_entity / n * 1e6:5.1f} us/v)\n"
        f"native() {t_native * 1000:7.1f} ms ({t_native / n * 1e6:5.1f} us/v)\n"
        f"_entity_json(actual) {t_json * 1000:7.1f} ms ({t_json / n * 1e6:5.1f} us/v)"
    )
    session.close()
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
