"""Deterministic L0 baseline probes for Epic #218 (Large-Scale Ontologies & KGs).

Measures current pre-refactor limits and scaling curves across:
1. Ontology ingestion (.obo refusal, OWL existential restriction refusal, 1 MiB cap).
2. Ontology compilation & per-query reasoning overhead (50 -> 2,000+ classes).
3. Extractor prompt/window explosion (GLiNER-Relex label words vs. 1024-word window;
   JERE system prompt tokens at 20 -> 2,000 classes).
4. ABox prior-context scans (context="graph" vs. "hybrid") and incremental sync_index()
   table-rewrite amplification as graph size grows.
"""

from __future__ import annotations

import json
import tempfile
import tracemalloc
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Any

from synirmos import KnowledgeBase, Ontology
from synirmos.core.graph import WriteLimits
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.extraction.gliner_relex import RELEX_WINDOW_WORDS, GlinerRelexExtractor
from synirmos.extraction.prior_context import select_prior_context
from synirmos.parsing.enrichment import Enricher
from synirmos.processing.agentic.prompts import system_message
from synirmos.processing.agentic.vocabulary import ProposerVocabulary
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.rdf import RDFReadLimits, import_ontology_document
from synirmos.retrieval.reasoning import compile_reasoning_plan, resolve_entity_types

from .fetch_corpus import DEFAULT_CACHE_DIR

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "plant_ontology"


@dataclass(frozen=True)
class IngestionProbeRow:
    case: str
    input_bytes: int
    succeeded: bool
    error_type: str | None
    message: str


@dataclass(frozen=True)
class CompilationScaleRow:
    num_classes: int
    from_dict_ms: float
    compile_schema_ms: float
    native_compile_ms: float
    per_query_reasoning_ms: float
    peak_kib: float


@dataclass(frozen=True)
class ExtractorScaleRow:
    num_classes: int
    gliner_init_ms: float
    gliner_label_words: int
    relex_window_pct: float
    jere_prompt_chars: int
    jere_est_tokens: int


@dataclass(frozen=True)
class ABoxScaleRow:
    entity_count: int
    total_index_rows: int
    single_doc_sync_ms: float
    sync_written_rows: int
    sync_reused_vectors: int
    sync_embedded_items: int
    prior_graph_ms: float
    prior_hybrid_ms: float
    retrieve_hybrid_ms: float
    retrieve_metadata_scans: int


def load_ci_fixture(fixture_dir: Path = FIXTURE_DIR) -> dict[str, Any]:
    """Load the committed deterministic offline Plant Ontology CI fixture."""
    po_slice = json.loads((fixture_dir / "po_slice.json").read_text(encoding="utf-8"))
    excerpts = json.loads((fixture_dir / "excerpts.json").read_text(encoding="utf-8"))["excerpts"]
    gold = json.loads((fixture_dir / "gold.json").read_text(encoding="utf-8"))
    obo_path = fixture_dir / "po_slice.obo"
    return {
        "po_slice": po_slice,
        "ontology": Ontology.from_dict(po_slice["ontology_dict"]),
        "obo_path": obo_path,
        "excerpts": excerpts,
        "gold": gold,
    }


def build_synthetic_po_dict(num_classes: int) -> dict[str, Any]:
    """Build a deterministic Plant-Ontology-shaped hierarchy with ``num_classes`` classes."""
    if num_classes < 4:
        raise ValueError("num_classes must be >= 4")
    entities: dict[str, dict[str, Any]] = {
        "onto:po_0025131": {
            "name": "plant anatomical entity",
            "definition": "Root class for plant anatomical structures.",
        },
        "onto:po_0009012": {
            "name": "plant structure development stage",
            "definition": "Root class for plant developmental stages.",
        },
    }
    anatomy_count = max(2, int(num_classes * 0.8))
    stage_count = num_classes - anatomy_count - 2

    # Build a balanced branching hierarchy (branching factor 6) under anatomy & stage roots
    anatomy_ids = ["onto:po_0025131"]
    for idx in range(anatomy_count):
        cid = f"onto:po_a{idx:05d}"
        parent = anatomy_ids[idx // 6]
        entities[cid] = {
            "name": f"plant anatomical structure {idx}",
            "definition": f"Synthetic plant anatomical term {idx} descending from {parent}.",
            "parent_ids": [parent],
            "aliases": [f"po alias a{idx}"],
        }
        anatomy_ids.append(cid)

    stage_ids = ["onto:po_0009012"]
    for idx in range(stage_count):
        cid = f"onto:po_s{idx:05d}"
        parent = stage_ids[idx // 6]
        entities[cid] = {
            "name": f"plant development stage {idx}",
            "definition": f"Synthetic plant developmental stage {idx} descending from {parent}.",
            "parent_ids": [parent],
            "aliases": [f"po alias s{idx}"],
        }
        stage_ids.append(cid)

    relations: dict[str, dict[str, Any]] = {
        "onto:part_of": {
            "name": "part of",
            "domains": ["onto:po_0025131"],
            "ranges": ["onto:po_0025131"],
            "transitive": True,
            "inverse_of": "onto:has_part",
        },
        "onto:has_part": {
            "name": "has part",
            "domains": ["onto:po_0025131"],
            "ranges": ["onto:po_0025131"],
            "transitive": True,
            "inverse_of": "onto:part_of",
        },
        "onto:develops_from": {
            "name": "develops from",
            "domains": ["onto:po_0025131"],
            "ranges": ["onto:po_0025131"],
            "transitive": True,
        },
        "onto:participates_in": {
            "name": "participates in",
            "domains": ["onto:po_0025131"],
            "ranges": ["onto:po_0009012"],
        },
        "onto:adjacent_to": {
            "name": "adjacent to",
            "domains": ["onto:po_0025131"],
            "ranges": ["onto:po_0025131"],
            "symmetric": True,
        },
        "onto:preceded_by": {
            "name": "preceded by",
            "domains": ["onto:po_0009012"],
            "ranges": ["onto:po_0009012"],
            "transitive": True,
        },
    }
    return {"entities": entities, "relations": relations}


def inspect_cached_obo(obo_path: Path) -> dict[str, int] | None:
    """Count stanzas and core relations in a cached OBO file without external parsers."""
    if not obo_path.is_file():
        return None
    terms = typedefs = obsolete = is_a = part_of = develops_from = synonyms = 0
    in_term = False
    for raw_line in obo_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if line == "[Term]":
            terms += 1
            in_term = True
        elif line == "[Typedef]":
            typedefs += 1
            in_term = False
        elif not line:
            in_term = False
        elif in_term:
            if line == "is_obsolete: true":
                obsolete += 1
            elif line.startswith("is_a:"):
                is_a += 1
            elif line.startswith("relationship: part_of"):
                part_of += 1
            elif line.startswith("relationship: develops_from"):
                develops_from += 1
            elif line.startswith("synonym:"):
                synonyms += 1
    return {
        "bytes": obo_path.stat().st_size,
        "terms_total": terms,
        "terms_active": terms - obsolete,
        "terms_obsolete": obsolete,
        "typedefs": typedefs,
        "is_a_edges": is_a,
        "part_of_edges": part_of,
        "develops_from_edges": develops_from,
        "synonyms": synonyms,
    }


def probe_ingestion_failures(
    *,
    fixture_dir: Path = FIXTURE_DIR,
    cache_dir: Path = DEFAULT_CACHE_DIR,
) -> list[IngestionProbeRow]:
    """Document concrete L0 failures when loading OBO / OWL / >1 MiB ontologies today."""
    rows: list[IngestionProbeRow] = []

    # 1. OBO 1.4 extension refusal on committed CI slice
    obo_slice = fixture_dir / "po_slice.obo"
    try:
        Ontology.load(obo_slice)
        rows.append(
            IngestionProbeRow("po_slice.obo (OBO 1.4)", obo_slice.stat().st_size, True, None, "ok")
        )
    except Exception as exc:
        rows.append(
            IngestionProbeRow(
                "po_slice.obo (OBO 1.4)",
                obo_slice.stat().st_size,
                False,
                type(exc).__name__,
                str(exc),
            )
        )

    # 2. OWL existential restriction (how po.owl encodes part_of / develops_from)
    owl_restriction_ttl = b"""
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix po: <urn:synirmos:ontology:> .

po:flower a owl:Class ;
    rdfs:label "flower" ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty po:part_of ;
        owl:someValuesFrom po:inflorescence
    ] .
po:inflorescence a owl:Class ; rdfs:label "inflorescence" .
po:part_of a owl:ObjectProperty ; rdfs:label "part of" .
"""
    try:
        import_ontology_document(
            owl_restriction_ttl,
            document_format="turtle",
            limits=RDFReadLimits(),
            at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        rows.append(
            IngestionProbeRow(
                "OWL ObjectSomeValuesFrom (po.owl pattern)",
                len(owl_restriction_ttl),
                True,
                None,
                "ok",
            )
        )
    except Exception as exc:
        rows.append(
            IngestionProbeRow(
                "OWL ObjectSomeValuesFrom (po.owl pattern)",
                len(owl_restriction_ttl),
                False,
                type(exc).__name__,
                str(exc),
            )
        )

    # 3. Synthetic >1 MiB ontology payload refusal
    with tempfile.TemporaryDirectory() as tmp:
        big_path = Path(tmp) / "oversized.json"
        big_payload = json.dumps(build_synthetic_po_dict(5_200)).encode("utf-8")
        big_path.write_bytes(big_payload)
        try:
            Ontology.load(big_path)
            rows.append(
                IngestionProbeRow("oversized.json (>1 MiB)", len(big_payload), True, None, "ok")
            )
        except Exception as exc:
            rows.append(
                IngestionProbeRow(
                    "oversized.json (>1 MiB)",
                    len(big_payload),
                    False,
                    type(exc).__name__,
                    str(exc),
                )
            )

    # 4. Cached real full po.obo and po.owl (when fetched locally via fetch_corpus.py)
    for name in ("po.obo", "po.owl"):
        cached = cache_dir / "ontology" / name
        if cached.is_file():
            try:
                Ontology.load(cached)
                rows.append(
                    IngestionProbeRow(
                        f"full {name} (cached)", cached.stat().st_size, True, None, "ok"
                    )
                )
            except Exception as exc:
                rows.append(
                    IngestionProbeRow(
                        f"full {name} (cached)",
                        cached.stat().st_size,
                        False,
                        type(exc).__name__,
                        str(exc),
                    )
                )

    return rows


def benchmark_ontology_compilation(
    sizes: Sequence[int] = (50, 200, 1000, 2000),
    *,
    query_repeats: int = 5,
) -> list[CompilationScaleRow]:
    """Measure ontology construction, schema/native compilation, and per-query reasoning cost."""
    results: list[CompilationScaleRow] = []
    for count in sizes:
        spec = build_synthetic_po_dict(count)
        tracemalloc.start()
        t0 = perf_counter()
        ont = Ontology.from_dict(spec)
        t_dict = (perf_counter() - t0) * 1000.0

        t1 = perf_counter()
        _ = compile_schema(ont._release)
        t_schema = (perf_counter() - t1) * 1000.0

        t2 = perf_counter()
        _ = ont.compiled
        t_native = (perf_counter() - t2) * 1000.0

        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        t3 = perf_counter()
        for _ in range(query_repeats):
            resolve_entity_types(["onto:po_0025131"], ont._release, include_subclasses=True)
            compile_reasoning_plan(ont._release, requested_relations=["PART_OF"])
        t_per_query = ((perf_counter() - t3) * 1000.0) / query_repeats

        results.append(
            CompilationScaleRow(
                num_classes=count,
                from_dict_ms=round(t_dict, 2),
                compile_schema_ms=round(t_schema, 2),
                native_compile_ms=round(t_native, 2),
                per_query_reasoning_ms=round(t_per_query, 2),
                peak_kib=round(peak_bytes / 1024.0, 1),
            )
        )
    return results


def benchmark_extractor_scaling(
    sizes: Sequence[int] = (20, 100, 500, 2000),
) -> list[ExtractorScaleRow]:
    """Measure GLiNER-Relex label-window saturation and JERE system prompt token blowup."""
    rows: list[ExtractorScaleRow] = []
    for count in sizes:
        ont = Ontology.from_dict(build_synthetic_po_dict(count))
        schema = ont.schema
        opts = ont.vocabulary.extractor_options(descriptions=False)

        t0 = perf_counter()
        _ = GlinerRelexExtractor(schema, **opts)
        init_ms = (perf_counter() - t0) * 1000.0

        label_words = sum(len(lbl.split()) for lbl in opts["class_labels"].values()) + sum(
            len(lbl.split()) for lbl in opts["predicate_labels"].values()
        )
        window_pct = (label_words / RELEX_WINDOW_WORDS) * 100.0

        vocab = ProposerVocabulary(
            allowed_classes=schema.allowed_classes,
            allowed_predicates=schema.allowed_predicates,
        )
        prompt = system_message(vocab, tools=(), max_entities=32, max_relations=64)
        est_tokens = len(prompt) // 4

        rows.append(
            ExtractorScaleRow(
                num_classes=count,
                gliner_init_ms=round(init_ms, 2),
                gliner_label_words=label_words,
                relex_window_pct=round(window_pct, 1),
                jere_prompt_chars=len(prompt),
                jere_est_tokens=est_tokens,
            )
        )
    return rows


def benchmark_abox_scaling(
    entity_counts: Sequence[int] = (100, 400, 1000),
) -> list[ABoxScaleRow]:
    """Measure ABox prior-context full scans and incremental sync_index() amplification."""
    fixture = load_ci_fixture()
    ontology: Ontology = fixture["ontology"]
    embedder = HashEmbeddings(dimension=64)
    base_time = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    rows: list[ABoxScaleRow] = []

    for count in entity_counts:
        with tempfile.TemporaryDirectory() as tmp:
            with KnowledgeBase.open(Path(tmp) / "kb", ontology=ontology, embeddings=embedder) as kb:
                # Populate count entities + chained part_of edges in bounded batches of 50
                batch_size = 50
                write_limits = WriteLimits(max_records=1024)
                for batch_idx, start in enumerate(range(0, count, batch_size)):
                    end = min(count, start + batch_size)
                    out = Enricher("plant:corpus", f"rev:seed:{batch_idx}")
                    owner = out.entity(
                        "Section",
                        key=f"sec:{batch_idx}",
                        evidence=f"sec:{batch_idx}",
                        metadata={"project": "Arabidopsis", "heading": f"Batch {batch_idx}"},
                    )
                    prev_uid: str | None = None
                    for i in range(start, end):
                        uid = out.entity(
                            "Po0009046",
                            key=f"organ:{i}",
                            evidence=f"organ:{i}",
                            metadata={
                                "name": f"Arabidopsis floral meristem specimen {i}",
                                "ontology_class": "onto:po_0000229",
                                "project": "Arabidopsis",
                            },
                        )
                        if prev_uid is not None:
                            out.relate(
                                uid,
                                "DEVELOPS_FROM",
                                prev_uid,
                                evidence=f"rel:{i}",
                                metadata={"ontology_predicate": "onto:develops_from"},
                            )
                        prev_uid = uid
                    out.native_passage(
                        f"Batch {batch_idx}: floral meristem develops from inflorescence meristem "
                        f"in specimen {start}.",
                        owner=owner,
                        locator=f"sec:{batch_idx}:p0",
                        metadata={"project": "Arabidopsis"},
                    )
                    kb.ingest(
                        out.finish(),
                        observed_at=base_time + timedelta(seconds=batch_idx),
                        limits=write_limits,
                    )

                kb.sync_index()

                # Now ingest ONE single small document (1 entity + 1 passage) and measure sync_index
                delta_out = Enricher("plant:corpus", "rev:delta:1")
                d_owner = delta_out.entity(
                    "Section",
                    key="sec:delta",
                    evidence="sec:delta",
                    metadata={"project": "Arabidopsis"},
                )
                delta_out.entity(
                    "Po0009046",
                    key="organ:delta",
                    evidence="organ:delta",
                    metadata={
                        "name": "Arabidopsis sepal primordium delta",
                        "ontology_class": "onto:po_0004704",
                        "project": "Arabidopsis",
                    },
                )
                delta_out.native_passage(
                    "Sepal primordium initiates on the floral meristem flank at stage 3.",
                    owner=d_owner,
                    locator="sec:delta:p0",
                    metadata={"project": "Arabidopsis"},
                )
                kb.ingest(delta_out.finish(), observed_at=base_time + timedelta(hours=1))

                t_sync = perf_counter()
                kb.sync_index()
                sync_ms = (perf_counter() - t_sync) * 1000.0
                sync_report = kb.last_sync
                assert sync_report is not None

                query_text = "floral meristem specimen 10 develops from inflorescence meristem"
                obs_at = base_time + timedelta(hours=2)

                t_pg = perf_counter()
                _ = select_prior_context(
                    kb._graph,
                    kb._storage_scope,
                    kb._index_dir,
                    strategy="graph",
                    passage_text=query_text,
                    observed_at=obs_at,
                    embedder=embedder,
                    ontology_fingerprint=ontology.fingerprint,
                    ontology_release=ontology._release,
                    top_k=5,
                    hops=1,
                )
                prior_graph_ms = (perf_counter() - t_pg) * 1000.0

                t_ph = perf_counter()
                _ = select_prior_context(
                    kb._graph,
                    kb._storage_scope,
                    kb._index_dir,
                    strategy="hybrid",
                    passage_text=query_text,
                    observed_at=obs_at,
                    embedder=embedder,
                    ontology_fingerprint=ontology.fingerprint,
                    ontology_release=ontology._release,
                    top_k=5,
                    hops=1,
                )
                prior_hybrid_ms = (perf_counter() - t_ph) * 1000.0

                t_ret = perf_counter()
                ctx = kb.retrieve(query_text, mode="hybrid", top_k=5, hops=1)
                ret_ms = (perf_counter() - t_ret) * 1000.0

                rows.append(
                    ABoxScaleRow(
                        entity_count=count,
                        total_index_rows=sync_report.written_rows,
                        single_doc_sync_ms=round(sync_ms, 2),
                        sync_written_rows=sync_report.written_rows,
                        sync_reused_vectors=sync_report.reused_vectors,
                        sync_embedded_items=sync_report.embedded_items,
                        prior_graph_ms=round(prior_graph_ms, 2),
                        prior_hybrid_ms=round(prior_hybrid_ms, 2),
                        retrieve_hybrid_ms=round(ret_ms, 2),
                        retrieve_metadata_scans=ctx.diagnostics.metadata_scans,
                    )
                )
    return rows


def run_all_baselines(
    *,
    compile_sizes: Sequence[int] = (50, 200, 1000, 2000),
    extractor_sizes: Sequence[int] = (20, 100, 500, 2000),
    abox_sizes: Sequence[int] = (100, 400, 1000),
    cache_dir: Path = DEFAULT_CACHE_DIR,
) -> dict[str, Any]:
    """Run all L0 baseline probes and return JSON-serializable summary metrics."""
    return {
        "cached_obo_summary": inspect_cached_obo(cache_dir / "ontology" / "po.obo"),
        "ingestion_probes": [asdict(r) for r in probe_ingestion_failures(cache_dir=cache_dir)],
        "compilation_scaling": [asdict(r) for r in benchmark_ontology_compilation(compile_sizes)],
        "extractor_scaling": [asdict(r) for r in benchmark_extractor_scaling(extractor_sizes)],
        "abox_scaling": [asdict(r) for r in benchmark_abox_scaling(abox_sizes)],
    }


if __name__ == "__main__":
    print(json.dumps(run_all_baselines(), indent=2))
