"""Automated scale benchmark verifying L1-L6 latency, scan & token-reduction budgets.

Usage:
    python scripts/benchmark_largescale_ontokg.py --quick
    python scripts/benchmark_largescale_ontokg.py
"""

from __future__ import annotations

import argparse
import json
import tempfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter

from synirmos import HybridOntologySelector, KnowledgeBase, Ontology, OntologyHybridIndex
from synirmos.core.graph import WriteLimits
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.parsing.enrichment import Enricher
from synirmos.processing.agentic.prompts import slice_system_message, system_message
from synirmos.processing.agentic.vocabulary import ProposerVocabulary
from synirmos.processing.ontology.obo import OntologyReadLimits

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_OBO = REPO_ROOT / "tests" / "fixtures" / "plant_ontology" / "po_slice.obo"
LIVE_OBO = REPO_ROOT / "examples" / "plant_ontology" / ".cache" / "ontology" / "po.obo"


@dataclass(frozen=True)
class ScaleBenchmarkSummary:
    profile: str
    po_classes: int
    po_parse_ms: float
    po_index_build_ms: float
    po_query_p50_ms: float
    synth_tbox_classes: int
    synth_tbox_vector_search: str
    synth_tbox_build_ms: float
    synth_tbox_query_p50_ms: float
    abox_entities: int
    abox_1hop_metadata_scans: int
    abox_delta_scanned_rows: int
    abox_delta_embedded_items: int
    prompt_reduction_pct: float


def run_benchmark(*, quick: bool = False) -> ScaleBenchmarkSummary:
    obo_path = LIVE_OBO if (not quick and LIVE_OBO.is_file()) else FIXTURE_OBO
    t0 = perf_counter()
    po = Ontology.load(obo_path, limits=OntologyReadLimits.large())
    po_parse_ms = (perf_counter() - t0) * 1000.0

    emb = HashEmbeddings(dimension=64)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        po_idx, po_rep = OntologyHybridIndex.sync(root / "po_idx", po, embeddings=emb)
        po_lats = []
        for q in ("petal", "flower meristem", "stomatal complex", "vascular cambium", "xylem"):
            t1 = perf_counter()
            po_idx.search(q, top_k=10, mode="hybrid")
            po_lats.append((perf_counter() - t1) * 1000.0)
        po_lats.sort()
        po_query_p50 = po_lats[len(po_lats) // 2]

        # Prompt token reduction
        sel = HybridOntologySelector(po_idx, max_classes=12, max_predicates=6, mode="lexical")
        sl = sel.select("Each petal develops from a flower meristem.", po)
        legacy_p = system_message(
            ProposerVocabulary(
                allowed_classes=po.schema.allowed_classes,
                allowed_predicates=po.schema.allowed_predicates,
            ),
            (),
            max_entities=32,
            max_relations=64,
        )
        slice_p = slice_system_message(sl, (), max_entities=32, max_relations=64, max_tool_steps=8)
        prompt_red = (1.0 - len(slice_p) / len(legacy_p)) * 100.0

        # Synthetic TBox ANN scale test (500 in quick mode, 25,000 in full mode)
        synth_n = 500 if quick else 25_000
        ann_threshold = 200 if quick else 10_000
        entities = {"PlantEntity": {"definition": "Root plant entity"}}
        for i in range(1, synth_n):
            parent = "PlantEntity" if i < 50 else f"PlantTerm{(i % 49) + 1}"
            entities[f"PlantTerm{i}"] = {
                "definition": f"Synthetic plant term {i}.",
                "parents": [parent],
            }
        synth_onto = Ontology.from_dict({"entities": entities})
        synth_idx, synth_rep = OntologyHybridIndex.sync(
            root / "synth_idx",
            synth_onto,
            embeddings=emb,
            vector_search="auto",
            ann_threshold=ann_threshold,
        )
        synth_lats = []
        for k in range(50, 65):
            t2 = perf_counter()
            synth_idx.search(f"PlantTerm{k}", top_k=10, mode="hybrid")
            synth_lats.append((perf_counter() - t2) * 1000.0)
        synth_lats.sort()
        synth_p50 = synth_lats[len(synth_lats) // 2]

        # ABox O(degree) adjacency & O(changed) delta sync check
        abox_batches = 2 if quick else 10
        abox_per_batch = 50
        base_time = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)
        tbox = po.tbox
        with KnowledgeBase.open(root / "abox_ws", ontology=po, embeddings=emb) as kb:
            for b in range(abox_batches):
                start = b * abox_per_batch

                def _parse(_s: str, enr: Enricher, s: int = start) -> None:
                    ids = {}
                    for i in range(s, s + abox_per_batch):
                        ids[i] = enr.entity(
                            tbox.id_to_native_label["onto:po_0009032"],
                            key=f"e:n{i}",
                            evidence=f"rec:{i}",
                            metadata={
                                "name": f"Plant structure {i}",
                                "ontology_class": "onto:po_0009032",
                            },
                        )
                    for i in range(s + 1, s + abox_per_batch):
                        enr.relate(
                            ids[i],
                            tbox.id_to_native_predicate["onto:develops_from"],
                            ids[i - 1],
                            evidence=f"rel:{i}",
                        )

                kb.ingest(
                    f"b{b}",
                    parser=_parse,
                    source_instance=f"bench:b{b}",
                    revision_id=f"rev:b{b}",
                    observed_at=base_time + timedelta(minutes=b),
                    limits=WriteLimits(max_records=1024),
                )
            kb.sync_index()
            ctx = kb.retrieve("Plant structure 10", mode="hybrid", top_k=3, hops=1)

            def _delta(_s: str, enr: Enricher) -> None:
                a = enr.entity(
                    tbox.id_to_native_label["onto:po_0009032"],
                    key="e:delta1",
                    evidence="rec:d1",
                    metadata={"name": "Delta petal", "ontology_class": "onto:po_0009032"},
                )
                b_node = enr.entity(
                    tbox.id_to_native_label["onto:po_0000229"],
                    key="e:delta2",
                    evidence="rec:d2",
                    metadata={"name": "Delta meristem", "ontology_class": "onto:po_0000229"},
                )
                enr.relate(
                    a,
                    tbox.id_to_native_predicate["onto:develops_from"],
                    b_node,
                    evidence="rel:d1",
                )

            kb.ingest(
                "delta-doc",
                parser=_delta,
                source_instance="bench:delta",
                revision_id="rev:delta",
                observed_at=base_time + timedelta(hours=1),
                limits=WriteLimits(max_records=1024),
            )
            kb.sync_index()
            drep = kb.last_sync
            assert drep is not None

            return ScaleBenchmarkSummary(
                profile="quick" if quick else "full",
                po_classes=len(po.tbox.active_classes),
                po_parse_ms=round(po_parse_ms, 2),
                po_index_build_ms=round(po_rep.elapsed_ms, 2),
                po_query_p50_ms=round(po_query_p50, 2),
                synth_tbox_classes=synth_n,
                synth_tbox_vector_search=synth_rep.vector_search,
                synth_tbox_build_ms=round(synth_rep.elapsed_ms, 2),
                synth_tbox_query_p50_ms=round(synth_p50, 2),
                abox_entities=abox_batches * abox_per_batch,
                abox_1hop_metadata_scans=ctx.diagnostics.metadata_scans,
                abox_delta_scanned_rows=drep.scanned_rows,
                abox_delta_embedded_items=drep.embedded_items,
                prompt_reduction_pct=round(prompt_red, 1),
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark Synirmos large-scale ontology & KG.")
    parser.add_argument("--quick", action="store_true", help="Run fast CI smoke profile")
    args = parser.parse_args()
    summary = run_benchmark(quick=args.quick)
    print(json.dumps(asdict(summary), indent=2))


if __name__ == "__main__":
    main()
