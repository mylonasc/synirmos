"""Offline verification for the Plant Ontology example fixtures, corpus fetcher, showcase, and benchmark."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from examples.plant_ontology.baselines import (
    FIXTURE_DIR,
    benchmark_abox_scaling,
    benchmark_extractor_scaling,
    benchmark_ontology_compilation,
    build_synthetic_po_dict,
    inspect_cached_obo,
    load_ci_fixture,
    probe_ingestion_failures,
)
from examples.plant_ontology.fetch_corpus import (
    fetch_corpus,
    parse_pmc_jats_xml,
    parse_wikipedia_api_json,
    verify_cache,
)
from examples.plant_ontology.run_showcase import run_showcase
from scripts.benchmark_largescale_ontokg import run_benchmark


def test_plant_ontology_ci_fixture_and_gold_counts() -> None:
    fixture = load_ci_fixture(FIXTURE_DIR)
    po_slice = fixture["po_slice"]
    ontology = fixture["ontology"]
    excerpts = fixture["excerpts"]
    gold = fixture["gold"]

    assert len(po_slice["terms"]) >= 150
    assert len(ontology.schema.allowed_classes) == len(po_slice["terms"])
    assert len(ontology.schema.allowed_predicates) == 6
    assert len(excerpts) == 12
    assert len(gold["term_mapping"]) == 60
    assert len(gold["relations"]) == 40
    assert len(gold["entity_linking"]) == 30

    kinds = [item["kind"] for item in gold["term_mapping"]]
    assert kinds.count("exact") == 20
    assert kinds.count("synonym") == 20
    assert kinds.count("paraphrase") == 20

    excerpts_by_id = {e["excerpt_id"]: e["text"] for e in excerpts}
    po_ids = {t["po_id"] for t in po_slice["terms"]}
    for rel in gold["relations"]:
        assert rel["quote"] in excerpts_by_id[rel["excerpt_id"]]
        assert rel["subject"] in po_ids
        assert rel["object"] in po_ids

    statuses = {item["expected_status"] for item in gold["entity_linking"]}
    assert {"new", "exact_reuse", "alias_link", "ambiguous"} <= statuses
    for link in gold["entity_linking"]:
        assert link["mention"] in excerpts_by_id[link["excerpt_id"]]
        assert link["class_po"] in po_ids

    obo_stats = inspect_cached_obo(fixture["obo_path"])
    assert obo_stats is not None
    assert obo_stats["terms_active"] == len(po_slice["terms"])
    assert obo_stats["typedefs"] == 6
    assert obo_stats["part_of_edges"] > 0
    assert obo_stats["develops_from_edges"] > 0


def test_plant_ontology_corpus_fetch_and_sha256_verification(tmp_path: Path) -> None:
    sample_obo = b"format-version: 1.2\n\n[Term]\nid: PO:0009046\nname: flower\n"
    sample_owl = b"<rdf:RDF xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#'/>"
    sample_wiki = json.dumps(
        {
            "query": {
                "pages": {
                    "1": {
                        "title": "Meristem",
                        "extract": "A meristem consists of undifferentiated plant cells.",
                        "links": [{"title": "Plant anatomy"}, {"title": "Flower"}],
                    }
                }
            }
        }
    ).encode("utf-8")
    sample_jats = (
        b"<article><front><article-meta><title-group>"
        b"<article-title>Arabidopsis Floral Meristem Study</article-title>"
        b"</title-group><abstract><p>Abstract text about floral meristem.</p></abstract>"
        b"</article-meta></front><body><sec><title>Introduction</title>"
        b"<p>The floral meristem develops from the inflorescence meristem.</p>"
        b"</sec></body></article>"
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("po.obo"):
            return httpx.Response(200, content=sample_obo)
        if url.endswith("po.owl"):
            return httpx.Response(200, content=sample_owl)
        if "wikipedia.org" in url:
            return httpx.Response(200, content=sample_wiki)
        if "fullTextXML" in url:
            return httpx.Response(200, content=sample_jats)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        manifest = fetch_corpus(cache_dir=tmp_path, group="all", client=client)

    assert len(manifest) == 14
    ok, errors = verify_cache(tmp_path)
    assert ok is True
    assert errors == []

    wiki_md, links = parse_wikipedia_api_json(sample_wiki, title="Meristem")
    assert "# Meristem" in wiki_md
    assert links == ["Flower", "Plant anatomy"]
    pmc_md = parse_pmc_jats_xml(sample_jats, pmcid="PMC3583023")
    assert "# Arabidopsis Floral Meristem Study" in pmc_md
    assert "## Introduction" in pmc_md

    (tmp_path / "ontology" / "po.obo").write_bytes(b"corrupted")
    ok_after, errors_after = verify_cache(tmp_path)
    assert ok_after is False
    assert any("sha256 mismatch" in err for err in errors_after)


def test_plant_ontology_baseline_probes_and_synthetic_builder(tmp_path: Path) -> None:
    ingestion = probe_ingestion_failures(fixture_dir=FIXTURE_DIR, cache_dir=tmp_path)
    by_case = {row.case: row for row in ingestion}
    assert by_case["po_slice.obo (OBO 1.4)"].succeeded is True
    assert by_case["OWL ObjectSomeValuesFrom (po.owl pattern)"].succeeded is False
    assert by_case["oversized.json (>1 MiB)"].succeeded is False
    assert "max_bytes" in by_case["oversized.json (>1 MiB)"].message

    comp = benchmark_ontology_compilation(sizes=(20, 100), query_repeats=2)
    assert [r.num_classes for r in comp] == [20, 100]
    assert comp[1].per_query_reasoning_ms > 0

    ext = benchmark_extractor_scaling(sizes=(20, 500))
    assert ext[0].relex_window_pct < 20.0
    assert ext[1].relex_window_pct > 100.0
    assert ext[1].jere_est_tokens > ext[0].jere_est_tokens * 3

    abox = benchmark_abox_scaling(entity_counts=(50,))
    assert len(abox) == 1
    assert abox[0].sync_written_rows >= 50
    assert abox[0].sync_embedded_items <= 4

    with pytest.raises(ValueError, match="num_classes"):
        build_synthetic_po_dict(2)


def test_plant_ontology_showcase_runs_end_to_end_offline() -> None:
    report = run_showcase(offline=True)
    assert report.active_classes == 176
    assert report.ontology_reopen_reused is True
    assert report.wiki_passages == 3
    assert report.wiki_entities > 0
    assert report.gliner_loads == 1
    assert report.pmc_entities >= 4
    assert report.pmc_relations >= 2
    assert report.agentic_tool_steps == 4
    assert report.agentic_link_suggestions >= 1
    assert report.delta_sync_mode == "incremental"
    assert report.delta_sync_scanned_rows <= 15
    assert report.unified_search_embeds == 1
    assert report.subclass_retrieval_entities >= 2
    assert report.cypher_floral_hits >= 2


def test_largescale_benchmark_quick_profile() -> None:
    summary = run_benchmark(quick=True)
    assert summary.po_classes == 176
    assert summary.synth_tbox_vector_search == "ann"
    assert summary.synth_tbox_query_p50_ms < 50.0
    assert summary.abox_1hop_metadata_scans < 25
    assert summary.abox_delta_scanned_rows <= 10
    assert summary.abox_delta_embedded_items <= 5
