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
    assert outcome.checks["default_capture_hit_2mib_limit"] is True
    assert outcome.checks["retrieved_last_page_entity"] is True
    assert outcome.checks["inverse_reasoning_supports"] is True
    assert any("max_content_bytes" in item for item in outcome.observed_limits)


def test_stress_repo_corpus_smoke(tmp_path):
    outcome = stress_scale.run_repo_corpus("smoke", tmp_path / "repo")
    assert outcome.ok, outcome
    assert outcome.metrics["observations"] == stress_scale.TIER_CONFIG["smoke"]["repo_files"]
    assert outcome.checks["retrieved_results"] is True


def test_stress_narrative_hubs_smoke(tmp_path):
    outcome = stress_scale.run_narrative_hubs("smoke", tmp_path / "narrative")
    assert outcome.ok, outcome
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
