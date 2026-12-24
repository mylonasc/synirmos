"""Bounded, resumable extraction jobs over one source's passages.

A job replaces the old synchronous "process every chunk in one HTTP request"
run with a durable catalog record (kind ``job``) advanced by one worker thread,
chunk by chunk. The record is the source of truth: every processed passage is
checkpointed after its proposal is staged (and published in auto-approve mode),
and each new run re-scans the persisted staging journal so a stopped or crashed
run never stages the same passage twice. Stop is honored between chunks — the
in-flight passage finishes first — and a failed passage stays a visible gap the
next run can retry.

The workspace transaction serializes graph/ledger access behind an advisory
lock, so the worker holds a transaction for one chunk at a time and re-acquires
between chunks. Job status reads and record checkpoints therefore use a
dedicated lock-free catalog connection: the progress bar, Stop button and
recent-job list keep working while a passage is extracting.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from time import sleep
from uuid import uuid4

from pydantic import BaseModel

from synirmos.core.logging import get_logger
from synirmos.storage.errors import GraphError

from . import models, workflow
from .workspace import CATALOG_LIMIT, Missing, Workspace, now

KIND = "job"
LIVE_STATUSES = ("queued", "running", "stopping")
MAX_CHUNKS_PER_SOURCE = 65  # ChunkingSettings(max_chunks=65) / ChunkIndex bound
RECENT_LIMIT = 12
_BUSY_ATTEMPTS = 80
_BUSY_DELAY = 0.25

_LOGGER = get_logger("kg_onto_studio_full.jobs")


def _stamp() -> str:
    return now().isoformat()


def _plain(value: object):
    """Make a staged-proposal view durable: the catalog row must be plain JSON."""

    if isinstance(value, BaseModel):
        return _plain(value.model_dump(mode="json"))
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_plain(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _latest(record: dict) -> dict[int, dict]:
    """Final outcome per chunk: a retried passage supersedes its earlier gap."""

    latest: dict[int, dict] = {}
    for row in record["results"]:
        latest[row["chunk"]] = row
    return latest


def job_view(record: dict, *, receipt_ids: set[str] | None = None) -> dict:
    """Compute progress counters over the persisted record.

    Counters read the *latest* attempt per chunk, so a gap that a later run
    retried no longer counts as failed while both rows stay visible.
    """

    results = record["results"]
    latest = _latest(record)
    staged_ids = {row["id"] for row in results if row.get("id")}
    if receipt_ids is None:
        published = {row["id"] for row in results if row.get("published")}
    else:
        published = staged_ids & receipt_ids
    return {
        **record,
        "total": len(record["chunks"]),
        "processed": len(latest),
        "pending": [chunk for chunk in record["chunks"] if chunk not in latest],
        "staged": len(staged_ids),
        "published": len(published),
        "failed": sum(1 for row in latest.values() if row.get("failed")),
        "empty": sum(1 for row in latest.values() if not row.get("id") and not row.get("failed")),
    }


class Jobs:
    """One worker per job for this single-user loopback app."""

    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace
        self._threads: dict[str, threading.Thread] = {}
        self._stop: dict[str, threading.Event] = {}
        self._starting: str | None = None
        self._guard = threading.Lock()

    # -- durable records: a lock-free catalog connection, never the graph lock --

    def _connect(self) -> sqlite3.Connection:
        self._workspace.root.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self._workspace.root / "catalog.sqlite3", check_same_thread=False)
        db.execute(
            "CREATE TABLE IF NOT EXISTS catalog ("
            "kind TEXT, id TEXT, data TEXT, PRIMARY KEY (kind, id))"
        )
        return db

    def _save(self, record: dict) -> None:
        with closing(self._connect()) as db:
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO catalog (kind, id, data) VALUES (?, ?, ?)",
                    (KIND, record["id"], json.dumps(record)),
                )

    def _all(self) -> list[dict]:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT data FROM catalog WHERE kind = ?", (KIND,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def _load(self, job_id: str) -> dict:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT data FROM catalog WHERE kind = ? AND id = ?", (KIND, job_id)
            ).fetchone()
        if row is None:
            raise Missing(f"Unknown extraction job: {job_id}")
        return json.loads(row[0])

    def _receipt_ids(self) -> set[str]:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT id FROM catalog WHERE kind = 'receipt'").fetchall()
        return {row[0] for row in rows}

    def _is_live(self, job_id: str) -> bool:
        with self._guard:
            thread = self._threads.get(job_id)
        return thread is not None and thread.is_alive()

    def _reconcile(self, record: dict) -> dict:
        """Recover jobs whose worker died (process restart) from persisted state."""

        if record["status"] in LIVE_STATUSES and not self._is_live(record["id"]):
            record = {
                **record,
                "status": "stopped",
                "note": (
                    "The worker is no longer running (workspace restart). Resume continues "
                    "from the persisted staging records; already-staged passages are not repeated."
                ),
                "updated_at": _stamp(),
            }
            self._save(record)
        return record

    def read(self, job_id: str) -> dict:
        record = self._reconcile(self._load(job_id))
        return job_view(record, receipt_ids=self._receipt_ids())

    def recent(self) -> dict:
        receipts = self._receipt_ids()
        records = sorted(
            (self._reconcile(row) for row in self._all()), key=lambda row: row["created_at"]
        )
        return {
            "jobs": [job_view(row, receipt_ids=receipts) for row in records[-RECENT_LIMIT:]][::-1],
            "live": any(row["status"] in LIVE_STATUSES for row in records),
        }

    # -- start / stop / resume --------------------------------------------------

    def start(
        self,
        *,
        source_id: str,
        chunks: list[int] | None = None,
        activation: str | None = None,
        engine: str,
        provider_id: str | None = None,
        consent: bool = False,
        share_context: bool = False,
        auto_approve: bool = False,
        budget: int | None = None,
    ) -> dict:
        """Reject a second live job, validate consent and chunks, then spawn a worker.

        The idle check runs before any catalog or graph access, so a second
        start answers "already running" immediately even while one of the live
        job's passages holds the workspace transaction. Consent and chunk
        bounds are then validated in one short transaction of our own.
        """

        self._claim_idle("starting another")
        try:
            with self._transaction() as w:
                workflow.require_consented(w, engine, consent, provider_id=provider_id, plural=True)
                source = w.get("source", source_id)
                total = len(source["chunks"])
                selected = sorted(range(total) if chunks is None else set(chunks))
                if not selected:
                    raise ValueError("Choose at least one passage for the job")
                if any(not 0 <= chunk < total for chunk in selected):
                    raise ValueError("Choose existing source chunks")
                if budget is None:
                    budget = len(selected)
                if not 1 <= budget <= MAX_CHUNKS_PER_SOURCE:
                    raise ValueError(
                        f"One run processes between 1 and {MAX_CHUNKS_PER_SOURCE} passages"
                    )
                record = {
                    "id": uuid4().hex,
                    "status": "queued",
                    "created_at": _stamp(),
                    "updated_at": _stamp(),
                    "source_id": source_id,
                    "source_title": source["title"],
                    "activation": activation,
                    "engine": engine,
                    "provider_id": provider_id,
                    "auto_approve": bool(auto_approve),
                    "share_context": bool(share_context),
                    "chunks": selected,
                    "budget": budget,
                    "results": [],
                    "error": None,
                    "note": None,
                    "consent_at": _stamp() if engine in {"ollama", "llm"} else None,
                    "consent_target": self._consent_target(w, engine, provider_id),
                }
        except BaseException:
            self._release()
            raise
        self._save(record)
        self._spawn(record["id"])
        _LOGGER.info(
            "Started extraction job %s: source=%r engine=%s chunks=%d budget=%d auto_approve=%s",
            record["id"][:16],
            source["title"],
            engine,
            len(selected),
            budget,
            auto_approve,
        )
        self._release()
        return job_view(record, receipt_ids=self._receipt_ids())

    def stop(self, job_id: str) -> dict:
        """Request a stop; the worker honors it between chunks."""

        record = self._reconcile(self._load(job_id))
        if record["status"] not in LIVE_STATUSES:
            raise ValueError("This job is not running")
        with self._guard:
            event = self._stop.get(job_id)
        if event is not None:
            event.set()
            record["status"] = "stopping"
            record["note"] = "Stop requested: the in-flight passage finishes first."
        record["updated_at"] = _stamp()
        self._save(record)
        _LOGGER.info("Stop requested for extraction job %s", job_id[:16])
        return job_view(record, receipt_ids=self._receipt_ids())

    def resume(
        self,
        job_id: str,
        *,
        consent: bool = False,
        budget: int | None = None,
    ) -> dict:
        """Continue a stopped or failed job from the persisted staging records."""

        record = self._reconcile(self._load(job_id))
        if record["status"] not in {"stopped", "failed"}:
            raise ValueError("Only a stopped or failed job can be resumed")
        self._claim_idle("resuming while another job runs")
        try:
            with self._transaction() as w:
                # Live backends need one explicit consent per run: never inherited.
                workflow.require_consented(
                    w, record["engine"], consent, provider_id=record["provider_id"], plural=True
                )
                if budget is not None:
                    if not 1 <= budget <= MAX_CHUNKS_PER_SOURCE:
                        raise ValueError(
                            f"One run processes between 1 and {MAX_CHUNKS_PER_SOURCE} passages"
                        )
                    record["budget"] = budget
                target = self._consent_target(w, record["engine"], record["provider_id"])
                if target is not None:
                    record["consent_at"] = _stamp()
                    record["consent_target"] = target
        except BaseException:
            self._release()
            raise
        record.update(status="queued", error=None, note=None, updated_at=_stamp())
        self._save(record)
        self._spawn(record["id"])
        done = {row["chunk"] for row in record["results"]}
        _LOGGER.info(
            "Resumed extraction job %s: %d passage(s) still pending",
            job_id[:16],
            len([chunk for chunk in record["chunks"] if chunk not in done]),
        )
        self._release()
        return job_view(record, receipt_ids=self._receipt_ids())

    def _consent_target(self, w, engine: str, provider_id: str | None) -> str | None:
        if engine not in {"ollama", "llm"}:
            return None
        if provider_id:
            return models.get_provider(w, provider_id).name
        return "the local Ollama server"

    def _claim_idle(self, action: str) -> None:
        """Atomically reserve the single job slot, or explain why it is taken."""

        with self._guard:
            live = [job_id for job_id, thread in self._threads.items() if thread.is_alive()]
            if live:
                raise ValueError(
                    f"Extraction job {live[0][:8]}… is already running; stop it before {action}"
                )
            if self._starting is not None:
                raise ValueError(f"An extraction job is already running; cannot {action}")
            self._starting = action

    def _release(self) -> None:
        with self._guard:
            self._starting = None

    # -- worker ------------------------------------------------------------------

    def _spawn(self, job_id: str) -> None:
        stop_event = threading.Event()
        thread = threading.Thread(
            target=self._drive, args=(job_id, stop_event), name=f"extract-job-{job_id[:8]}"
        )
        with self._guard:
            self._threads[job_id] = thread
            self._stop[job_id] = stop_event
        thread.start()

    def _drive(self, job_id: str, stop_event: threading.Event) -> None:
        try:
            self._segment(job_id, stop_event)
        except Exception as exc:  # last resort: leave the job resumable, not half-running
            _LOGGER.exception("Extraction job %s failed", job_id[:16])
            stored = next((row for row in self._all() if row["id"] == job_id), None)
            if stored is not None:
                stored.update(status="failed", error=str(exc), updated_at=_stamp())
                self._save(stored)
        finally:
            with self._guard:
                self._threads.pop(job_id, None)
                self._stop.pop(job_id, None)

    def _segment(self, job_id: str, stop_event: threading.Event) -> None:
        record = self._load(job_id)
        record.update(status="running", updated_at=_stamp())
        self._save(record)
        recovered = self._staged_by_chunk(record)
        attempted: set[int] = set()  # each passage is tried at most once per run
        processed = 0
        while processed < record["budget"] and not stop_event.is_set():
            chunk = self._next_chunk(record, attempted)
            if chunk is None:
                break
            result = self._one_chunk(record, chunk, recovered.get(chunk))
            record["results"].append(_plain({**result, "chunk": chunk}))
            attempted.add(chunk)
            processed += 1
            record["updated_at"] = _stamp()
            self._save(record)  # checkpoint: a crash only replays un-staged passages
        settled = {chunk for chunk, row in _latest(record).items() if not row.get("failed")}
        unfinished = [chunk for chunk in record["chunks"] if chunk not in settled]
        if not unfinished:
            record["status"] = "completed"
            record["note"] = None
        elif stop_event.is_set():
            record["status"] = "stopped"
            record["note"] = (
                f"Stopped by request; {len(unfinished)} passage(s) unfinished. Resume to continue."
            )
        elif processed >= record["budget"]:
            record["status"] = "stopped"
            record["note"] = (
                f"Run budget ({record['budget']} passages) exhausted; {len(unfinished)} "
                "passage(s) unfinished. Resume to continue."
            )
        else:
            record["status"] = "stopped"
            record["note"] = (
                f"{len(unfinished)} passage(s) failed. Failed passages stay retryable gaps: "
                "resume retries them."
            )
        record["updated_at"] = _stamp()
        self._save(record)

    @staticmethod
    def _next_chunk(record: dict, attempted: set[int]) -> int | None:
        """Next eligible passage in reading order.

        A passage is eligible when it has no result row yet, or when its latest
        attempt failed (a gap a previous run retries in its reading-order turn).
        """

        latest = _latest(record)
        for chunk in record["chunks"]:
            row = latest.get(chunk)
            if chunk not in attempted and (row is None or row.get("failed")):
                return chunk
        return None

    def _one_chunk(self, record: dict, chunk: int, recovered: str | None) -> dict:
        engine = record["engine"]
        if recovered:
            _LOGGER.info(
                "Job %s recovered staged passage %d of %s",
                record["id"][:16],
                chunk,
                record["source_id"][:16],
            )
            return {
                "chunk": chunk,
                "id": recovered,
                "engine": engine,
                "recovered": True,
                "report": {"reason": "Reused the proposal already staged for this passage"},
            }
        try:
            with self._transaction() as w:
                try:
                    w.require_room("proposal")
                    source = w.get("source", record["source_id"])
                    with w.session(record["activation"]) as (session, ontology):
                        return workflow.stage_one_chunk(
                            w,
                            session,
                            ontology,
                            source=source,
                            chunk=chunk,
                            engine=engine,
                            provider_id=record["provider_id"],
                            share_context=record["share_context"],
                            config=models.get(w),
                            auto_approve=record["auto_approve"],
                        )
                except ValueError as exc:
                    # One bad passage is a gap: earlier work stays durable.
                    return {
                        "chunk": chunk,
                        "id": None,
                        "engine": engine,
                        "report": {"reason": str(exc)},
                        "failed": True,
                    }
        except Exception as exc:
            return {
                "chunk": chunk,
                "id": None,
                "engine": engine,
                "failed": True,
                "report": {"reason": f"The run was interrupted before this passage: {exc}"},
            }

    def _staged_by_chunk(self, record: dict) -> dict[int, str]:
        """Chunks with a persisted proposal for this source/engine need no re-extraction."""

        with self._transaction() as w:
            entries, _ = workflow.staging(w).list(limit=CATALOG_LIMIT)
            found: dict[int, str] = {}
            for entry in entries:
                view = workflow.proposal_view(w, entry)
                if (
                    view["source_id"] == record["source_id"]
                    and view.get("engine") == record["engine"]
                    and view["chunk_index"] is not None
                ):
                    found.setdefault(view["chunk_index"], view["id"])
            return found

    @contextmanager
    def _transaction(self) -> Iterator[workflow.Workbench]:
        """Acquire the workspace transaction for one chunk, retrying only the lock."""

        for attempt in range(_BUSY_ATTEMPTS):
            manager = self._workspace.transaction()
            try:
                work = manager.__enter__()
            except GraphError as exc:
                if attempt + 1 >= _BUSY_ATTEMPTS:
                    raise RuntimeError(
                        "The workspace stayed busy; stop other requests and resume this job"
                    ) from exc
                sleep(_BUSY_DELAY)
                continue
            try:
                yield work
            finally:
                manager.__exit__(None, None, None)
            return
