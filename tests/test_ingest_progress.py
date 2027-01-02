"""Tests for structured synchronous progress reporting across KnowledgeBase operations (#273)."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta
from threading import Event, Thread

import pytest

from synirmos import (
    IngestCancelledError,
    KnowledgeBase,
    Ontology,
    Pipeline,
    ProgressCallback,
    ProgressOperation,
    ProgressPhase,
    ProgressUpdate,
)
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.enrichment import Enricher, parse_enriched
from synirmos.parsing.python import enrich_python
from synirmos.sources.text_document import capture_bytes

AT = datetime(2026, 2, 1, tzinfo=UTC)
SOURCE_ID = "repo:github.com/example/progress-demo"


def _capture(
    path: str,
    body: str | bytes,
    *,
    media_type: str = "text/plain",
    at: datetime = AT,
):
    raw = body.encode("utf-8") if isinstance(body, str) else body
    return capture_bytes(
        raw,
        document=TextDocument(key=SourceKey(source_instance=SOURCE_ID, native_key=path)),
        media_type=media_type,
        native_revision="deadbeef" * 5,
        timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
    )


def _assert_write_lock_not_held(kb: KnowledgeBase) -> None:
    """Verify from a separate thread that KnowledgeBase._write_lock is not held."""
    acquired = False

    def _probe() -> None:
        nonlocal acquired
        if kb._write_lock.acquire(blocking=False):
            acquired = True
            kb._write_lock.release()

    worker = Thread(target=_probe)
    worker.start()
    worker.join(timeout=5.0)
    assert acquired, "on_progress was invoked while KnowledgeBase._write_lock was held!"


def _domain_ontology() -> Ontology:
    return Ontology.compose(
        Ontology.structural(),
        Ontology.from_dict(
            {
                "entities": ["Service", "Database"],
                "relations": {
                    "DEPENDS_ON": {"domain": "Service", "range": "Database"},
                },
            }
        ),
    )


def _simple_extractor(passage, schema, context=None) -> dict:
    text = passage.text if hasattr(passage, "text") else str(passage)
    entities = []
    relations = []
    if "Gateway" in text:
        entities.append({"key": "e1", "label": "Service", "name": "Gateway", "quote": "Gateway"})
    if "LedgerDB" in text:
        entities.append({"key": "e2", "label": "Database", "name": "LedgerDB", "quote": "LedgerDB"})
    if "Gateway" in text and "LedgerDB" in text:
        relations.append(
            {
                "subject": "e1",
                "predicate": "DEPENDS_ON",
                "object": "e2",
                "quote": "Gateway",
            }
        )
    if "InvalidType" in text:
        entities.append(
            {
                "key": "bad",
                "label": "NonExistentClass",
                "name": "InvalidType",
                "quote": "InvalidType",
            }
        )
    return {"entities": entities, "relations": relations}


def test_progress_update_exports_serialization_and_validation(tmp_path):
    assert ProgressUpdate is not None
    assert ProgressCallback is not None
    assert ProgressOperation is not None
    assert ProgressPhase is not None

    u = ProgressUpdate(
        operation="ingest_many",
        phase="item_completed",
        item_index=0,
        source_key="src/app.py",
        revision_id="rev-1",
        media_type="text/plain",
        parser_name="python",
        language="python",
        completed_items=1,
        skipped_items=0,
        processed_items=1,
        total_items=4,
        elapsed_ms=12.3456,
        item_elapsed_ms=5.6789,
        message="Done",
    )
    assert u.fraction == pytest.approx(0.25)
    with pytest.raises(FrozenInstanceError):
        u.phase = "completed"  # type: ignore[misc]

    payload = u.to_dict()
    encoded = json.dumps(payload)
    decoded = json.loads(encoded)
    assert decoded["operation"] == "ingest_many"
    assert decoded["source_key"] == "src/app.py"
    assert decoded["supports"] == {"new": 0, "supported": 0, "recorded": 0}
    assert decoded["elapsed_ms"] == 12.35
    assert decoded["item_elapsed_ms"] == 5.68

    assert ProgressUpdate(operation="ingest_many", phase="started").fraction is None
    assert (
        ProgressUpdate(
            operation="ingest_many", phase="started", processed_items=0, total_items=0
        ).fraction
        is None
    )
    assert (
        ProgressUpdate(
            operation="ingest_many", phase="item_completed", processed_items=5, total_items=3
        ).fraction
        == 1.0
    )

    with KnowledgeBase.open(tmp_path / "kb", ontology=Ontology.structural()) as kb:
        with pytest.raises(TypeError, match="on_progress must be callable"):
            kb.ingest_many([], on_progress="not-callable")  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="total must be a non-negative integer"):
            kb.ingest_many([], total=-1)
        with pytest.raises(ValueError, match="total must be a non-negative integer"):
            kb.ingest_many([], total=True)  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="cancel_event"):
            kb.ingest_many([], cancel_event="not-an-event")  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="on_progress must be callable"):
            kb.ingest_text("hello", key="k", on_progress=123)  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="on_progress must be callable"):
            kb.sync_index(on_progress=123)  # type: ignore[arg-type]


def test_ingest_many_sized_sequence_with_skips_and_default_parity(tmp_path):
    captures = [
        _capture("src/gateway.py", 'class Gateway:\n    """Handles auth."""\n'),
        _capture("assets/logo.bin", b"\x00\x01\x02", media_type="application/octet-stream"),
        _capture("web/client.ts", "export interface Client { ping(): void; }\n"),
        _capture("docs/guide.md", "# Guide\n\nGateway overview.\n", media_type="text/markdown"),
    ]

    events: list[ProgressUpdate] = []
    with KnowledgeBase.open(tmp_path / "kb_obs", ontology=Ontology.structural()) as kb_obs:

        def _record(update: ProgressUpdate) -> None:
            _assert_write_lock_not_held(kb_obs)
            events.append(update)

        report_with_progress = kb_obs.ingest_many(captures, on_progress=_record)

    with KnowledgeBase.open(tmp_path / "kb_default", ontology=Ontology.structural()) as kb_def:
        report_default = kb_def.ingest_many(captures)

    # Full parity with default on_progress=None
    assert report_with_progress.observations == report_default.observations == 3
    assert report_with_progress.skipped == report_default.skipped == 1
    assert report_with_progress.entities == report_default.entities
    assert report_with_progress.relationships == report_default.relationships
    assert report_with_progress.passages == report_default.passages

    assert all(e.operation == "ingest_many" for e in events)
    assert all(e.total_items == 4 for e in events)
    assert events[0].phase == "started"
    assert events[0].processed_items == 0
    assert events[-1].phase == "completed"
    assert events[-1].completed_items == 3
    assert events[-1].skipped_items == 1
    assert events[-1].processed_items == 4
    assert events[-1].fraction == pytest.approx(1.0)
    assert events[-1].entities == report_with_progress.entities
    assert events[-1].relationships == report_with_progress.relationships
    assert events[-1].passages == report_with_progress.passages
    assert events[-1].supports == report_with_progress.supports

    skipped_events = [e for e in events if e.phase == "skipped"]
    assert len(skipped_events) == 1
    assert skipped_events[0].item_index == 1
    assert skipped_events[0].source_key == "assets/logo.bin"
    assert skipped_events[0].skipped_items == 1
    assert skipped_events[0].processed_items == 2
    assert skipped_events[0].item_elapsed_ms is not None

    completed_items = [e for e in events if e.phase == "item_completed"]
    assert [(e.item_index, e.source_key, e.parser_name, e.language) for e in completed_items] == [
        (0, "src/gateway.py", "python", "python"),
        (2, "web/client.ts", "typescript", "typescript"),
        (3, "docs/guide.md", "markdown", "markdown"),
    ]
    assert all(e.item_elapsed_ms is not None and e.item_elapsed_ms >= 0.0 for e in completed_items)
    elapsed_series = [e.elapsed_ms for e in events]
    assert elapsed_series == sorted(elapsed_series)


def test_ingest_many_streaming_iterator_total_hint_empty_and_fallback(tmp_path):
    captures = [
        _capture("src/a.py", "def alpha():\n    return 1\n"),
        _capture("notes/raw.custom", "custom body"),
    ]

    def _fallback(src, out: Enricher) -> None:
        out.entity("CustomDoc", key=src.revision.document.key.native_key, evidence="fallback:doc")

    with KnowledgeBase.open(tmp_path / "kb", ontology=Ontology.structural()) as kb:
        # Streaming generator without total -> total_items=None
        gen_events: list[ProgressUpdate] = []
        rep = kb.ingest_many(
            (c for c in captures),
            fallback=_fallback,
            on_progress=gen_events.append,
        )
        assert rep.observations == 2
        assert all(e.total_items is None and e.fraction is None for e in gen_events)
        done = [e for e in gen_events if e.phase == "item_completed"]
        assert done[1].parser_name == "fallback"
        assert done[1].language is None

        # Explicit total override on generator
        hint_events: list[ProgressUpdate] = []
        kb.ingest_many((c for c in captures[:1]), total=5, on_progress=hint_events.append)
        assert all(e.total_items == 5 for e in hint_events)
        assert hint_events[-1].fraction == pytest.approx(0.2)

        # Empty Sized sequence and empty generator
        empty_seq: list[ProgressUpdate] = []
        kb.ingest_many([], on_progress=empty_seq.append)
        assert [e.phase for e in empty_seq] == ["started", "completed"]
        assert empty_seq[0].total_items == 0

        empty_gen: list[ProgressUpdate] = []
        kb.ingest_many(iter(()), on_progress=empty_gen.append)
        assert [e.phase for e in empty_gen] == ["started", "completed"]
        assert empty_gen[0].total_items is None


def test_ingest_many_multi_passage_pipeline_extraction(tmp_path):
    doc = _capture(
        "docs/arch.md",
        (
            "# Auth\n\nGateway talks to LedgerDB for session persistence.\n\n"
            "# Audit\n\nGateway writes InvalidType records to LedgerDB.\n"
        ),
        media_type="text/markdown",
    )
    pipeline = Pipeline(extractor=_simple_extractor, context="structural", on_schema_error="report")
    events: list[ProgressUpdate] = []

    with KnowledgeBase.open(tmp_path / "kb", ontology=_domain_ontology()) as kb:
        report = kb.ingest_many(
            [doc],
            pipeline=pipeline,
            on_progress=lambda u: (_assert_write_lock_not_held(kb), events.append(u)),
        )

    assert report.observations == 1
    assert len(report.rejected) == 1
    phases = [e.phase for e in events]
    assert phases[0] == "started"
    assert "parsing" in phases
    assert "extracting" in phases
    assert "committing" in phases
    assert "item_completed" in phases
    assert phases[-1] == "completed"

    extract_events = [e for e in events if e.phase == "extracting"]
    assert extract_events[0].completed_passages == 0
    assert extract_events[0].total_passages is not None and extract_events[0].total_passages >= 2
    assert extract_events[-1].completed_passages == extract_events[-1].total_passages
    assert events[-1].rejected_count == 1


def test_ingest_many_failure_cancellation_and_callback_exception_isolation(tmp_path):
    captures = [
        _capture("src/ok.py", 'class Ok:\n    """First file."""\n'),
        _capture("src/second.py", 'class Second:\n    """Second file."""\n'),
        _capture("src/third.py", 'class Third:\n    """Third file."""\n'),
    ]

    # 1. Failure mid-stream preserves prefix and reports failing item_index/source_key
    fail_events: list[ProgressUpdate] = []

    def _flaky_extractor(passage, schema, context=None):
        text = passage.text if hasattr(passage, "text") else str(passage)
        if "Second" in text:
            raise RuntimeError("boom on second")
        return _simple_extractor(passage, schema, context)

    with KnowledgeBase.open(tmp_path / "kb_fail", ontology=_domain_ontology()) as kb:
        with pytest.raises(RuntimeError, match="boom on second"):
            kb.ingest_many(
                captures,
                pipeline=Pipeline(extractor=_flaky_extractor, context="none"),
                on_progress=fail_events.append,
            )
        assert fail_events[-1].phase == "failed"
        assert fail_events[-1].item_index == 1
        assert fail_events[-1].source_key == "src/second.py"
        assert fail_events[-1].completed_items == 1
        assert fail_events[-1].error == "RuntimeError: boom on second"
        # First file remained committed atomically
        assert kb.observation(SOURCE_ID, captures[0].revision.revision_id) is not None

        # Non-CapturedDocument item emits failed with item_index
        bad_events: list[ProgressUpdate] = []
        with pytest.raises(TypeError, match="CapturedDocument"):
            kb.ingest_many([captures[0], "not-a-capture"], on_progress=bad_events.append)  # type: ignore[list-item]
        assert bad_events[-1].phase == "failed"
        assert bad_events[-1].item_index == 1

        # Exceeding max_observations emits failed
        cap_events: list[ProgressUpdate] = []
        with pytest.raises(ValueError, match="max_observations"):
            kb.ingest_many(captures, max_observations=1, on_progress=cap_events.append)
        assert cap_events[-1].phase == "failed"
        assert cap_events[-1].item_index == 1

    # 2. Cooperative cancellation via cancel_event
    cancel_event = Event()
    cancel_events: list[ProgressUpdate] = []

    def _cancel_after_first(update: ProgressUpdate) -> None:
        cancel_events.append(update)
        if update.phase == "item_completed" and update.completed_items == 1:
            cancel_event.set()

    with KnowledgeBase.open(tmp_path / "kb_cancel", ontology=Ontology.structural()) as kb:
        with pytest.raises(IngestCancelledError):
            kb.ingest_many(
                captures,
                on_progress=_cancel_after_first,
                cancel_event=cancel_event,
            )
        assert cancel_events[-1].phase == "cancelled"
        assert cancel_events[-1].completed_items == 1
        assert cancel_events[-1].error is not None
        assert kb.observation(SOURCE_ID, captures[0].revision.revision_id) is not None
        assert kb.observation(SOURCE_ID, captures[1].revision.revision_id) is None

    # 3. Callback exceptions are suppressed and never abort commits
    calls = 0

    def _broken_callback(_update: ProgressUpdate) -> None:
        nonlocal calls
        calls += 1
        raise OSError("broken pipe")

    with KnowledgeBase.open(tmp_path / "kb_cb_err", ontology=Ontology.structural()) as kb:
        report = kb.ingest_many(captures[:2], on_progress=_broken_callback)
        assert report.observations == 2
        assert calls >= 4


def test_single_ingest_progress_parsed_preparsed_native_cancel_and_fail(tmp_path):
    doc = _capture(
        "src/service.py",
        'class Gateway:\n    """Gateway uses LedgerDB."""\n\n'
        'def helper():\n    """Gateway connects to LedgerDB."""\n',
    )
    pipeline = Pipeline(extractor=_simple_extractor, context="structural")

    with KnowledgeBase.open(tmp_path / "kb", ontology=_domain_ontology()) as kb:
        # 1. CapturedDocument + parser + multi-passage pipeline
        events: list[ProgressUpdate] = []
        report = kb.ingest(
            doc,
            parser=enrich_python,
            pipeline=pipeline,
            on_progress=lambda u: (_assert_write_lock_not_held(kb), events.append(u)),
        )
        assert all(e.operation == "ingest" for e in events)
        phases = [e.phase for e in events]
        assert phases[0] == "started"
        assert phases[1] == "parsing"
        assert "extracting" in phases
        assert "committing" in phases
        assert phases[-1] == "completed"
        assert events[-1].source_key == "src/service.py"
        assert events[-1].revision_id == doc.revision.revision_id
        assert events[-1].entities == report.entities
        assert events[-1].completed_items == 1
        assert events[-1].total_items == 1
        assert events[-1].completed_passages == events[-1].total_passages

        # 2. Pre-parsed Enrichment skips "parsing" phase
        doc2 = _capture("src/preparsed.py", "class Helper:\n    pass\n")
        batch2 = parse_enriched(doc2, enrich_python)
        pre_events: list[ProgressUpdate] = []
        kb.ingest(batch2, capture=doc2, on_progress=pre_events.append)
        assert [e.phase for e in pre_events] == ["started", "committing", "completed"]
        assert pre_events[-1].source_key == "src/preparsed.py"

        # 3. Native source without capture
        def _native_parser(val: str, out: Enricher) -> None:
            out.entity("Service", key=val, evidence=f"native:{val}")

        native_events: list[ProgressUpdate] = []
        kb.ingest(
            "billing",
            parser=_native_parser,
            source_instance="native:svc",
            revision_id="rev-native-1",
            observed_at=AT,
            on_progress=native_events.append,
        )
        assert [e.phase for e in native_events] == ["started", "parsing", "committing", "completed"]
        assert native_events[-1].source_key is None
        assert native_events[-1].revision_id == "rev-native-1"

        # 4. Cancellation before parsing and mid-extraction
        pre_cancel = Event()
        pre_cancel.set()
        cancel_events: list[ProgressUpdate] = []
        with pytest.raises(IngestCancelledError):
            kb.ingest(
                doc,
                parser=enrich_python,
                on_progress=cancel_events.append,
                cancel_event=pre_cancel,
            )
        assert [e.phase for e in cancel_events] == ["started", "cancelled"]

        # 5. Parser failure emits failed
        def _bad_parser(_val, _out: Enricher) -> None:
            raise ValueError("corrupt syntax")

        fail_events: list[ProgressUpdate] = []
        with pytest.raises(ValueError, match="corrupt syntax"):
            kb.ingest(
                "x",
                parser=_bad_parser,
                source_instance="native:bad",
                revision_id="rev-bad",
                observed_at=AT,
                on_progress=fail_events.append,
            )
        assert fail_events[-1].phase == "failed"
        assert fail_events[-1].error == "ValueError: corrupt syntax"


def test_ingest_text_and_replace_text_progress_and_lock_hygiene(tmp_path):
    pipeline = Pipeline(extractor=_simple_extractor, context="structural")
    with KnowledgeBase.open(tmp_path / "kb", ontology=_domain_ontology()) as kb:
        # Plain ingest_text
        plain_events: list[ProgressUpdate] = []
        rep1 = kb.ingest_text(
            "Plain note about deployments.",
            key="ops-note",
            on_progress=lambda u: (_assert_write_lock_not_held(kb), plain_events.append(u)),
        )
        assert [e.phase for e in plain_events] == ["started", "committing", "completed"]
        assert plain_events[-1].operation == "ingest_text"
        assert plain_events[-1].source_key == "ops-note"
        assert plain_events[-1].revision_id == rep1.document.revision_id

        # ingest_text with Pipeline extraction
        pipe_events: list[ProgressUpdate] = []
        kb.ingest_text(
            "Gateway depends on LedgerDB for transactions.",
            key="arch-note",
            pipeline=pipeline,
            on_progress=lambda u: (_assert_write_lock_not_held(kb), pipe_events.append(u)),
        )
        assert all(e.operation == "ingest_text" for e in pipe_events)
        assert "extracting" in [e.phase for e in pipe_events]
        assert pipe_events[-1].phase == "completed"
        assert pipe_events[-1].entities >= 2

        # replace_text normal + exact replay + missing failure
        rep_events: list[ProgressUpdate] = []
        replaced = kb.replace_text(
            "Updated note about deployments.",
            key="ops-note",
            replacing=rep1.document.revision_id,
            on_progress=lambda u: (_assert_write_lock_not_held(kb), rep_events.append(u)),
        )
        assert [e.phase for e in rep_events] == ["started", "committing", "completed"]
        assert rep_events[-1].operation == "replace_text"
        assert rep_events[-1].revision_id == replaced.document.revision_id

        replay_events: list[ProgressUpdate] = []
        kb.replace_text(
            "Updated note about deployments.",
            key="ops-note",
            replacing=rep1.document.revision_id,
            on_progress=replay_events.append,
        )
        assert [e.phase for e in replay_events] == ["started", "completed"]

        # ingest_text replay of superseded revision emits operation="ingest_text"
        superseded_events: list[ProgressUpdate] = []
        kb.ingest_text(
            "Updated note about deployments.",
            key="ops-note",
            on_progress=superseded_events.append,
        )
        assert [e.phase for e in superseded_events] == ["started", "completed"]
        assert all(e.operation == "ingest_text" for e in superseded_events)

        # replace_text failure on missing key
        miss_events: list[ProgressUpdate] = []
        with pytest.raises(ValueError, match="missing local document"):
            kb.replace_text("x", key="no-such-key", replacing="rev", on_progress=miss_events.append)
        assert miss_events[-1].phase == "failed"

        # ingest_text cancellation & future validity failure
        ev = Event()
        ev.set()
        cancel_events: list[ProgressUpdate] = []
        with pytest.raises(IngestCancelledError):
            kb.ingest_text(
                "cancelled",
                key="cancel-note",
                on_progress=cancel_events.append,
                cancel_event=ev,
            )
        assert [e.phase for e in cancel_events] == ["started", "cancelled"]

        future_events: list[ProgressUpdate] = []
        with pytest.raises(ValueError, match="future validity"):
            kb.ingest_text(
                "future",
                key="future-note",
                valid_from=datetime.now(UTC) + timedelta(days=1),
                on_progress=future_events.append,
            )
        assert future_events[-1].phase == "failed"


def test_sync_index_and_sync_ontology_index_progress(tmp_path):
    pytest.importorskip("lancedb")
    ontology = _domain_ontology()
    embedder = HashEmbeddings(dimension=32)

    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology, embeddings=embedder) as kb:
        kb.ingest_many(
            [
                _capture("src/gateway.py", 'class Gateway:\n    """Handles auth."""\n'),
                _capture("docs/guide.md", "# Guide\n\nGateway docs.\n", media_type="text/markdown"),
            ]
        )

        # Initial ABox sync_index
        sync_events: list[ProgressUpdate] = []
        kb.sync_index(
            on_progress=lambda u: (_assert_write_lock_not_held(kb), sync_events.append(u))
        )
        assert all(e.operation == "sync_index" for e in sync_events)
        phases = [e.phase for e in sync_events]
        assert phases[0] == "started"
        assert "preparing" in phases
        assert "embedding" in phases
        assert "indexing" in phases
        assert phases[-1] == "completed"
        embed_events = [e for e in sync_events if e.phase == "embedding"]
        assert embed_events[-1].completed_items == embed_events[-1].total_items
        assert sync_events[-1].completed_items > 0

        # No-op sync_index
        noop_events: list[ProgressUpdate] = []
        kb.sync_index(on_progress=noop_events.append)
        assert [e.phase for e in noop_events] == ["started", "completed"]
        assert noop_events[-1].processed_items == 0

        # Incremental sync_index after adding a new file
        kb.ingest_many([_capture("src/extra.py", "def extra():\n    return 2\n")])
        inc_events: list[ProgressUpdate] = []
        kb.sync_index(on_progress=inc_events.append)
        assert inc_events[0].phase == "started"
        assert "embedding" in [e.phase for e in inc_events]
        assert inc_events[-1].phase == "completed"

        # TBox sync_ontology_index initial build and cached reuse
        tbox_onto = Ontology.from_dict(
            {
                "entities": ["Service", "Database"],
                "relations": {
                    "DEPENDS_ON": {"domain": "Service", "range": "Database"},
                },
            }
        )
        tbox_events: list[ProgressUpdate] = []
        rep = kb.sync_ontology_index(
            ontology=tbox_onto,
            on_progress=lambda u: (_assert_write_lock_not_held(kb), tbox_events.append(u)),
        )
        assert all(e.operation == "sync_ontology_index" for e in tbox_events)
        tbox_phases = [e.phase for e in tbox_events]
        assert tbox_phases[0] == "started"
        assert "preparing" in tbox_phases
        assert "embedding" in tbox_phases
        assert "indexing" in tbox_phases
        assert tbox_phases[-1] == "completed"
        assert tbox_events[-1].completed_items == rep.total_terms

        tbox_reuse: list[ProgressUpdate] = []
        rep2 = kb.sync_ontology_index(ontology=tbox_onto, on_progress=tbox_reuse.append)
        assert rep2.reused is True
        assert tbox_reuse[0].phase == "started"
        assert tbox_reuse[-1].phase == "completed"

    # Failure reporting on sync_index without embeddings
    with KnowledgeBase.open(tmp_path / "kb_no_emb", ontology=ontology) as kb_no_emb:
        fail_sync: list[ProgressUpdate] = []
        with pytest.raises(ValueError, match="embeddings"):
            kb_no_emb.sync_index(on_progress=fail_sync.append)
        assert [e.phase for e in fail_sync] == ["started", "failed"]
        assert fail_sync[-1].error is not None

        # Failure reporting inside sync_ontology_index when embedder raises
        class _BrokenEmbedder:
            def embed_documents(self, texts):
                raise RuntimeError("embedder down")

            def embed_query(self, text):
                raise RuntimeError("embedder down")

        fail_tbox: list[ProgressUpdate] = []
        with pytest.raises(RuntimeError, match="embedder down"):
            kb_no_emb.sync_ontology_index(
                ontology=tbox_onto,
                embeddings=_BrokenEmbedder(),  # type: ignore[arg-type]
                on_progress=fail_tbox.append,
            )
        assert fail_tbox[0].phase == "started"
        assert fail_tbox[-1].phase == "failed"
        assert fail_tbox[-1].error == "RuntimeError: embedder down"


def test_ingest_many_parallel_workers_progress_ordering_and_lock_hygiene(tmp_path):
    captures = [
        _capture("src/a.py", 'class Gateway:\n    """Gateway talks to LedgerDB."""\n'),
        _capture("assets/skip.bin", b"\x00\x01", media_type="application/octet-stream"),
        _capture("src/b.py", 'class Worker:\n    """Gateway connects to LedgerDB."""\n'),
        _capture(
            "docs/guide.md", "# Guide\n\nGateway uses LedgerDB.\n", media_type="text/markdown"
        ),
    ]
    pipeline = Pipeline(extractor=_simple_extractor, context="structural")
    events: list[ProgressUpdate] = []

    with KnowledgeBase.open(tmp_path / "kb_par", ontology=_domain_ontology()) as kb:
        report = kb.ingest_many(
            captures,
            workers=2,
            parallel_callbacks=True,
            pipeline=pipeline,
            on_progress=lambda u: (_assert_write_lock_not_held(kb), events.append(u)),
        )
        assert report.observations == 3
        assert report.skipped == 1
        assert events[0].phase == "started"
        assert events[-1].phase == "completed"
        assert events[-1].completed_items == 3
        assert events[-1].skipped_items == 1
        assert events[-1].processed_items == 4
        assert events[-1].entities == report.entities

        # Committing and item_completed stay strictly in input order even with workers=2
        committed_indices = [e.item_index for e in events if e.phase == "committing"]
        completed_indices = [e.item_index for e in events if e.phase == "item_completed"]
        assert committed_indices == [0, 2, 3]
        assert completed_indices == [0, 2, 3]
        assert [e.item_index for e in events if e.phase == "skipped"] == [1]
        assert any(e.phase == "extracting" for e in events)

    # Mid-stream failure in parallel mode reports failing item_index and committed prefix
    def _flaky(passage, schema, context=None):
        text = passage.text if hasattr(passage, "text") else str(passage)
        if "Worker" in text or "connects" in text:
            raise RuntimeError("parallel boom")
        return _simple_extractor(passage, schema, context)

    fail_events: list[ProgressUpdate] = []
    with KnowledgeBase.open(tmp_path / "kb_par_fail", ontology=_domain_ontology()) as kb:
        with pytest.raises(RuntimeError, match="parallel boom"):
            kb.ingest_many(
                captures,
                workers=2,
                parallel_callbacks=True,
                pipeline=Pipeline(extractor=_flaky, context="structural"),
                on_progress=fail_events.append,
            )
        assert fail_events[-1].phase == "failed"
        assert fail_events[-1].item_index == 2
        assert fail_events[-1].source_key == "src/b.py"
        assert fail_events[-1].completed_items == 1
        assert fail_events[-1].skipped_items == 1
        assert fail_events[-1].error == "RuntimeError: parallel boom"
