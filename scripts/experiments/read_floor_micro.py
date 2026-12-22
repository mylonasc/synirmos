"""Split the audit-stage cost into decode / verify / materialise parts.

Run: uv run python scripts/experiments/read_floor_micro.py [corpus-dir]
Assumes the corpus published by read_floor_breakdown.py.
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmark_reads import (  # noqa: E402
    GestaltGraphStore,
    GestaltReadSessionFactory,
    GraphSettings,
    full_scope,
)


def timed(fn, repeats: int = 7) -> float:
    samples = []
    for _ in range(repeats):
        started = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - started)
    return statistics.median(samples)


def main() -> int:
    directory = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/synirmos-floor-corpus")
    from benchmark_reads import build_mappers

    mappers = build_mappers()[:3]
    store = GestaltGraphStore.open(GraphSettings(path=str(directory / "g")), run_id="micro")
    activation = mappers[1].release_id("v1")
    scope = full_scope(store, mappers, activation)
    session = GestaltReadSessionFactory(store).open(scope)
    reader = session.reader

    versions = [*reader._view.iter_node_versions(), *reader._view.iter_edge_versions()]
    commits = sorted({v.commit_id for v in versions})
    tables: dict[int, dict[str, str]] = {}
    for cid in commits:
        commit = reader._snapshot.temporal.get_temporal_commit(cid)
        tables[cid] = dict(commit.metadata["synirmos_graph"]["intents"])
    pairs = [(v, tables[v.commit_id][v.version_id]) for v in versions]
    raws = [raw for _v, raw in pairs]
    total_raw = sum(len(r) for r in raws)
    print(f"versions={len(versions)} audit bytes={total_raw:,}")

    from synirmos.storage.backends.gestaltdb_writes import StoredWrite, _verify_version
    from synirmos.storage.readers import _materialize

    def decode_only() -> int:
        return sum(1 for r in raws if json.loads(r))

    def validate_only() -> int:
        return sum(1 for r in raws if StoredWrite.model_validate_json(r))

    def validate_verify() -> int:
        count = 0
        for version, raw in pairs:
            _verify_version(StoredWrite.model_validate_json(raw), version)
            count += 1
        return count

    def verify_only() -> int:
        audits = [StoredWrite.model_validate_json(r) for r in raws]
        count = 0
        for audit, version in zip(audits, versions, strict=True):
            _verify_version(audit, version)
            count += 1
        return count

    audits = [StoredWrite.model_validate_json(r) for r in raws]
    nodes = [a for a in audits if a.kind == "node"]

    def materialize() -> int:
        return sum(1 for a in nodes if _materialize(a, a.version_id) is not None)

    decode = timed(decode_only)
    validate = timed(validate_only)
    full_verify = timed(validate_verify)
    v_only = timed(verify_only)
    mat = timed(materialize)
    print(
        f"json.loads only:          {decode * 1000:7.1f} ms total ({decode / len(versions) * 1e6:5.1f} us/v)"
    )
    print(
        f"StoredWrite validate:     {validate * 1000:7.1f} ms total ({validate / len(versions) * 1e6:5.1f} us/v)"
    )
    print(f"validate + verify:        {full_verify * 1000:7.1f} ms total")
    print(
        f"verify only (warm obj):   {v_only * 1000:7.1f} ms total ({v_only / len(versions) * 1e6:5.1f} us/v)"
    )
    print(
        f"_materialize x{len(nodes)}:      {mat * 1000:7.1f} ms total ({mat / len(nodes) * 1e6:5.1f} us/rec)"
    )

    session.close()
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
