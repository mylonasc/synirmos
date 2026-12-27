"""Offline regression test for the Docling PDF → KnowledgeBase example."""

from __future__ import annotations

from examples.onto_kg.docling_pdf import run_example


def test_docling_pdf_example_runs_offline():
    summary = run_example()
    assert summary["entities"] >= 4
    assert summary["relationships"] >= 3
    assert summary["passages"] >= 3
    assert summary["structural_links"] == 3
    assert summary["retrieved_passages"] + summary["retrieved_entities"] >= 1
    assert "BioBench" in str(summary["markdown"])
