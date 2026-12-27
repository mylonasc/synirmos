"""S9B before/after comparison: S0 frozen baseline vs S9 KnowledgeBase workloads.

Run with: ``uv run --extra rag python -m examples.onto_kg.measure_s9_comparison``
"""

from __future__ import annotations

import ast
import json
import platform
import resource
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from synirmos import KnowledgeBase, Pipeline
from synirmos.embeddings.hash import HashEmbeddings

from . import measure_reference as s0_measure
from . import reference_workloads as s0_workloads
from . import s0_migrated as s9_workloads

ROOT = Path(__file__).resolve().parents[2]
GOVERNANCE_NAMES = frozenset(
    {
        "Synirmos",
        "KnowledgeStore",
        "KnowledgePublisher",
        "WritePolicy",
        "TrustedAccess",
        "StagingStore",
        "ReviewDecision",
        "SqliteJobQueue",
        "JobDispatcher",
    }
)


class _CountedHashEmbeddings(HashEmbeddings):
    def __init__(self, counts: Counter, *, dimension: int = 32) -> None:
        super().__init__(dimension=dimension)
        self._counts = counts

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self._counts["embedded_rows"] += len(texts)
        return super().embed_documents(texts)

    def embed_query(self, text: str) -> list[float]:
        self._counts["embedded_queries"] += 1
        return super().embed_query(text)


def _count_user_code_lines(path: Path) -> dict[str, object]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                imports.add(alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
    non_empty_code = [
        line for line in source.splitlines() if line.strip() and not line.lstrip().startswith("#")
    ]
    return {
        "file": path.relative_to(ROOT).as_posix(),
        "total_nonblank_lines": len(non_empty_code),
        "governance_objects": sorted(imports & GOVERNANCE_NAMES),
    }


def measure_s9(root: Path) -> dict:
    counts: Counter = Counter()
    report: dict = {}

    def sample(name: str, fn):
        start = perf_counter()
        with s0_measure.observe(counts):
            result = fn()
        report[name] = {**counts, "ms": round((perf_counter() - start) * 1000, 2)}
        counts.clear()
        return result

    repo_out = sample("repository", lambda: s9_workloads.repository(root / "repository"))
    tech_out = sample("technical", lambda: s9_workloads.technical(root / "technical"))
    grow_out = sample("growing", lambda: s9_workloads.growing(root / "growing"))

    # Indexed technical benchmark matching S0B (fresh build, repeat sync, 6 warm queries, incremental edit).
    ontology = s9_workloads._service_ontology()
    embedder = _CountedHashEmbeddings(counts, dimension=32)
    pipeline = Pipeline(extractor=s9_workloads._technical_extractor, context="structural")
    kb_path = root / "indexed"
    with KnowledgeBase.open(kb_path, ontology=ontology, embeddings=embedder) as kb:
        kb.ingest_text(
            s0_workloads.GUIDE,
            key="apollo-guide",
            metadata={"project": "Apollo"},
            pipeline=pipeline,
        )
        kb.ingest_text(
            "Jane Smith maintains the scheduler.",
            key="apollo-other",
            metadata={"project": "Apollo"},
            pipeline=pipeline,
        )
        kb.ingest_text(
            "Gateway Keycloak Gateway Keycloak. Gateway no longer uses Keycloak.",
            key="hermes-guide",
            metadata={"project": "Hermes"},
            pipeline=pipeline,
        )
        sample("build", kb.sync_index)
        sample("repeat_sync", kb.sync_index)

        def ask():
            return kb.retrieve(
                s0_workloads.QUERY,
                mode="hybrid",
                top_k=1,
                hops=1,
                filters={"project": "Apollo"},
                entity_types=["Component"],
                include_subclasses=True,
                reasoning=True,
                max_tokens=600,
            )

        answers = [sample(f"query{i}", ask) for i in range(6)]
        report["warm_median_ms"] = median(report[f"query{i}"]["ms"] for i in range(1, 6))
        report["hits_at_one"] = sum(
            any(c.quote and s0_workloads.GUIDE in c.quote for c in ans.citations) for ans in answers
        )
        report["inferred_supports"] = sum(
            any(inf.predicate == "SUPPORTS" for inf in ans.inferences) for ans in answers
        )
        report["estimated_tokens"] = answers[0].diagnostics.estimated_tokens

        # Incremental 1-file edit sync cost (S7).
        kb.ingest_text(
            "Vault rotates signing keys for Apollo.",
            key="apollo-vault",
            metadata={"project": "Apollo"},
        )
        sample("incremental_sync", kb.sync_index)
        report["incremental_last_sync"] = {
            "mode": kb.last_sync.mode if kb.last_sync else None,
            "embedded_items": kb.last_sync.embedded_items if kb.last_sync else None,
            "reused_vectors": kb.last_sync.reused_vectors if kb.last_sync else None,
        }

    report["outcomes"] = {
        "repository_merge_to_symbol": len(repo_out["merge_to_symbol"]),
        "technical_inferences": len(tech_out["inferences"]),
        "technical_people": tech_out["people"],
        "growing_replay_embedded_rows": grow_out["replay_embedded_rows"],
        "growing_after_jsmith_quotes": grow_out["after_jsmith_quotes"],
    }
    return report


def run() -> dict:
    with TemporaryDirectory(prefix="synirmos-s9-compare-") as tmp:
        root = Path(tmp)
        s0_report = s0_measure.measure(root / "s0")
        s9_report = measure_s9(root / "s9")

    ordinary_examples = [
        _count_user_code_lines(ROOT / rel)
        for rel in (
            "examples/onto_kg/simple_ontology.py",
            "examples/onto_kg/local_workspace.py",
            "examples/onto_kg/custom_enrichment.py",
            "examples/onto_kg/extract_pipeline.py",
            "examples/onto_kg/agent_context.py",
            "examples/onto_kg/context_ingestion.py",
            "examples/onto_kg/incremental_sync.py",
            "examples/onto_kg/s0_migrated.py",
        )
    ]
    return {
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "packages": {name: version(name) for name in ("gestaltdb", "lancedb")},
            "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "model_mode": "synthetic/offline-hash-and-deterministic-extractors (zero live calls)",
        },
        "s0_baseline": s0_report,
        "s9_migrated": s9_report,
        "ordinary_examples": ordinary_examples,
    }


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
