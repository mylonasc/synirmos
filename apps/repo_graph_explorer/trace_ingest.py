"""Run with python -m apps.repo_graph_explorer.trace_ingest. No checkout required."""

import cProfile
import pstats
from contextlib import nullcontext
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from synirmos import KnowledgeBase, Ontology
from synirmos.core.graph import WriteLimits


def emit(keys, out):
    for key in keys:
        out.entity("File", key=key, evidence=key)


def probe(widths, overlap, profile):
    """Keep the measured operation one File; vary only the preceding commits and ID reuse."""
    with (
        TemporaryDirectory() as root,
        KnowledgeBase.open(Path(root), ontology=Ontology.structural()) as kb,
    ):
        options = dict(
            parser=emit,
            source_instance="trace",
            observed_at=datetime.now(UTC),
            limits=WriteLimits.for_large_document(),
        )
        for i, width in enumerate(widths):
            keys = [f"{i}-{j}.py" for j in range(width)]
            kb.ingest(keys, revision_id=f"seed-{i}", **options)
        key = "0-0.py" if overlap else "new.py"
        start = perf_counter()
        with profile:
            kb.ingest([key], revision_id="probe", **options)
        return (perf_counter() - start) * 1000


def main():
    print("GestaltDB", version("gestaltdb"), "unprofiled median; nested cProfile ms/calls")
    stages = {
        "ingest.py": ["ingest", "_ontology_binding"],
        "enrichment.py": ["parse_enriched", "map_enrichment"],
        "kb.py": ["_read_at"],
        "local_supports.py": ["merge_supports"],
        "gestaltdb_writes.py": ["write", "_fresh", "destination", "_publish"],
        "temporal_reads.py": [
            "open_temporal_view",
            "system_horizon",
            "get_commit",
            "get_versions_through_batch",
            "decode_version",
            "copy_payload",
        ],
        "kvstores.py": ["get_metadata"],
    }
    cases = [(1,), (1,) * 16, (32,), (128,), (128, 1)]
    # Hold both the target and latest commit small; vary only unrelated history.
    cases.extend((1,) + (2,) * n + (1,) for n in (0, 8, 32))
    for widths in cases:
        for overlap in (False, True):
            times = [probe(widths, overlap, nullcontext()) for _ in range(3)]
            profile = cProfile.Profile()
            probe(widths, overlap, profile)
            stats = pstats.Stats(profile)
            print(f"{widths} overlap={overlap} {median(times):.2f} ms")
            for module, names in stages.items():
                for name in names:
                    rows = [
                        v
                        for (path, _, fn), v in stats.stats.items()
                        if path.endswith("/" + module) and fn == name
                    ]
                    if rows:
                        print(
                            f"  {name:28} {sum(r[3] for r in rows) * 1000:8.2f} ms"
                            f" {sum(r[1] for r in rows):8d} calls"
                        )


if __name__ == "__main__":
    main()
