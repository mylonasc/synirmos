"""Tests for S3 resumable async ingestion, durable checkpoints, and concurrent reads."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from time import perf_counter

import httpx
import pytest

from synirmos import (
    KnowledgeBase,
    Ontology,
    Pipeline,
)
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import SourceSpan, TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.enrichment import Enricher
from synirmos.integrations.docling import (
    DoclingConvertOptions,
    DoclingServeClient,
    DoclingServeConfig,
)
from synirmos.sources.text_document import capture_binary, capture_text

_SCRIPTS_DIR = str(Path(__file__).resolve().parents[1] / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import stress_scale  # noqa: E402


def test_resumable_async_fault_injection_cancel_and_concurrent_reads(tmp_path):
    """End-to-end S3 stress test: fault on passage N, cancel, resume, concurrent kb.retrieve()."""
    outcome = stress_scale.run_resumable_async("smoke", tmp_path / "async-smoke")
    assert outcome.ok, outcome
    assert outcome.checks["attempt1_failed_on_injected_fault"] is True
    assert outcome.checks["attempt2_cancelled_cleanly"] is True
    assert outcome.checks["docling_converted_only_once"] is True
    assert outcome.checks["conversion_reused_on_resume"] is True
    assert outcome.checks["passages_reused_from_checkpoint"] is True
    assert outcome.checks["no_duplicate_extractor_work"] is True
    assert outcome.checks["concurrent_reads_zero_errors"] is True
    assert outcome.checks["single_canonical_document"] is True
    assert outcome.checks["retrieved_last_page_entity"] is True
    assert outcome.checks["inverse_reasoning_supports"] is True


def test_resumable_byte_backed_batches_preserve_spans_and_links_across_resume(tmp_path):
    """CachedPassageExtraction round-trips SourceSpan evidence and graph-context LinkSuggestions."""
    ontology = stress_scale._architecture_ontology()
    at = datetime.now(UTC)
    timing = RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at)

    text = (
        "# Architecture\n\n"
        "Gateway depends on SharedAuth for login.\n\n"
        "# Billing\n\n"
        "BillingService depends on SharedAuth for token verification.\n\n"
        "# Reporting\n\n"
        "ReportService depends on LedgerDB for audit snapshots.\n"
    )
    captured = capture_text(
        text,
        document=TextDocument(key=SourceKey(source_instance="test:text", native_key="arch.md")),
        media_type="text/markdown",
        timing=timing,
    )

    sections = [
        "Gateway depends on SharedAuth for login.",
        "BillingService depends on SharedAuth for token verification.",
        "ReportService depends on LedgerDB for audit snapshots.",
    ]
    out = Enricher.for_document(captured.revision, captured.data)
    owner = out.entity("Note", key="arch.md", evidence="note:arch.md")
    for sentence in sections:
        start = captured.data.index(sentence.encode("utf-8"))
        end = start + len(sentence.encode("utf-8"))
        out.passage(
            SourceSpan(
                revision_id=captured.revision.revision_id,
                content=captured.revision.content,
                start=start,
                end=end,
            ),
            owner=owner,
            metadata={"key": "arch.md"},
        )
    batch = out.finish()
    assert len(batch.passages) == 3

    calls = 0
    failed_once = False

    def _flaky(passage: str, schema, context=None):
        nonlocal calls, failed_once
        calls += 1
        if not failed_once and calls == 2:
            failed_once = True
            raise RuntimeError("transient passage 2 error")
        return stress_scale._architecture_extractor(passage, schema, context)

    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology) as kb:
        # Seed SharedAuth so graph-context linking generates LinkSuggestions.
        kb.ingest_text(
            "SeedProxy depends on SharedAuth for SSO.",
            key="seed",
            pipeline=Pipeline(extractor=stress_scale._architecture_extractor, context="none"),
        )
        pipeline = Pipeline(extractor=_flaky, context="graph")

        h1 = kb.ingest_batches_async(
            [batch],
            run_id="byte-span-run",
            capture=captured,
            pipeline=pipeline,
        )
        with pytest.raises(RuntimeError, match="transient passage 2 error"):
            h1.wait(timeout=15.0)
        assert h1.progress.status == "failed"

        # Resume: passage 0 loaded from disk (0 re-calls), remaining passages extracted.
        h2 = kb.ingest_batches_async(
            [batch],
            run_id="byte-span-run",
            capture=captured,
            pipeline=pipeline,
        )
        rep = h2.wait(timeout=15.0)
        assert rep.status == "completed"
        assert rep.passages_cached == 1
        assert rep.passages_extracted == len(batch.passages) - 1
        assert calls == len(batch.passages) + 1
        assert len(rep.link_candidates) >= 1

        checkpoints = kb.list_ingest_checkpoints()
        assert any(
            c["run_id"] == "byte-span-run" and c["status"] == "completed" for c in checkpoints
        )
        assert kb.clear_ingest_checkpoint("byte-span-run") is True
        assert kb.clear_ingest_checkpoint("byte-span-run") is False


def test_checkpoint_invalidates_when_ontology_or_docling_options_change(tmp_path):
    """Stale conversion or passage checkpoints are never silently reused across config changes."""
    raw = stress_scale._synthetic_pdf_bytes(1)
    payload = stress_scale._synthetic_docling_payload("spec.pdf", 10)
    docling_calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal docling_calls
        if request.url.path == "/v1/convert/file":
            docling_calls += 1
            return httpx.Response(200, json=payload)
        return httpx.Response(404)

    at = datetime.now(UTC)
    captured = capture_binary(
        raw,
        document=TextDocument(key=SourceKey(source_instance="test:pdf", native_key="spec.pdf")),
        media_type="application/pdf",
        timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
    )

    onto_v1 = stress_scale._architecture_ontology()
    onto_v2 = Ontology.from_dict(
        {
            "entities": {
                "Component": {},
                "Service": {"parents": ["Component"]},
                "Gateway": {"parents": ["Service"]},
            },
            "relations": {
                "REQUIRES": {"domain": "Component", "range": "Component", "inverse_of": "SUPPORTS"},
                "SUPPORTS": {"domain": "Component", "range": "Component"},
            },
        }
    )

    config = DoclingServeConfig(base_url="http://127.0.0.1:5001")
    with DoclingServeClient(config, transport=httpx.MockTransport(_handler)) as client:
        with KnowledgeBase.open(tmp_path / "kb", ontology=onto_v1) as kb:
            rep1 = kb.ingest_docling_resumable(
                captured,
                client,
                options=DoclingConvertOptions(to_formats=("md", "json"), do_ocr=True),
                run_id="cfg-check",
                pipeline=Pipeline(extractor=stress_scale._architecture_extractor, context="none"),
            )
            assert rep1.conversion_reused is False
            assert docling_calls == 1

            # Changing Docling conversion options invalidates conversion.json and re-converts.
            rep2 = kb.ingest_docling_resumable(
                captured,
                client,
                options=DoclingConvertOptions(to_formats=("md", "json"), do_ocr=False),
                run_id="cfg-check",
                pipeline=Pipeline(extractor=stress_scale._architecture_extractor, context="none"),
            )
            assert rep2.conversion_reused is False
            assert docling_calls == 2

        # Clearing committed batch status while changing ontology invalidates passage cache.
        extract_calls = 0

        def _counting(passage, schema, context=None):
            nonlocal extract_calls
            extract_calls += 1
            return stress_scale._architecture_extractor(passage, schema, context)

        with KnowledgeBase.open(tmp_path / "kb2", ontology=onto_v1) as kb2:
            # First run fails on passage 2 so passage 1 is cached under onto_v1.
            calls_1 = 0

            def _fail_second(passage, schema, context=None):
                nonlocal calls_1
                calls_1 += 1
                if calls_1 == 2:
                    raise RuntimeError("boom")
                return stress_scale._architecture_extractor(passage, schema, context)

            with pytest.raises(RuntimeError, match="boom"):
                kb2.ingest_docling_resumable(
                    captured,
                    client,
                    run_id="onto-change",
                    pipeline=Pipeline(extractor=_fail_second, context="none"),
                )
            # Now resume with onto_v2: conversion is reused, but passage 1 MUST re-extract!
            rep3 = kb2.ingest_docling_resumable(
                captured,
                client,
                run_id="onto-change",
                pipeline=Pipeline(extractor=_counting, context="none", ontology=onto_v2),
            )
            assert rep3.conversion_reused is True
            assert rep3.passages_cached == 0
            assert extract_calls == rep3.passages


def test_concurrent_reads_do_not_block_during_slow_inference(tmp_path):
    """kb.retrieve() completes quickly while a background extractor is blocked in inference."""
    ontology = stress_scale._architecture_ontology()
    in_extractor = Event()
    release_extractor = Event()

    def _slow_extractor(passage: str, schema, context=None):
        in_extractor.set()
        release_extractor.wait(timeout=5.0)
        return stress_scale._architecture_extractor(passage, schema, context)

    at = datetime.now(UTC)
    out = Enricher("test:slow", "rev:slow-1")
    doc = out.entity("Document", key="slow-doc", evidence="doc:slow")
    out.native_passage(
        "BillingService depends on Vault for encryption.",
        owner=doc,
        locator="p:1",
    )
    batch = out.finish()

    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology) as kb:
        kb.ingest_text(
            "Gateway depends on Keycloak for OIDC.",
            key="seed",
            pipeline=Pipeline(extractor=stress_scale._architecture_extractor, context="none"),
        )
        handle = kb.ingest_batches_async(
            [batch],
            run_id="slow-lock-check",
            observed_at=at,
            pipeline=Pipeline(extractor=_slow_extractor, context="none"),
        )
        assert in_extractor.wait(timeout=5.0), "extractor never started"

        # While the background thread is parked inside inference, reads must succeed promptly!
        t0 = perf_counter()
        for _ in range(5):
            ans = kb.retrieve("Gateway", mode="graph", reasoning=True)
            assert any(e.name == "Gateway" for e in ans.entities)
        read_elapsed = perf_counter() - t0
        assert read_elapsed < 2.0

        # Also verify wait(timeout=...) raises TimeoutError while still running.
        with pytest.raises(TimeoutError):
            handle.wait(timeout=0.02)

        release_extractor.set()
        report = handle.wait(timeout=10.0)
        assert report.status == "completed"
        assert handle.done is True
        assert any(ev.status == "completed" for ev in handle.events)
        assert isinstance(handle.progress.to_dict(), dict)


def test_resumable_validation_and_cancel_before_start(tmp_path):
    ontology = stress_scale._architecture_ontology()
    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology) as kb:
        with pytest.raises(ValueError, match="at least one Enrichment"):
            kb.ingest_batches_async([])
        out = Enricher("test:val", "rev:1")
        out.entity("Document", key="d", evidence="e")
        batch = out.finish()
        with pytest.raises(ValueError, match="run_id"):
            kb.ingest_batches_async([batch], run_id="../escape")


def test_ingest_enrichment_auto_packs_when_native_encoding_exceeds_max_payload_bytes(tmp_path):
    """Batches whose neutral JSON fits limits but native encoding amplifies past
    max_payload_bytes must auto-pack into bounded sub-batches without WriteLimitError."""
    from synirmos.core.graph import WriteLimits

    ontology = stress_scale._architecture_ontology()
    out = Enricher("test:pack", "rev:pack-1")
    doc = out.entity("Document", key="dense-paper", evidence="doc:dense")
    for idx in range(18):
        pad = f"section-{idx} " + ("attention memory layer " * 120)
        out.native_passage(
            f"Service{idx} depends on CoreStore for persistence. {pad}",
            owner=doc,
            locator=f"p:{idx}",
        )
    batch = out.finish()

    # Tight 256 KiB cap: neutral wire JSON (~210 KiB) fits inside 256 KiB, while
    # native envelope + intent metadata (~550 KiB) exceeds 256 KiB and must auto-pack.
    tight_limits = WriteLimits(max_records=1024, max_payload_bytes=256 * 1024)
    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology) as kb:
        report = kb.ingest(
            batch,
            observed_at=datetime.now(UTC),
            pipeline=Pipeline(extractor=stress_scale._architecture_extractor, context="none"),
            limits=tight_limits,
        )
        assert report.passages == 18
        rows = list(kb.cypher("MATCH (n:Service) RETURN n.name AS name"))
        assert len(rows) == 18
        # Sub-batching commits multiple bounded native transactions when amplified > limit.
        assert (kb.index_status().graph_commit or 0) >= 2


def test_extractor_port_with_graph_context_on_native_docling_passage_and_checkpoint_config(
    tmp_path,
):
    """Port-based extractors (like JereExtractor/GlinerExtractor) must work on Docling
    NativePassage batches with context='graph' without failing ExtractionOperation scope
    validation, and resumable checkpoints must persist structured extraction_config."""
    import httpx

    from synirmos.core.extraction import (
        EntityCandidate,
        EvidenceSpan,
        ExtractionCandidates,
    )
    from synirmos.core.ports.extraction import Extractor
    from synirmos.integrations.docling import (
        DoclingConnectionError,
        DoclingConversionError,
        DoclingServeClient,
        DoclingServeConfig,
    )

    class _StubPortExtractor(Extractor):
        def __init__(self, model_id: str) -> None:
            self.model_id = model_id
            self.calls = 0

        def propose(self, operation, *, run_id):
            self.calls += 1
            text = operation.subject.text
            needle = "TitansMemory"
            if needle not in text:
                return ExtractionCandidates(operation=operation, run_id=run_id)
            start = len(text[: text.index(needle)].encode("utf-8"))
            end = start + len(needle.encode("utf-8"))
            span = operation.subject.span.model_copy(update={"start": start, "end": end})
            return ExtractionCandidates(
                operation=operation,
                run_id=run_id,
                entities=(
                    EntityCandidate(
                        operation_id=operation.operation_id,
                        local_key="e1",
                        class_id="onto:service",
                        name=needle,
                        evidence=(EvidenceSpan(span=span, quote=needle),),
                    ),
                ),
                relations=(),
            )

    ontology = stress_scale._architecture_ontology()
    out = Enricher("simple:pdf", "rev:pdf-port-1")
    doc = out.entity("Document", key="document:titans", evidence="docling:root")
    sec = out.entity("Section", key="document:titans:sec:0", evidence="docling:sec:0")
    out.relate(doc, "HAS_SECTION", sec, evidence="docling:sec:0")
    out.native_passage(
        "TitansMemory learns to memorize at test time.",
        owner=sec,
        locator="docling:#/texts/0",
    )
    batch = out.finish()

    port_ext = _StubPortExtractor("openai:gpt-4.1-mini")
    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology) as kb:
        # Seed baseline entity so graph prior context produces a real ExposureSet
        kb.ingest_text(
            "Gateway depends on Keycloak.",
            key="seed",
            pipeline=Pipeline(extractor=stress_scale._architecture_extractor, context="none"),
        )
        handle = kb.ingest_batches_async(
            [batch],
            run_id="port-graph-ctx-run",
            observed_at=datetime.now(UTC),
            pipeline=Pipeline(extractor=port_ext, context="graph"),
        )
        report = handle.wait(timeout=10.0)
        assert report.status == "completed"
        assert port_ext.calls == 1
        assert report.extraction_config is not None
        assert report.extraction_config["extractor"] == "_StubPortExtractor"
        assert report.extraction_config["provider"] == "openai"
        assert report.extraction_config["model"] == "gpt-4.1-mini"
        assert report.extraction_config["context_mode"] == "graph"
        assert report.extraction_config["ontology_classes"] == 2

        checkpoints = kb.list_ingest_checkpoints()
        cp = next(c for c in checkpoints if c["run_id"] == "port-graph-ctx-run")
        assert cp["extraction_config"]["model"] == "gpt-4.1-mini"

        names = {row["name"] for row in kb.cypher("MATCH (n:Service) RETURN n.name AS name")}
        assert "TitansMemory" in names

    # Verify high-level DoclingServeClient messages for 404 task eviction & timeout
    evicted_transport = httpx.MockTransport(
        lambda _req: httpx.Response(
            404,
            json={"detail": "Task result not found. Please wait for a completion status."},
        )
    )
    with DoclingServeClient(
        DoclingServeConfig(base_url="http://127.0.0.1:5001"), transport=evicted_transport
    ) as client:
        with pytest.raises(DoclingConversionError, match="GPU out-of-memory"):
            client.convert_bytes(b"%PDF-1.7\n%%EOF\n", filename="titans.pdf")

    def _timeout_handler(_req):
        raise httpx.ReadTimeout("timed out")

    with DoclingServeClient(
        DoclingServeConfig(base_url="http://127.0.0.1:5001", timeout_seconds=12.0),
        transport=httpx.MockTransport(_timeout_handler),
    ) as client:
        with pytest.raises(DoclingConnectionError, match="timed out after 12s"):
            client.convert_bytes(b"%PDF-1.7\n%%EOF\n", filename="titans.pdf")

        with pytest.raises(TypeError, match="ingest_docling_async"):
            config = DoclingServeConfig(base_url="http://127.0.0.1:5001")
            with DoclingServeClient(config) as client:
                kb.ingest_docling_async(12345, client)


def test_batch_prior_context_cache_scans_graph_once_per_batch(tmp_path, monkeypatch):
    """Within one uncommitted batch, prior-context selection must scan the committed
    graph snapshot at most once across all passages rather than O(passages * graph)."""
    from synirmos.extraction import prior_context as pc

    ontology = stress_scale._architecture_ontology()
    out = Enricher("simple:pdf", "rev:pdf-multi-passage")
    doc = out.entity("Document", key="document:multi", evidence="docling:root")
    for idx in range(6):
        sec = out.entity("Section", key=f"document:multi:sec:{idx}", evidence=f"docling:s{idx}")
        out.relate(doc, "HAS_SECTION", sec, evidence=f"docling:s{idx}")
        out.native_passage(
            f"Service{idx} depends on Gateway in passage {idx}.",
            owner=sec,
            locator=f"docling:#/texts/{idx}",
        )
    batch = out.finish()

    scan_calls = 0
    orig_loader = pc._load_graph_prior_snapshot

    def _counting_loader(*args, **kwargs):
        nonlocal scan_calls
        scan_calls += 1
        return orig_loader(*args, **kwargs)

    monkeypatch.setattr(pc, "_load_graph_prior_snapshot", _counting_loader)

    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology) as kb:
        kb.ingest_text(
            "Gateway depends on Keycloak.",
            key="seed",
            pipeline=Pipeline(extractor=stress_scale._architecture_extractor, context="none"),
        )
        rep = kb.ingest(
            batch,
            observed_at=datetime.now(UTC),
            pipeline=Pipeline(
                extractor=stress_scale._architecture_extractor,
                context="hybrid",
                on_missing_index="degrade",
            ),
        )
        assert rep.passages == 6
        assert scan_calls == 1
