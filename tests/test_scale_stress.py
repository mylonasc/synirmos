"""Pipeline stage-logging and single-machine reliability stress tests (Epic #191, S1)."""

from __future__ import annotations

import logging
import sys
from importlib.util import find_spec
from pathlib import Path

from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.embeddings.hash import HashEmbeddings

# Allow importing scripts/stress_scale.py directly without turning scripts into an installed API.
_SCRIPTS_DIR = str(Path(__file__).resolve().parents[1] / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import stress_scale  # noqa: E402


class _StageCaptureHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[tuple[str, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        stage = getattr(record, "stage", "") or ""
        self.records.append((stage, record.getMessage()))


def test_kb_pipeline_stage_logs_cover_ingest_sync_and_retrieve(tmp_path):
    """Verify KnowledgeBase emits structured stage logs across the core pipeline."""
    logger = logging.getLogger("synirmos")
    prev_level = logger.level
    handler = _StageCaptureHandler()
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        ontology = Ontology.from_dict(
            {
                "entities": {"Component": {}, "Service": {"parents": ["Component"]}},
                "relations": {
                    "REQUIRES": {
                        "domain": "Component",
                        "range": "Component",
                        "inverse_of": "SUPPORTS",
                    },
                    "SUPPORTS": {"domain": "Component", "range": "Component"},
                },
            }
        )
        embeddings = HashEmbeddings(dimension=32) if find_spec("lancedb") is not None else None
        pipeline = Pipeline(extractor=stress_scale._architecture_extractor, context="none")

        with KnowledgeBase.open(tmp_path / "kb", ontology=ontology, embeddings=embeddings) as kb:
            rep = kb.ingest_text(
                "Gateway depends on Keycloak for OIDC.",
                key="guide",
                metadata={"project": "Apollo"},
                pipeline=pipeline,
            )
            if embeddings is not None:
                kb.sync_index()
                kb.sync_index()  # noop path
            kb.retrieve("Gateway", mode="graph", reasoning=True)
            kb.replace_text(
                "Gateway depends on Vault for token signing.",
                key="guide",
                replacing=rep.document.revision_id,
            )
    finally:
        logger.removeHandler(handler)
        logger.setLevel(prev_level)

    stages = {stage for stage, _ in handler.records}
    messages = "\n".join(msg for _, msg in handler.records)
    assert any(s.endswith("kb.ingest") for s in stages), stages
    assert any(s.endswith("kb.pipeline") for s in stages), stages
    assert any(s.endswith("kb.retrieve") for s in stages), stages
    assert any(s.endswith("kb.replace_text") for s in stages), stages
    assert any(s.endswith("kb.withdraw") for s in stages), stages
    assert "parse=" in messages and "merge=" in messages and "write=" in messages
    assert "Retrieve finished" in messages
    if find_spec("lancedb") is not None:
        assert any(s.endswith("kb.sync_index") for s in stages), stages
        assert "Index sync full-rebuild" in messages
        assert "Index sync noop" in messages


def test_stress_docling_pdf_smoke_records_limits_and_retrieves(tmp_path):
    outcome = stress_scale.run_docling_pdf("smoke", tmp_path / "docling")
    assert outcome.ok, outcome
    assert outcome.observed_limits == []
    assert outcome.checks["single_canonical_document"] is True
    assert outcome.checks["converted_markdown_available"] is True
    assert outcome.checks["retrieved_last_page_entity"] is True
    assert outcome.checks["inverse_reasoning_supports"] is True
    assert outcome.metrics["batches"] >= 2


def test_stress_docling_pdf_medium_batches_under_default_write_limits(tmp_path):
    """60-page / 10 MiB PDF ingests cleanly via capture_binary + docling_batches under default WriteLimits."""
    outcome = stress_scale.run_docling_pdf("medium", tmp_path / "docling-med")
    assert outcome.ok, outcome
    assert outcome.observed_limits == []
    assert outcome.metrics["batches"] == 6
    assert outcome.checks["single_canonical_document"] is True
    assert outcome.checks["retrieved_last_page_entity"] is True
    assert outcome.checks["inverse_reasoning_supports"] is True


def test_stress_repo_corpus_smoke(tmp_path):
    outcome = stress_scale.run_repo_corpus("smoke", tmp_path / "repo")
    assert outcome.ok, outcome
    assert outcome.metrics["observations"] == stress_scale.TIER_CONFIG["smoke"]["repo_files"]
    assert outcome.checks["retrieved_results"] is True


def test_stress_narrative_hubs_smoke(tmp_path):
    """Default kb.ingest_text handles multi-chunk Hound chapters without WriteLimitError."""
    outcome = stress_scale.run_narrative_hubs("smoke", tmp_path / "narrative")
    assert outcome.ok, outcome
    assert outcome.observed_limits == []
    assert outcome.checks["extracted_characters"] is True
    assert outcome.checks["retrieved_hub_context"] is True


def test_stress_corpus_churn_smoke(tmp_path):
    outcome = stress_scale.run_corpus_churn("smoke", tmp_path / "churn")
    assert outcome.ok, outcome
    assert outcome.checks["replaced_old_target_retired"] is True
    assert outcome.checks["project_filter_excludes_hermes"] is True
    assert outcome.checks["inverse_reasoning_present"] is True
    if find_spec("lancedb") is not None:
        assert outcome.checks["incremental_sync_reused_vectors"] is True


def test_capture_binary_and_docling_batches_edge_cases():
    from datetime import UTC, datetime

    import pytest

    from synirmos.core.contracts import SourceKey
    from synirmos.core.documents import DocumentLimitError, DocumentLimits, TextDocument
    from synirmos.core.temporal import RevisionTiming, ValidInterval
    from synirmos.integrations.docling import (
        DoclingConversionResult,
        DoclingConvertOptions,
        enrich_docling_batches,
    )
    from synirmos.sources.text_document import capture_binary, capture_bytes

    at = datetime.now(UTC)
    timing = RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at)
    doc = TextDocument(key=SourceKey(source_instance="test:pdf", native_key="big.pdf"))
    raw = stress_scale._synthetic_pdf_bytes(4)

    # Default text capture still guards 2 MiB; capture_binary admits multi-MiB PDFs up to 50 MiB.
    with pytest.raises(DocumentLimitError, match="max_content_bytes"):
        capture_bytes(raw, document=doc, timing=timing, media_type="application/pdf")
    captured = capture_binary(raw, document=doc, timing=timing)
    assert captured.revision.content.byte_length == len(raw)
    assert DocumentLimits.for_binary().max_content_bytes == 50 * 1024 * 1024

    # Markdown-only fallback produces 1 batch cleanly, and invalid batch size fails closed.
    md_only = DoclingConversionResult(
        filename="notes.pdf",
        status="success",
        artifact=DoclingConvertOptions().artifact_spec(),
        markdown="# Summary\n\nGateway works.",
    )
    batches = enrich_docling_batches(
        md_only, source_instance="test:pdf", base_revision_id="rev:1", max_pages_per_batch=10
    )
    assert len(batches) == 1
    assert len(batches[0].passages) == 1
    with pytest.raises(ValueError, match="positive integer"):
        enrich_docling_batches(
            md_only, source_instance="test:pdf", base_revision_id="rev:1", max_pages_per_batch=0
        )


def test_ontology_binding_cache_and_fast_merge_preserve_supports(tmp_path):
    """Repeated ingestions reuse cached ontology binding and still union shared entity supports."""
    ontology = stress_scale._architecture_ontology()
    pipeline = Pipeline(extractor=stress_scale._architecture_extractor, context="none")

    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology) as kb:
        r1 = kb.ingest_text(
            "Gateway depends on SharedAuth for login.",
            key="doc1",
            metadata={"project": "Apollo"},
            pipeline=pipeline,
        )
        r2 = kb.ingest_text(
            "BillingService depends on SharedAuth for tokens.",
            key="doc2",
            metadata={"project": "Apollo"},
            pipeline=pipeline,
        )
        assert ontology.fingerprint in kb._bound_ontologies
        rows = list(kb.cypher("MATCH (n {name: 'SharedAuth'}) RETURN n.prov_evidence_ids AS eids"))
        assert len(rows) == 1
        assert len(rows[0]["eids"]) == 2
        # Retiring doc1 leaves SharedAuth supported by doc2.
        kb.withdraw_observation(kb._source, r1.document.revision_id)
        rows_after = list(
            kb.cypher("MATCH (n {name: 'SharedAuth'}) RETURN n.prov_evidence_ids AS eids")
        )
        assert len(rows_after) == 1
        assert len(rows_after[0]["eids"]) == 1
        assert r2.document.revision_id != r1.document.revision_id
