"""S0B: uv run --extra rag python -m examples.onto_kg.measure_reference (Linux)."""

import json
import platform
import resource
from collections import Counter
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from gestaltdb.temporal_engine import TemporalEngine

from synirmos.core.budgets import BudgetLedger
from synirmos.core.contracts import json_fingerprint
from synirmos.core.models import Budgets
from synirmos.core.temporal import ReadPoint
from synirmos.embeddings.hybrid import IndexerConfig
from synirmos.facade import open_graph_store
from synirmos.governance import Synirmos
from synirmos.integrations.lancedb import LanceDBHybridIndex
from synirmos.retrieval.graph_hybrid import DEFAULT_PROJECTION, GraphHybridIndexer
from synirmos.retrieval.indexed import retrieve_indexed
from synirmos.storage.hybrid import HybridVectorGraphStore
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.ontology import ontology_bundle_profile
from synirmos.storage.readers import GestaltScopedReader

from . import reference_workloads as w
from .indexed_retrieval import FixtureEmbeddings


@contextmanager
def observe(counts):
    """Single-process instrumentation only; delegate every call to the real implementation."""
    read = GestaltScopedReader.read
    commit = TemporalEngine.commit_versions

    def counted_read(self, request):
        result = read(self, request)
        counts["read_calls"] += 1
        counts["returned_records"] += sum(
            len(group) for group in (result.entities, result.relationships, result.evidence)
        )
        return result

    def counted_commit(self, writes, **kwargs):
        batch = tuple(writes)
        result = commit(self, batch, **kwargs)
        counts["commits"] += 1
        counts["versions"] += len(batch)
        return result

    with (
        patch.object(GestaltScopedReader, "read", counted_read),
        patch.object(TemporalEngine, "commit_versions", counted_commit),
    ):
        yield


class CountedHash(FixtureEmbeddings):
    def __init__(self, counts):
        self.counts = counts

    def embed_documents(self, texts):
        self.counts["embedded_rows"] += len(texts)
        return [FixtureEmbeddings.embed_query(self, text) for text in texts]

    def embed_query(self, text):
        self.counts["embedded_queries"] += 1
        return super().embed_query(text)


def measure(root: Path) -> dict:
    counts = Counter()
    report = {}

    def sample(name, fn):
        start = perf_counter()
        with observe(counts):
            result = fn()
        report[name] = {**counts, "ms": round((perf_counter() - start) * 1000, 2)}
        counts.clear()
        return result

    for workload in (w.repository, w.technical, w.growing):
        sample(workload.__name__, lambda fn=workload: fn(root / fn.__name__))

    path = root / "indexed"
    release, docs = w.seed_technical(path)
    with (
        Synirmos.open(path) as kg,
        kg.session(
            ontology=release,
            access=w.access(w.APOLLO),
            known_at=ReadPoint(valid_time=w.AT, info_horizon=w.AT),
        ) as session,
    ):
        scope = session.scope

    config = IndexerConfig(
        provider="fixture",
        model="hash",
        model_revision="1",
        model_options_fingerprint=json_fingerprint({}),
        dimension=32,
        projection=DEFAULT_PROJECTION,
    )
    indexer = GraphHybridIndexer(config, LanceDBHybridIndex, CountedHash(counts))
    ledger = BudgetLedger(Budgets())
    with open_graph_store(
        path, profile=ontology_bundle_profile(), run_id="s0", reopen=True
    ) as graph:
        owner = HybridVectorGraphStore(graph, root / "index", indexer)
        generation = sample("build", lambda: owner.build(scope, ledger))
        sample("repeat_build", lambda: owner.build(scope, ledger))
        with owner.open_candidates(scope, generation.generation_id, ledger=ledger) as view:
            provider = GraphOntologyContextProvider()

            def ask():
                return retrieve_indexed(w.QUERY, candidates=view, ontology=provider, top_k=1)

            expected = docs[w.APOLLO, "guide"].chunks[0].occurrence_id
            results = [sample(f"query{i}", ask) for i in range(6)]
            report["warm_median_ms"] = median(report[f"query{i}"]["ms"] for i in range(1, 6))
            report["hits_at_one"] = sum(r["chunk_ids"] == [expected] for r in results)
            report["correct_quotes"] = sum(w.quotes(r) == [w.GUIDE] for r in results)
            report["quote_words"] = [len(q.split()) for q in w.quotes(results[0])]
    return report


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        report = measure(Path(tmp))
    report["python"] = platform.python_version()
    report["packages"] = {name: version(name) for name in ("gestaltdb", "lancedb")}
    report["peak_rss"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(json.dumps(report, indent=2))
