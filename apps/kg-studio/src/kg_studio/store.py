"""In-memory, bounded stores for captured documents and review-only runs.

The studio is a local inspection tool: nothing here is a durable or canonical
store. Documents are immutable captures plus a mutable annotation list, and runs
are short-lived background jobs whose results are kept only long enough to
inspect and export. Both collections are bounded and evicted in insertion order.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from .config import MAX_DOCUMENTS, MAX_RUNS, RUN_TTL_SECONDS
from .documents import StudioDocument
from .models import RunConfig
from .pipeline import PipelineError, run_pipeline

QUEUED = "queued"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
_ACTIVE = (QUEUED, RUNNING)


class DocumentNotFound(KeyError):
    pass


class RunNotFound(KeyError):
    pass


@dataclass(slots=True)
class RunRecord:
    id: str
    document_id: str
    document_title: str
    config: RunConfig
    status: str = QUEUED
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    created_epoch: float = field(default_factory=time.time)
    result: dict[str, Any] | None = None
    error: str | None = None
    hint: str | None = None

    def summary(self, *, include_result: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "document_id": self.document_id,
            "document_title": self.document_title,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "ner_strategy": self.config.ner_strategy,
            "resolution_strategy": self.config.resolution_strategy,
            "error": self.error,
            "hint": self.hint,
        }
        if include_result and self.result is not None:
            payload["result"] = self.result
        return payload


class StudioStore:
    """Thread-safe LRU stores plus a small background executor."""

    def __init__(
        self,
        *,
        max_documents: int = MAX_DOCUMENTS,
        max_runs: int = MAX_RUNS,
        ttl_seconds: int = RUN_TTL_SECONDS,
        max_workers: int = 2,
    ) -> None:
        self._lock = threading.RLock()
        self._documents: OrderedDict[str, StudioDocument] = OrderedDict()
        self._runs: OrderedDict[str, RunRecord] = OrderedDict()
        self._max_documents = max(1, max_documents)
        self._max_runs = max(1, max_runs)
        self._ttl_seconds = max(60, ttl_seconds)
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="kg-studio")

    # -- lifecycle ----------------------------------------------------------

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _now_iso(self) -> str:
        return datetime.now(UTC).isoformat()

    def _prune_locked(self) -> None:
        cutoff = time.time() - self._ttl_seconds
        stale = [
            run_id
            for run_id, record in self._runs.items()
            if record.status not in _ACTIVE and record.created_epoch < cutoff
        ]
        for run_id in stale:
            self._runs.pop(run_id, None)
        while len(self._runs) > self._max_runs:
            victim = next(
                (run_id for run_id, record in self._runs.items() if record.status not in _ACTIVE),
                None,
            )
            if victim is None:
                break
            self._runs.pop(victim, None)

    # -- documents ----------------------------------------------------------

    def add_document(self, document: StudioDocument) -> StudioDocument:
        with self._lock:
            self._documents[document.id] = document
            self._documents.move_to_end(document.id)
            while len(self._documents) > self._max_documents:
                evicted_id, _ = self._documents.popitem(last=False)
                self._drop_runs_for_locked(evicted_id)
            return document

    def get_document(self, document_id: str) -> StudioDocument:
        with self._lock:
            document = self._documents.get(document_id)
            if document is None:
                raise DocumentNotFound(document_id)
            self._documents.move_to_end(document_id)
            return document

    def list_documents(self) -> list[dict[str, Any]]:
        with self._lock:
            documents = list(self._documents.values())
        return [document.info() for document in reversed(documents)]

    def remove_document(self, document_id: str) -> bool:
        with self._lock:
            removed = self._documents.pop(document_id, None) is not None
            if removed:
                self._drop_runs_for_locked(document_id)
            return removed

    def _drop_runs_for_locked(self, document_id: str) -> None:
        for run_id in [
            run_id for run_id, record in self._runs.items() if record.document_id == document_id
        ]:
            self._runs.pop(run_id, None)

    # -- runs ---------------------------------------------------------------

    def submit_run(self, document: StudioDocument, config: RunConfig) -> RunRecord:
        run_id = f"run-{secrets.token_hex(6)}"
        # Snapshot annotations so a concurrent edit cannot change a run midway.
        snapshot = replace(document, annotations=list(document.annotations))
        record = RunRecord(
            id=run_id,
            document_id=document.id,
            document_title=document.title,
            config=config,
        )
        with self._lock:
            self._runs[run_id] = record
            self._prune_locked()
        self._executor.submit(self._execute, run_id, snapshot, config)
        return record

    def _execute(self, run_id: str, document: StudioDocument, config: RunConfig) -> None:
        with self._lock:
            record = self._runs.get(run_id)
            if record is None:
                return
            record.status = RUNNING
            record.updated_at = self._now_iso()
        try:
            result = run_pipeline(document, config, run_id=run_id)
        except PipelineError as exc:
            with self._lock:
                record = self._runs.get(run_id)
                if record is not None:
                    record.status = FAILED
                    record.error = str(exc)
                    record.hint = exc.hint
                    record.updated_at = self._now_iso()
        except Exception as exc:  # defensive: never leave a run stuck in "running"
            with self._lock:
                record = self._runs.get(run_id)
                if record is not None:
                    record.status = FAILED
                    record.error = f"{type(exc).__name__}: {exc}"
                    record.updated_at = self._now_iso()
        else:
            with self._lock:
                record = self._runs.get(run_id)
                if record is not None:
                    record.status = SUCCEEDED
                    record.result = result
                    record.updated_at = self._now_iso()

    def get_run(self, run_id: str) -> RunRecord:
        with self._lock:
            self._prune_locked()
            record = self._runs.get(run_id)
            if record is None:
                raise RunNotFound(run_id)
            return record

    def list_runs(self, document_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            self._prune_locked()
            records = [
                record
                for record in self._runs.values()
                if document_id is None or record.document_id == document_id
            ]
        return [record.summary() for record in reversed(records)]

    def has_active_runs(self, document_id: str) -> bool:
        with self._lock:
            return any(
                record.document_id == document_id and record.status in _ACTIVE
                for record in self._runs.values()
            )


__all__ = [
    "FAILED",
    "QUEUED",
    "RUNNING",
    "SUCCEEDED",
    "DocumentNotFound",
    "RunNotFound",
    "RunRecord",
    "StudioStore",
]
