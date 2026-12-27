"""L7 (#226): End-to-end Plant Ontology showcase and scale benchmark regression tests."""

from __future__ import annotations

from examples.plant_ontology.run_showcase import run_showcase
from scripts.benchmark_largescale_ontokg import run_benchmark


def test_plant_ontology_showcase_runs_end_to_end_offline() -> None:
    report = run_showcase(offline=True)
    assert report.active_classes == 176
    assert report.ontology_reopen_reused is True
    assert report.wiki_passages == 3
    assert report.wiki_entities > 0
    assert report.gliner_loads == 1  # Zero checkpoint reloads across all Wikipedia passages!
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
