"""Durable local checkpoints and resumable background ingestion for ``KnowledgeBase``.

This module keeps ordinary ``KnowledgeBase`` ingestion lightweight and local:
no governance job queues, write policies, or staging journals are required.
Document conversion (such as Docling PDF parsing) and per-passage semantic
extraction are decoupled via crash-safe atomic JSON checkpoints so retries or
resumptions after cancellation never re-run conversion or completed passages.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Lock, Thread
from time import perf_counter
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from .core.contracts import content_digest, json_fingerprint
from .core.graph import WriteLimits
from .core.logging import get_logger, log_stage
from .core.primitives import ensure_utc
from .extraction.prior_context import LinkSuggestion
from .parsing.enrichment import Enrichment
from .pipeline import (
    CachedPassageExtraction,
    IngestCancelledError,
    Pipeline,
    describe_extractor,
)
from .sources.text_document import CapturedDocument
from .storage.local_supports import SupportStats

if TYPE_CHECKING:
    from .integrations.docling.client import DoclingServeClient
    from .integrations.docling.models import DoclingConversionResult, DoclingConvertOptions
    from .workspace import KnowledgeBase, StructureReport

IngestStatus = Literal[
    "pending",
    "converting",
    "extracting",
    "committing",
    "completed",
    "cancelled",
    "failed",
]

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_LOGGER = get_logger(__name__)

__all__ = [
    "IngestCancelledError",
    "IngestCheckpointStore",
    "IngestHandle",
    "IngestProgress",
    "ResumableIngestReport",
    "start_batches_ingest",
    "start_docling_ingest",
]


def _validate_run_id(run_id: str) -> str:
    cleaned = run_id.strip()
    if not cleaned or cleaned in {".", ".."} or not _RUN_ID_RE.match(cleaned):
        raise ValueError(
            "run_id must be 1..128 characters matching [A-Za-z0-9._:-] and not '.' or '..'"
        )
    return cleaned


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    encoded = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False)
    try:
        tmp_path.write_text(encoded, encoding="utf-8")
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _build_extraction_config(
    kb: KnowledgeBase,
    pipeline: Pipeline | None,
    *,
    max_pages_per_batch: int | None = None,
) -> dict[str, Any]:
    active_ontology = (
        pipeline.ontology
        if (pipeline is not None and pipeline.ontology is not None)
        else kb._ontology
    )
    ext_info = describe_extractor(pipeline.extractor if pipeline is not None else None)
    cfg: dict[str, Any] = {
        "extractor": ext_info["extractor"],
        "provider": ext_info["provider"],
        "model": ext_info["model"],
        "label": ext_info["label"],
        "context_mode": pipeline.context if pipeline is not None else "none",
        "on_schema_error": pipeline.on_schema_error if pipeline is not None else "report",
        "ontology_fingerprint": active_ontology.fingerprint[:16] if active_ontology else None,
        "ontology_classes": len(active_ontology.native_labels()) if active_ontology else 0,
        "ontology_relations": len(active_ontology.native_predicates()) if active_ontology else 0,
    }
    if max_pages_per_batch is not None:
        cfg["max_pages_per_batch"] = max_pages_per_batch
    return cfg


@dataclass(frozen=True)
class IngestProgress:
    """Structured snapshot emitted as a background or resumable ingest progresses."""

    run_id: str
    status: IngestStatus
    stage: str
    total_batches: int = 0
    completed_batches: int = 0
    total_passages: int = 0
    completed_passages: int = 0
    cached_passages: int = 0
    conversion_reused: bool = False
    entities: int = 0
    relationships: int = 0
    passages: int = 0
    elapsed_ms: float = 0.0
    message: str = ""
    error: str | None = None
    extraction_config: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "status": self.status,
            "stage": self.stage,
            "total_batches": self.total_batches,
            "completed_batches": self.completed_batches,
            "total_passages": self.total_passages,
            "completed_passages": self.completed_passages,
            "cached_passages": self.cached_passages,
            "conversion_reused": self.conversion_reused,
            "entities": self.entities,
            "relationships": self.relationships,
            "passages": self.passages,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "message": self.message,
            "error": self.error,
            "extraction_config": dict(self.extraction_config) if self.extraction_config else {},
        }


@dataclass(frozen=True)
class ResumableIngestReport:
    """Summary returned when a resumable background ingestion completes."""

    run_id: str
    status: Literal["completed"]
    batches: int
    batches_reused: int
    conversion_reused: bool
    passages_cached: int
    passages_extracted: int
    entities: int
    relationships: int
    passages: int
    supports: SupportStats
    diagnostics: tuple[str, ...]
    rejected: tuple[str, ...]
    link_candidates: tuple[LinkSuggestion, ...]
    reports: tuple[StructureReport, ...]
    elapsed_ms: float
    index_ready: bool
    document_key: str | None = None
    base_revision_id: str | None = None
    observed_at: datetime | None = None
    extraction_config: dict[str, Any] | None = None


class IngestCheckpointStore:
    """Crash-safe local JSON checkpoint store for conversion and passage extraction."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    @property
    def root(self) -> Path:
        return self._root

    def _run_dir(self, run_id: str) -> Path:
        safe = _validate_run_id(run_id)
        return self._root / safe

    def _state_path(self, run_id: str) -> Path:
        return self._run_dir(run_id) / "state.json"

    def _conversion_path(self, run_id: str) -> Path:
        return self._run_dir(run_id) / "conversion.json"

    def _passage_path(self, run_id: str, batch_idx: int, passage_idx: int) -> Path:
        return self._run_dir(run_id) / "passages" / f"b{batch_idx:04d}_p{passage_idx:04d}.json"

    def load_state(self, run_id: str) -> dict[str, Any] | None:
        path = self._state_path(run_id)
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def save_state(self, run_id: str, state: Mapping[str, Any]) -> None:
        _write_json_atomic(self._state_path(run_id), state)

    def load_conversion(
        self, run_id: str, *, expected_fingerprint: str
    ) -> tuple[DoclingConversionResult, dict[str, Any]] | None:
        from .integrations.docling.models import DoclingConversionResult

        path = self._conversion_path(run_id)
        if not path.is_file():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("fingerprint") != expected_fingerprint:
            return None
        result = DoclingConversionResult.model_validate(raw["result"])
        meta = dict(raw.get("meta") or {})
        return result, meta

    def save_conversion(
        self,
        run_id: str,
        result: DoclingConversionResult,
        *,
        fingerprint: str,
        meta: Mapping[str, Any],
    ) -> None:
        _write_json_atomic(
            self._conversion_path(run_id),
            {
                "fingerprint": fingerprint,
                "meta": dict(meta),
                "result": result.model_dump(mode="json"),
            },
        )

    def load_passage(
        self,
        run_id: str,
        batch_idx: int,
        passage_idx: int,
        *,
        expected_fingerprint: str,
    ) -> CachedPassageExtraction | None:
        path = self._passage_path(run_id, batch_idx, passage_idx)
        if not path.is_file():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("fingerprint") != expected_fingerprint:
            return None
        return CachedPassageExtraction.from_dict(raw["extraction"])

    def save_passage(
        self,
        run_id: str,
        batch_idx: int,
        passage_idx: int,
        *,
        fingerprint: str,
        cached: CachedPassageExtraction,
    ) -> None:
        _write_json_atomic(
            self._passage_path(run_id, batch_idx, passage_idx),
            {
                "fingerprint": fingerprint,
                "extraction": cached.to_dict(),
            },
        )

    def list_runs(self) -> list[dict[str, Any]]:
        if not self._root.is_dir():
            return []
        runs: list[dict[str, Any]] = []
        for entry in sorted(self._root.iterdir()):
            state_file = entry / "state.json"
            if entry.is_dir() and state_file.is_file():
                try:
                    runs.append(json.loads(state_file.read_text(encoding="utf-8")))
                except (OSError, ValueError):
                    continue
        return runs

    def clear(self, run_id: str) -> bool:
        target = self._run_dir(run_id)
        if not target.exists():
            return False
        shutil.rmtree(target)
        return True


class IngestHandle:
    """Control and progress handle for a background resumable ``KnowledgeBase`` ingest."""

    def __init__(
        self,
        run_id: str,
        *,
        on_progress: Callable[[IngestProgress], None] | None = None,
    ) -> None:
        self._run_id = run_id
        self._on_progress = on_progress
        self._lock = Lock()
        self._cancel_event = Event()
        self._done_event = Event()
        self._events: list[IngestProgress] = [
            IngestProgress(
                run_id=run_id,
                status="pending",
                stage="pending",
                message="Queued local background ingestion",
            )
        ]
        self._result: ResumableIngestReport | None = None
        self._error: BaseException | None = None
        self._thread: Thread | None = None

    @property
    def run_id(self) -> str:
        return self._run_id

    @property
    def progress(self) -> IngestProgress:
        with self._lock:
            return self._events[-1]

    @property
    def events(self) -> tuple[IngestProgress, ...]:
        with self._lock:
            return tuple(self._events)

    @property
    def done(self) -> bool:
        return self._done_event.is_set()

    @property
    def cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def cancel(self) -> None:
        """Request cooperative cancellation at the next conversion/passage/batch boundary."""
        self._cancel_event.set()

    def stop(self) -> None:
        """Alias for :meth:`cancel`."""
        self.cancel()

    def _emit(self, progress: IngestProgress) -> None:
        with self._lock:
            self._events.append(progress)
        if self._on_progress is not None:
            try:
                self._on_progress(progress)
            except Exception:
                _LOGGER.debug("Progress callback raised an exception", exc_info=True)

    def _start(self, target: Callable[[], ResumableIngestReport]) -> None:
        def _runner() -> None:
            try:
                result = target()
            except BaseException as exc:
                self._error = exc
            else:
                self._result = result
            finally:
                self._done_event.set()

        self._thread = Thread(
            target=_runner, name=f"synirmos-ingest-{self._run_id[:16]}", daemon=True
        )
        self._thread.start()

    def wait(self, timeout: float | None = None) -> ResumableIngestReport:
        """Wait for completion and return the report (or re-raise cancellation/failure)."""
        finished = self._done_event.wait(timeout=timeout)
        if not finished:
            raise TimeoutError(f"Ingestion run {self._run_id!r} did not finish within {timeout}s")
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


def _resolve_checkpoint_store(
    kb: KnowledgeBase, checkpoint_dir: Path | str | None
) -> IngestCheckpointStore:
    if checkpoint_dir is not None:
        return IngestCheckpointStore(Path(checkpoint_dir))
    if kb._root is not None:
        return IngestCheckpointStore(kb._root / ".ingest-checkpoints")
    raise ValueError("Specify checkpoint_dir when KnowledgeBase has no workspace root directory")


def _source_fingerprint_for_docling(
    source: Any,
    options: DoclingConvertOptions | None,
    *,
    document_key: str | None,
    source_instance: str | None,
    base_revision_id: str | None,
    max_pages_per_batch: int,
) -> tuple[str, str]:
    from .integrations.docling.models import DoclingConversionResult, DoclingConvertOptions

    opts = DoclingConvertOptions() if options is None else options
    if isinstance(source, DoclingConversionResult):
        source_part = {
            "kind": "result",
            "filename": source.filename,
            "content_digest": source.content_digest,
            "artifact": source.artifact.model_dump(mode="json"),
        }
    elif isinstance(source, CapturedDocument):
        source_part = {
            "kind": "captured",
            "digest": source.revision.content.digest,
            "document_id": source.revision.document.document_id,
            "source_instance": source.revision.document.key.source_instance,
        }
    elif isinstance(source, (Path, str)):
        file_path = Path(source)
        data = file_path.read_bytes()
        source_part = {
            "kind": "file",
            "filename": file_path.name,
            "digest": content_digest(data),
        }
    else:
        raise TypeError(
            "ingest_docling_async expects a file path, CapturedDocument, or DoclingConversionResult"
        )
    fp = json_fingerprint(
        {
            "source": source_part,
            "options": opts.options_fingerprint(),
            "document_key": document_key,
            "source_instance": source_instance,
            "base_revision_id": base_revision_id,
            "max_pages_per_batch": max_pages_per_batch,
        }
    )
    default_run_id = f"docling-{fp[:24]}"
    return fp, default_run_id


def _execute_batches(
    kb: KnowledgeBase,
    handle: IngestHandle,
    store: IngestCheckpointStore,
    batches_loader: Callable[[], tuple[list[Enrichment], bool, dict[str, Any]]],
    *,
    pipeline: Pipeline | None,
    metadata: Mapping[str, Any] | None,
    limits: WriteLimits | None,
    observed_at: datetime | None,
    capture: CapturedDocument | None,
    max_pages_per_batch: int | None = None,
) -> ResumableIngestReport:
    t_start = perf_counter()
    run_id = handle.run_id
    prior_state = store.load_state(run_id) or {}
    committed_raw = dict(prior_state.get("committed_batches") or {})
    stored_obs = prior_state.get("observed_at")
    if isinstance(stored_obs, str):
        effective_observed_at = ensure_utc(datetime.fromisoformat(stored_obs))
    elif observed_at is not None:
        effective_observed_at = ensure_utc(observed_at)
    elif capture is not None:
        effective_observed_at = capture.revision.timing.observed_at
    else:
        effective_observed_at = datetime.now(UTC)

    conversion_reused = False
    total_batches = 0
    completed_batches = 0
    total_passages = 0
    completed_passages = 0
    cached_passages = 0
    extracted_passages = 0
    entities = 0
    relationships = 0
    passages_written = 0
    new_s = 0
    supported_s = 0
    recorded_s = 0
    diagnostics: list[str] = []
    rejected: list[str] = []
    links: list[LinkSuggestion] = []
    reports: list[StructureReport] = []
    batches_reused = 0
    loader_meta: dict[str, Any] = {}
    extraction_config = _build_extraction_config(
        kb, pipeline, max_pages_per_batch=max_pages_per_batch
    )

    def _persist_state(status: IngestStatus, *, error: str | None = None) -> None:
        store.save_state(
            run_id,
            {
                "run_id": run_id,
                "status": status,
                "observed_at": effective_observed_at.isoformat(),
                "total_batches": total_batches,
                "completed_batches": completed_batches,
                "total_passages": total_passages,
                "completed_passages": completed_passages,
                "cached_passages": cached_passages,
                "conversion_reused": conversion_reused,
                "committed_batches": committed_raw,
                "extraction_config": extraction_config,
                "meta": loader_meta,
                "error": error,
                "updated_at": datetime.now(UTC).isoformat(),
            },
        )

    def _emit_progress(
        status: IngestStatus, stage: str, message: str, *, error: str | None = None
    ) -> None:
        prog = IngestProgress(
            run_id=run_id,
            status=status,
            stage=stage,
            total_batches=total_batches,
            completed_batches=completed_batches,
            total_passages=total_passages,
            completed_passages=completed_passages,
            cached_passages=cached_passages,
            conversion_reused=conversion_reused,
            entities=entities,
            relationships=relationships,
            passages=passages_written,
            elapsed_ms=(perf_counter() - t_start) * 1000.0,
            message=message,
            error=error,
            extraction_config=extraction_config,
        )
        handle._emit(prog)

    with log_stage("kb.resumable_ingest", run_id=run_id[:24]):
        try:
            if handle.cancelled:
                raise IngestCancelledError("Ingestion cancelled before conversion")

            _emit_progress("converting", "convert", "Preparing source batches")
            batches, conversion_reused, loader_meta = batches_loader()
            total_batches = len(batches)
            total_passages = sum(len(b.passages) for b in batches)
            _persist_state("extracting")
            _emit_progress(
                "extracting",
                "convert",
                (
                    f"Reused cached conversion ({total_batches} batch(es), {total_passages} passage(s))"
                    if conversion_reused
                    else f"Prepared {total_batches} batch(es), {total_passages} passage(s)"
                ),
            )

            for batch_idx, batch in enumerate(batches):
                if handle.cancelled:
                    raise IngestCancelledError(
                        f"Ingestion cancelled before batch {batch_idx + 1}/{total_batches}"
                    )
                batch_key = str(batch_idx)
                batch_passages = len(batch.passages)
                prior_batch = committed_raw.get(batch_key)
                if (
                    isinstance(prior_batch, Mapping)
                    and prior_batch.get("revision_id") == batch.revision_id
                ):
                    batches_reused += 1
                    completed_batches += 1
                    completed_passages += batch_passages
                    cached_passages += batch_passages
                    entities += int(prior_batch.get("entities", 0))
                    relationships += int(prior_batch.get("relationships", 0))
                    passages_written += int(prior_batch.get("passages", 0))
                    _emit_progress(
                        "extracting",
                        "batch",
                        f"Reused already-committed batch {batch_idx + 1}/{total_batches}",
                    )
                    continue

                batch_start_passages = completed_passages

                def _load_p(
                    p_idx: int,
                    p_fp: str,
                    *,
                    _b_idx: int = batch_idx,
                ) -> CachedPassageExtraction | None:
                    return store.load_passage(run_id, _b_idx, p_idx, expected_fingerprint=p_fp)

                def _save_p(
                    p_idx: int,
                    p_fp: str,
                    cached: CachedPassageExtraction,
                    *,
                    _b_idx: int = batch_idx,
                ) -> None:
                    store.save_passage(run_id, _b_idx, p_idx, fingerprint=p_fp, cached=cached)

                def _on_p_done(
                    done_in_batch: int,
                    _batch_total: int,
                    from_cache: bool,
                    *,
                    _b_idx: int = batch_idx,
                    _base: int = batch_start_passages,
                ) -> None:
                    nonlocal completed_passages, cached_passages, extracted_passages
                    completed_passages = _base + done_in_batch
                    if from_cache:
                        cached_passages += 1
                    else:
                        extracted_passages += 1
                    _emit_progress(
                        "extracting",
                        "passage",
                        (
                            f"Batch {_b_idx + 1}/{total_batches}: passage "
                            f"{done_in_batch}/{_batch_total} "
                            f"({'cached' if from_cache else 'extracted'})"
                        ),
                    )

                _emit_progress(
                    "extracting",
                    "batch",
                    f"Processing batch {batch_idx + 1}/{total_batches} ({batch_passages} passage(s))",
                )
                report = kb._ingest_enrichment(
                    batch,
                    capture=capture if total_batches == 1 else None,
                    observed_at=None
                    if (capture is not None and total_batches == 1)
                    else effective_observed_at,
                    pipeline=pipeline,
                    metadata=metadata,
                    limits=limits,
                    load_passage=_load_p
                    if pipeline is not None and pipeline.extractor is not None
                    else None,
                    save_passage=_save_p
                    if pipeline is not None and pipeline.extractor is not None
                    else None,
                    cancel_event=handle._cancel_event,
                    on_passage_done=_on_p_done,
                    on_commit_start=lambda _b=batch_idx: _emit_progress(
                        "committing",
                        "commit",
                        f"Committing batch {_b + 1}/{total_batches} to KnowledgeBase",
                    ),
                )
                reports.append(report)
                if pipeline is None or pipeline.extractor is None:
                    completed_passages = batch_start_passages + batch_passages
                completed_batches += 1
                entities += report.entities
                relationships += report.relationships
                passages_written += report.passages
                new_s += report.supports.new
                supported_s += report.supports.supported
                recorded_s += report.supports.recorded
                for diag in report.diagnostics:
                    if diag not in diagnostics:
                        diagnostics.append(diag)
                rejected.extend(report.rejected)
                links.extend(report.link_candidates)
                committed_raw[batch_key] = {
                    "revision_id": report.revision_id,
                    "entities": report.entities,
                    "relationships": report.relationships,
                    "passages": report.passages,
                }
                _persist_state("extracting")
                _emit_progress(
                    "extracting",
                    "commit",
                    f"Committed batch {batch_idx + 1}/{total_batches} ({report.entities} entities)",
                )

            _persist_state("completed")
            elapsed_ms = (perf_counter() - t_start) * 1000.0
            _emit_progress(
                "completed",
                "done",
                (
                    f"Completed {total_batches} batch(es) in {elapsed_ms:.1f}ms "
                    f"(conversion_reused={conversion_reused}, cached_passages={cached_passages})"
                ),
            )
            _LOGGER.info(
                "Resumable ingest %r completed in %.1fms: batches=%d (reused=%d) "
                "conversion_reused=%s passages(cached=%d,extracted=%d) entities=%d relations=%d",
                run_id,
                elapsed_ms,
                total_batches,
                batches_reused,
                conversion_reused,
                cached_passages,
                extracted_passages,
                entities,
                relationships,
            )
            return ResumableIngestReport(
                run_id=run_id,
                status="completed",
                batches=total_batches,
                batches_reused=batches_reused,
                conversion_reused=conversion_reused,
                passages_cached=cached_passages,
                passages_extracted=extracted_passages,
                entities=entities,
                relationships=relationships,
                passages=passages_written,
                supports=SupportStats(new=new_s, supported=supported_s, recorded=recorded_s),
                diagnostics=tuple(diagnostics),
                rejected=tuple(rejected),
                link_candidates=tuple(links),
                reports=tuple(reports),
                elapsed_ms=elapsed_ms,
                index_ready=kb.index_ready,
                document_key=loader_meta.get("document_key"),
                base_revision_id=loader_meta.get("base_revision_id"),
                observed_at=effective_observed_at,
                extraction_config=extraction_config,
            )
        except IngestCancelledError as exc:
            _persist_state("cancelled", error=str(exc))
            _emit_progress("cancelled", "cancelled", str(exc), error=str(exc))
            _LOGGER.info(
                "Resumable ingest %r cancelled cleanly (%d/%d batches, %d/%d passages checkpointed)",
                run_id,
                completed_batches,
                total_batches,
                completed_passages,
                total_passages,
            )
            raise
        except BaseException as exc:
            _persist_state("failed", error=f"{type(exc).__name__}: {exc}")
            _emit_progress(
                "failed", "failed", f"Failed: {exc}", error=f"{type(exc).__name__}: {exc}"
            )
            _LOGGER.warning(
                "Resumable ingest %r failed after %d/%d batches, %d/%d passages: %s",
                run_id,
                completed_batches,
                total_batches,
                completed_passages,
                total_passages,
                exc,
            )
            raise


def start_batches_ingest(
    kb: KnowledgeBase,
    batches: Sequence[Enrichment],
    *,
    run_id: str | None = None,
    pipeline: Pipeline | None = None,
    metadata: Mapping[str, Any] | None = None,
    limits: WriteLimits | None = None,
    observed_at: datetime | None = None,
    capture: CapturedDocument | None = None,
    checkpoint_dir: Path | str | None = None,
    on_progress: Callable[[IngestProgress], None] | None = None,
) -> IngestHandle:
    """Start a background resumable ingest over pre-built :class:`Enrichment` batches."""
    batch_list = list(batches)
    if not batch_list:
        raise ValueError("batches must contain at least one Enrichment")
    resolved_id = (
        _validate_run_id(run_id)
        if run_id is not None
        else f"batches-{json_fingerprint([b.revision_id for b in batch_list])[:24]}"
    )
    store = _resolve_checkpoint_store(kb, checkpoint_dir)
    handle = IngestHandle(resolved_id, on_progress=on_progress)

    def _load() -> tuple[list[Enrichment], bool, dict[str, Any]]:
        return (
            batch_list,
            False,
            {"base_revision_id": batch_list[0].revision_id},
        )

    handle._start(
        lambda: _execute_batches(
            kb,
            handle,
            store,
            _load,
            pipeline=pipeline,
            metadata=metadata,
            limits=limits,
            observed_at=observed_at,
            capture=capture,
        )
    )
    return handle


def start_docling_ingest(
    kb: KnowledgeBase,
    source: Any,
    client: DoclingServeClient,
    *,
    options: DoclingConvertOptions | None = None,
    document_key: str | None = None,
    source_instance: str | None = None,
    base_revision_id: str | None = None,
    max_pages_per_batch: int = 10,
    run_id: str | None = None,
    pipeline: Pipeline | None = None,
    metadata: Mapping[str, Any] | None = None,
    limits: WriteLimits | None = None,
    observed_at: datetime | None = None,
    checkpoint_dir: Path | str | None = None,
    on_progress: Callable[[IngestProgress], None] | None = None,
) -> IngestHandle:
    """Decouple Docling conversion from per-passage extraction with durable checkpoints."""
    from .integrations.docling.enrichment import docling_batches, enrich_docling_batches

    fp, default_run_id = _source_fingerprint_for_docling(
        source,
        options,
        document_key=document_key,
        source_instance=source_instance,
        base_revision_id=base_revision_id,
        max_pages_per_batch=max_pages_per_batch,
    )
    resolved_id = _validate_run_id(run_id) if run_id is not None else default_run_id
    store = _resolve_checkpoint_store(kb, checkpoint_dir)
    handle = IngestHandle(resolved_id, on_progress=on_progress)

    effective_obs = observed_at
    if effective_obs is None and isinstance(source, CapturedDocument):
        effective_obs = source.revision.timing.observed_at

    def _load_docling() -> tuple[list[Enrichment], bool, dict[str, Any]]:
        cached_conv = store.load_conversion(resolved_id, expected_fingerprint=fp)
        if cached_conv is not None:
            result, meta = cached_conv
            batches = enrich_docling_batches(
                result,
                source_instance=meta["source_instance"],
                base_revision_id=meta["base_revision_id"],
                document_key=meta["document_key"],
                max_pages_per_batch=max_pages_per_batch,
            )
            return batches, True, meta

        if handle.cancelled:
            raise IngestCancelledError("Ingestion cancelled before Docling conversion")

        result, batches = docling_batches(
            source,
            client,
            options=options,
            document_key=document_key,
            source_instance=source_instance,
            base_revision_id=base_revision_id,
            max_pages_per_batch=max_pages_per_batch,
        )
        cache_hit = bool(getattr(client, "last_conversion_cached", False))
        resolved_source = batches[0].source_instance
        resolved_rev = (
            base_revision_id
            or (source.revision.revision_id if isinstance(source, CapturedDocument) else None)
            or f"docling:{result.content_digest or result.filename}"
        )
        resolved_key = (
            document_key
            or (
                source.revision.document.document_id
                if isinstance(source, CapturedDocument)
                else None
            )
            or result.filename
        )
        unique_errors = list(dict.fromkeys(str(err) for err in result.errors if err))
        meta = {
            "filename": result.filename,
            "source_instance": resolved_source,
            "base_revision_id": resolved_rev,
            "document_key": resolved_key,
            "page_count": len(result.pages),
            "content_digest": result.content_digest,
            "conversion_status": result.status,
            "conversion_error_count": len(result.errors),
            "conversion_errors": unique_errors[:5],
            "conversion_cache_hit": cache_hit,
        }
        store.save_conversion(resolved_id, result, fingerprint=fp, meta=meta)
        return batches, cache_hit, meta

    handle._start(
        lambda: _execute_batches(
            kb,
            handle,
            store,
            _load_docling,
            pipeline=pipeline,
            metadata=metadata,
            limits=limits,
            observed_at=effective_obs,
            capture=None,
            max_pages_per_batch=max_pages_per_batch,
        )
    )
    return handle
