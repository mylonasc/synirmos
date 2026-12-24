"""Studio queue integration: the shared runtime owns execution and task state."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from threading import Lock
from uuid import uuid4

from fastapi.encoders import jsonable_encoder

from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import GraphScope
from synirmos.runtime.extraction_jobs import PassageArtifacts
from synirmos.runtime.job_worker import JobDispatcher
from synirmos.runtime.jobs import (
    Dependency,
    JobQueueError,
    JobSpec,
    RecoveryDecision,
    SqliteJobQueue,
    TaskProgress,
    TaskResult,
    TaskSpec,
)

from . import models, queued_passages, workflow
from .workspace import Missing, Workspace, now, point

KIND = "job"
PASSAGE = "studio-passage"
LIVE_STATUSES = {"queued", "running", "stopping", "blocked", "aborting"}
MAX_CHUNKS_PER_SOURCE = 65
WORKERS = 2


def _stamp():
    return now().isoformat()


def _task_id(chunk):
    return f"passage:{chunk}"


def _chunk(task_id):
    return int(task_id.removeprefix("passage:"))


def _out_key(job_id, chunk):
    return f"{job_id}:{chunk}"


def _shape(record, results, receipts):
    latest = {row["chunk"]: row for row in results}
    staged = {row["id"] for row in latest.values() if row.get("id")}
    return {
        **{key: value for key, value in record.items() if key not in {"scope", "binding"}},
        "results": results,
        "kind": "extraction",
        "total": len(record["chunks"]),
        "processed": len(latest),
        "pending": [i for i in record["chunks"] if i not in latest],
        "staged": len(staged),
        "published": len(staged & receipts),
        "failed": sum(bool(row.get("failed")) for row in latest.values()),
        "empty": sum(not row.get("id") and not row.get("failed") for row in latest.values()),
    }


class Jobs:
    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace
        self._guard = Lock()
        self._open()

    def _open(self):
        root = self._workspace.root / "artifacts"
        root.mkdir(parents=True, exist_ok=True)
        self.queue = SqliteJobQueue(root / "studio-jobs.sqlite3")
        self.artifacts = PassageArtifacts(root / "studio-candidates.sqlite3")
        self.worker = JobDispatcher(
            self.queue,
            {PASSAGE: self._execute},
            recovery={PASSAGE: self._recover},
            workers=WORKERS,
        )

    def startup(self):
        self.worker.start()

    def shutdown(self):
        self.worker.stop()

    def _transaction(self):
        # A concurrent Studio request can briefly own the graph/ledger lock.
        return self._workspace.transaction(lock_timeout=4)

    @contextmanager
    def _catalog(self):
        with closing(sqlite3.connect(self._workspace.root / "catalog.sqlite3")) as db:
            yield db

    def _load(self, job_id):
        with self._catalog() as db:
            row = db.execute(
                "SELECT data FROM catalog WHERE kind = ? AND id = ?", (KIND, job_id)
            ).fetchone()
        if row is None:
            raise Missing(f"Unknown extraction job: {job_id}")
        return json.loads(row[0])

    def _dependencies(self, dependencies):
        result = []
        for dependency in dependencies:
            upstream = self._load(dependency["job_id"])
            if not upstream.get("runtime") or dependency["chunk"] not in upstream["chunks"]:
                raise ValueError("Choose a passage from an existing runtime job")
            result.append(
                Dependency(
                    job_id=upstream["id"],
                    task_id=_task_id(dependency["chunk"]),
                    requires_output=dependency["requires_output"],
                )
            )
        return tuple(result)

    @staticmethod
    def _execution(w, engine, provider_id):
        settings = models.get(w)
        fields = {"candidates": settings.candidates.model_dump()}
        target = None
        if engine in {"llm", "ollama"}:
            profile = (
                models.get_provider(w, provider_id)
                if engine == "llm"
                else models.legacy_ollama_profile(settings)
            )
            fields.update(
                profile=profile.model_dump(exclude={"name"}),
                chat=settings.ollama.model_dump(),
                jere=settings.jere.model_dump(),
            )
            target = profile.name if engine == "llm" else "the local Ollama server"
        elif engine == "gliner":
            fields.update(
                checkpoint=settings.gliner_checkpoint,
                threshold=settings.gliner_threshold,
                gliner=settings.gliner.model_dump(),
            )
        elif engine == "gliner-relex":
            fields.update(relex=settings.relex.model_dump())
        return json_fingerprint(fields), target

    def start(
        self,
        *,
        source_id,
        chunks=None,
        activation=None,
        engine,
        provider_id=None,
        consent=False,
        share_context=False,
        auto_approve=False,
        budget=None,
        depends_on=(),
    ):
        with self._guard:
            prerequisites = self._dependencies(depends_on)
            with self._transaction() as w:
                workflow.require_consented(w, engine, consent, provider_id=provider_id, plural=True)
                w.require_capacity(KIND)
                source = w.get("source", source_id)
                total = len(source["chunks"])
                selected = sorted(range(total) if chunks is None else set(chunks))
                if not selected or any(not 0 <= chunk < total for chunk in selected):
                    raise ValueError("Choose at least one existing source passage")
                budget = len(selected) if budget is None else budget
                binding, target = self._execution(w, engine, provider_id)
                with w.session(activation) as (session, release):
                    scope = session.scope.model_dump(mode="json")
                job_id = uuid4().hex
                record = dict(
                    id=job_id,
                    runtime=True,
                    source_id=source_id,
                    source_title=source["title"],
                    activation=release.activation_id,
                    engine=engine,
                    provider_id=provider_id,
                    share_context=share_context,
                    auto_approve=auto_approve,
                    chunks=selected,
                    budget=budget,
                    binding=binding,
                    scope=scope,
                    created_at=_stamp(),
                    updated_at=_stamp(),
                    consent_target=target,
                    consent_at=_stamp() if target else None,
                )
                spec = JobSpec(
                    job_id=job_id,
                    claim_budget=budget,
                    tasks=tuple(
                        TaskSpec(
                            task_id=_task_id(i),
                            kind=PASSAGE,
                            depends_on=prerequisites,
                            max_attempts=3,
                        )
                        for i in selected
                    ),
                )
                w.put(KIND, job_id, record)
                self.queue.submit(spec)
        return self.read(job_id)

    def _check_binding(self, w, record):
        actual, _ = self._execution(w, record["engine"], record["provider_id"])
        if actual != record["binding"]:
            raise ValueError(
                "The extraction settings or consented provider changed. Start a new job."
            )

    def _prepare(self, record, chunk):
        with self._transaction() as w:
            self._check_binding(w, record)
            key = _out_key(record["id"], chunk)
            scope = GraphScope.model_validate(record["scope"])
            try:
                saved = w.get("job-input", key)
                scope = GraphScope.model_validate(saved["scope"])
            except Missing:
                # Explicit fast-iteration mode may see earlier publications, but
                # a retried passage always reopens its original scope.
                if record["auto_approve"]:
                    with w.session(record["activation"]) as (session, _):
                        scope = session.scope
                w.put("job-input", key, {"scope": scope.model_dump(mode="json")})
            return queued_passages.prepare(w, record, chunk, scope)

    def _bind_operation(self, record, chunk, operation_id):
        with self._transaction() as w:
            self._check_binding(w, record)
            key = _out_key(record["id"], chunk)
            data = w.get("job-input", key)
            if data.get("operation_id", operation_id) != operation_id:
                raise ValueError(
                    "The pinned extraction operation changed; no model request was sent"
                )
            if "operation_id" not in data:
                w.put("job-input", key, {**data, "operation_id": operation_id})

    @staticmethod
    def _verify_artifact(w, record, chunk, artifact):
        saved = w.get("job-input", _out_key(record["id"], chunk))
        operation = artifact.candidates.operation
        source = w.get("source", record["source_id"])
        subject, original = w.subject(source, chunk)
        if (
            artifact.phase != "linked"
            or operation.operation_id != saved["operation_id"]
            or operation.exposure.scope != GraphScope.model_validate(saved["scope"])
            or operation.profile.ontology_release != record["activation"]
            or operation.subject != subject
        ):
            raise ValueError("The saved candidate artifact does not match the pinned passage")
        operation.subject.verify(original)

    def _execute(self, ctx):
        record = self._load(ctx.claim.job_id)
        chunk = _chunk(ctx.claim.spec.task_id)
        run_id = f"extract-job:{record['id']}:{chunk}"
        key = queued_passages.artifact_ref(record["id"], chunk)
        artifact = self.artifacts.find(key)
        report = (
            {"linking": artifact.linking.model_dump(mode="json")}
            if artifact and artifact.linking
            else {}
        )
        if artifact is None:
            ctx.report(TaskProgress(stage="preparing-passage"))
            try:
                inputs = self._prepare(record, chunk)
                artifact, report, failure = queued_passages.compute(
                    ctx,
                    inputs,
                    record,
                    bind=lambda identity: self._bind_operation(record, chunk, identity),
                    run_id=run_id,
                )
            except ValueError:
                self._save_failure(
                    record,
                    chunk,
                    "Extraction failed. Check the pinned input and model configuration.",
                )
                return TaskResult(error_code="extraction-failed")
            if failure or artifact is None:
                if failure:
                    self._save_failure(record, chunk, failure)
                return TaskResult(error_code=failure)
            if ctx.should_abort():
                return TaskResult()
            self.artifacts.put(key, artifact)
        return self._stage(ctx, record, chunk, artifact, report)

    def _save_failure(self, record, chunk, reason):
        with self._transaction() as w:
            w.put(
                "job-output",
                _out_key(record["id"], chunk),
                {
                    "chunk": chunk,
                    "id": None,
                    "engine": record["engine"],
                    "failed": True,
                    "report": {"reason": reason},
                },
            )

    def _stage(self, ctx, record, chunk, artifact, report):
        candidates, gaps = artifact.candidates, artifact.gaps
        ctx.report(TaskProgress(stage="staging"))
        with self._transaction() as w:
            self._verify_artifact(w, record, chunk, artifact)
            if not ctx.authorize_commit():
                return TaskResult()
            handle = None
            recovered = ctx.claim.attempt > 1
            if candidates.entities or candidates.relations or gaps:
                ledger = workflow.staging(w)
                handle = ledger.proposal_id(candidates, gaps)
                row = ledger.find(handle)
                if row is None:
                    w.require_capacity("proposal")
                else:
                    recovered = True
                ledger.stage(candidates, gaps)
                w.put(
                    "proposal", handle, {"id": handle, "engine": record["engine"], "report": report}
                )
                if record["auto_approve"] and not any(r["id"] == handle for r in w.rows("receipt")):
                    ctx.report(TaskProgress(stage="publishing"))
                    workflow._auto_approve_and_publish(
                        w,
                        handle,
                        source=w.get("source", record["source_id"]),
                        ontology=w.release(record["activation"], at=point()),
                    )
                result = jsonable_encoder(workflow.proposal_view(w, ledger.get(handle)))
            else:
                result = {"id": None, "engine": record["engine"], "report": report}
            w.put(
                "job-output",
                _out_key(record["id"], chunk),
                {**result, "chunk": chunk, "recovered": recovered},
            )
        return TaskResult(output_ref=handle)

    def _recover(self, task):
        chunk = _chunk(task.spec.task_id)
        artifact = self.artifacts.find(queued_passages.artifact_ref(task.job_id, chunk))
        if artifact is None:
            return None  # Provider work may be uncertain. No automatic replay.
        record = self._load(task.job_id)
        with self._transaction() as w:
            self._verify_artifact(w, record, chunk, artifact)
            try:
                output = w.get("job-output", _out_key(task.job_id, chunk))
                if not output.get("failed"):
                    candidates, gaps = artifact.candidates, artifact.gaps
                    handle = output.get("id")
                    if candidates.entities or candidates.relations or gaps:
                        ledger = workflow.staging(w)
                        if (
                            handle != ledger.proposal_id(candidates, gaps)
                            or ledger.find(handle) is None
                        ):
                            raise ValueError(
                                "The staging receipt does not match the saved candidates"
                            )
                    elif handle is not None:
                        raise ValueError("An empty passage cannot have a staging receipt")
                    return RecoveryDecision(outcome="committed", output_ref=handle)
            except Missing:
                pass
        return RecoveryDecision(outcome="retry-safe")  # Uses saved candidates, not the model.

    def _records(self, db, job_id=None):
        rows = db.execute(
            "SELECT data FROM catalog WHERE kind = ? AND (? IS NULL OR id = ?)",
            (KIND, job_id, job_id),
        )
        return [json.loads(row[0]) for row in rows]

    def _view(self, db, record, receipts):
        if not record.get("runtime"):
            return _shape(
                {
                    **record,
                    "legacy": True,
                    "status": "completed" if record["status"] == "completed" else "stopped",
                    "current_chunk": None,
                    "note": "Legacy job history is read-only. Start a new job for unfinished passages.",
                },
                record["results"],
                receipts,
            )
        snapshot = self.queue.snapshot(record["id"])
        output = {
            row["chunk"]: row
            for (data,) in db.execute(
                "SELECT data FROM catalog WHERE kind = 'job-output' AND id GLOB ?",
                (record["id"] + ":*",),
            )
            if (row := json.loads(data))
        }
        results = []
        tasks = []
        active = None
        for task in snapshot.tasks:
            chunk = _chunk(task.spec.task_id)
            view = task.model_dump(mode="json", exclude={"spec"})
            tasks.append({**view, "chunk": chunk, "id": task.spec.task_id, "kind": task.spec.kind})
            if task.status in {"running", "abort-requested"}:
                active = chunk
            elif task.status == "succeeded":
                data = output.get(
                    chunk, {"chunk": chunk, "engine": record["engine"], "id": task.output_ref}
                )
                results.append({**data, "published": task.output_ref in receipts})
            elif task.status in {"failed", "interrupted"}:
                data = output.get(chunk, {}) if output.get(chunk, {}).get("failed") else {}
                results.append(
                    {
                        "chunk": chunk,
                        "id": None,
                        "engine": record["engine"],
                        "failed": True,
                        "report": {"reason": task.error_code},
                        **data,
                    }
                )
        state, note = _status(snapshot, active)
        return _shape(
            {
                **record,
                "status": state,
                "current_chunk": active,
                "tasks": tasks,
                "note": note,
                "error": self.worker.error,
                "event_cursor": snapshot.event_cursor,
            },
            results,
            receipts,
        )

    @staticmethod
    def _receipts(db):
        return {row[0] for row in db.execute("SELECT id FROM catalog WHERE kind = 'receipt'")}

    def read(self, job_id):
        with self._catalog() as db:
            records = self._records(db, job_id)
            if not records:
                raise Missing(f"Unknown extraction job: {job_id}")
            return self._view(db, records[0], self._receipts(db))

    def recent(self):
        with self._catalog() as db:
            receipts = self._receipts(db)
            rows = []
            for record in self._records(db):
                try:
                    rows.append(self._view(db, record, receipts))
                except JobQueueError:
                    continue  # Metadata without an accepted queue submission.
        live = sum(row["status"] in LIVE_STATUSES for row in rows)
        rows.sort(
            key=lambda row: (
                row["current_chunk"] is not None,
                row["status"] in LIVE_STATUSES,
                row["created_at"],
            ),
            reverse=True,
        )
        return {
            "jobs": rows[:12],
            "live": bool(live),
            "active": sum(row["current_chunk"] is not None for row in rows),
            "workers": WORKERS,
        }

    def _require_runtime(self, job_id):
        record = self._load(job_id)
        if not record.get("runtime"):
            raise ValueError("Legacy job history is read-only; submit a new job")
        return record

    def stop(self, job_id):
        with self._guard:
            self._require_runtime(job_id)
            if self.read(job_id)["status"] not in LIVE_STATUSES - {"stopping", "aborting"}:
                raise ValueError("This job is not running")
            self.queue.pause(job_id)
        return self.read(job_id)

    def abort(self, job_id, task_id=None):
        with self._guard:
            self._require_runtime(job_id)
            self.queue.abort(job_id, task_id)
        return self.read(job_id)

    def resume(self, job_id, *, consent=False, budget=None):
        with self._guard:
            record = self._require_runtime(job_id)
            if self.read(job_id)["status"] not in {"stopped", "failed"}:
                raise ValueError("Only a stopped or failed job can be resumed")
            with self._transaction() as w:
                workflow.require_consented(
                    w, record["engine"], consent, provider_id=record["provider_id"], plural=True
                )
                self._check_binding(w, record)
                if record["consent_target"]:
                    record["consent_at"] = _stamp()
                record["budget"] = budget if budget is not None else record["budget"]
                w.put(KIND, job_id, record)
            self.queue.pause(job_id)
            for task in self.queue.snapshot(job_id).tasks:
                if task.status == "interrupted":
                    interrupted = self.queue.interrupted_task(job_id, task.spec.task_id)
                    decision = self._recover(interrupted)
                    if decision is not None:
                        self.queue.resolve_interrupted(interrupted, decision)
                        continue
                if (
                    task.status in {"failed", "interrupted"}
                    and not task.commit_authorized
                    and not task.abort_requested
                    and task.attempt < task.spec.max_attempts
                ):
                    self.queue.retry(job_id, task.spec.task_id)
            self.queue.resume(job_id, claim_budget=record["budget"])
        return self.read(job_id)

    def events(self, job_id, after, limit):
        self._require_runtime(job_id)
        entries = self.queue.events(after=after, limit=limit, job_id=job_id)
        return {"events": entries, "cursor": entries[-1].cursor if entries else after}

    def reset_workspace(self):
        with self._guard:
            if self.recent()["live"]:
                raise ValueError(
                    "Stop or abort active extraction jobs before resetting the workspace"
                )
            self.shutdown()
            try:
                return self._workspace.reset()
            finally:
                self._open()
                self.startup()


def _status(snapshot, active):
    states = {task.status for task in snapshot.tasks}
    if snapshot.control == "aborted":
        return (
            ("aborting", "Abort requested; waiting for the in-flight passage")
            if active is not None
            else ("aborted", None)
        )
    if active is not None:
        return (
            ("stopping", "Stop requested: the in-flight passage finishes first.")
            if snapshot.control == "paused"
            else ("running", None)
        )
    if states == {"succeeded"}:
        return "completed", None
    if states <= {"succeeded", "aborted"}:
        return "completed", "Cancelled passages were not processed."
    if snapshot.control == "paused":
        return "stopped", "Stopped by request; resume continues unfinished passages."
    if "budget-wait" in states:
        return "stopped", "Passage budget exhausted; resume for another segment."
    if states & {"queued", "scheduled", "retry-wait"}:
        return "queued", None
    if "blocked" in states:
        return (
            "blocked",
            "Waiting for a prerequisite passage. Failed prerequisites must be resolved or the job aborted.",
        )
    return (
        "stopped",
        "Unfinished passages include failed or interrupted attempts. Resume can retry within their budgets.",
    )
