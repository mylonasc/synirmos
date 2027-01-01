"""Measure warm ABox retrieval on the offline botanical fixture (#231)."""

from __future__ import annotations

import argparse
import cProfile
import json
import pstats
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from examples.plant_ontology.baselines import load_ci_fixture, seed_botanical_abox
from synirmos import KnowledgeBase
from synirmos.embeddings.hash import HashEmbeddings

QUERY = "floral meristem specimen 10 develops from inflorescence meristem"


def _sample(search, repeats: int) -> dict:
    search()  # warm caches and exclude the first query
    timings = []
    for _ in range(repeats):
        start = perf_counter()
        search()
        timings.append((perf_counter() - start) * 1000)
    with cProfile.Profile() as profile:
        result = search()
    graph = getattr(result, "graph_context", result)
    if graph is None or not graph.entities:
        raise RuntimeError("benchmark requires non-empty ABox hydration")
    stats = pstats.Stats(profile).stats
    names = {
        "readers.py": (
            "_node_winners_batch",
            "_edge_winners_batch",
            "_node_winner",
            "_audit_intents",
        ),
        "local.py": ("hydrate",),
        "temporal_reads.py": (
            "open_temporal_view",
            "_get_commit_cached",
            "decode_version",
            "copy_payload",
        ),
    }
    return {
        "median_ms": round(median(timings), 2),
        "samples_ms": [round(value, 2) for value in timings],
        "entities": len(graph.entities),
        "relationships": len(graph.relations),
        "work": {
            func: {"calls": counts[1], "cumulative_ms": round(counts[3] * 1000, 2)}
            for (file, _, func), counts in stats.items()
            if func in names.get(Path(file).name, ())
        },
    }


def run(root: Path, specimens: int, repeats: int) -> dict:
    ontology = load_ci_fixture()["ontology"]
    embedder = HashEmbeddings(dimension=64)
    with KnowledgeBase.open(root, ontology=ontology, embeddings=embedder) as kb:
        seed_botanical_abox(kb, specimens, at=datetime(2026, 6, 1, 12, tzinfo=UTC))
        kb.sync_index()
        kb.sync_ontology_index()
        service = kb.search_service()
        return {
            "gestaltdb": version("gestaltdb"),
            "specimens": specimens,
            "search_graph": _sample(lambda: service.search_graph(QUERY, hops=1), repeats),
            "search_context": _sample(lambda: service.search_context(QUERY, hops=1), repeats),
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--specimens", type=int, default=1000)
    parser.add_argument("--repeats", type=int, default=7)
    args = parser.parse_args()
    if args.specimens < 1 or args.repeats < 1:
        parser.error("--specimens and --repeats must be positive")
    with TemporaryDirectory() as root:
        print(json.dumps(run(Path(root), args.specimens, args.repeats), indent=2))


if __name__ == "__main__":
    main()
