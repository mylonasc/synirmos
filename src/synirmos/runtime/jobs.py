"""Local durable job plans and a serial task queue, independent of job handlers.

Use a dedicated SQLite file in a trusted local workspace. The queue records
artifact references, not provider inputs, credentials or graph writes. A
handler must make its artifact durable before reporting the reference here.
"""

from __future__ import annotations

import fcntl
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

_APPLICATION_ID = 0x53594A42  # SYJB
_SCHEMA_VERSION = 3
_PROGRESS_LIMIT = 256
_Key = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^\S+$")]
_Ref = Annotated[str, StringConstraints(min_length=1, max_length=512, pattern=r"^\S+$")]
_Code = Annotated[str, StringConstraints(max_length=64, pattern=r"^[a-z][a-z0-9_.-]*$")]
TaskState = Literal["pending", "running", "succeeded", "failed", "interrupted", "aborted"]
TaskStatus = Literal[
    "queued",
    "scheduled",
    "blocked",
    "paused",
    "retry-wait",
    "budget-wait",
    "running",
    "abort-requested",
    "succeeded",
    "failed",
    "interrupted",
    "aborted",
]
JobControl = Literal["active", "paused", "aborted"]
EventKind = Literal[
    "submitted",
    "started",
    "progress",
    "succeeded",
    "failed",
    "paused",
    "resumed",
    "retry-scheduled",
    "abort-requested",
    "aborted",
    "interrupted",
    "commit-authorized",
    "reconciled",
    "recovery-failed",
]


class JobQueueError(ValueError):
    """A job plan conflicts with queue state or a transition is invalid."""


class DispatcherBusy(JobQueueError):
    """The queue is already owned by a local dispatcher."""


class _Value(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class Dependency(_Value):
    """Wait for a task's success and, optionally, its durable output reference."""

    task_id: _Key
    job_id: _Key | None = None  # None refers to a task in the submitted job.
    requires_output: bool = False


class TaskSpec(_Value):
    task_id: _Key
    kind: _Key
    input_ref: _Ref | None = None
    depends_on: tuple[Dependency, ...] = Field(default=(), max_length=64)
    max_attempts: int = Field(default=1, ge=1, le=16)
    retry_delay_seconds: int = Field(default=0, ge=0, le=86_400)


class JobSpec(_Value):
    version: Literal[1] = 1
    job_id: _Key
    tasks: tuple[TaskSpec, ...] = Field(min_length=1, max_length=1024)
    not_before: AwareDatetime | None = None
    claim_budget: int | None = Field(default=None, ge=1, le=1024)

    @field_validator("not_before")
    @classmethod
    def _utc(cls, value: datetime | None) -> datetime | None:
        return value.astimezone(UTC) if value is not None else None


class TaskResult(_Value):
    """Success (optionally with an output) or a failure with a diagnostic code."""

    output_ref: _Ref | None = None
    error_code: _Code | None = None
    retryable: bool = False

    @model_validator(mode="after")
    def _validate_outcome(self) -> TaskResult:
        if self.output_ref is not None and self.error_code is not None:
            raise ValueError("failed attempts cannot provide an output reference")
        if self.retryable and self.error_code is None:
            raise ValueError("only failed attempts can be retried")
        return self


class TaskProgress(_Value):
    """A short stage code and optional measured units (not free-text diagnostics)."""

    stage: _Code
    completed: int | None = Field(default=None, ge=0, le=2**63 - 1)
    total: int | None = Field(default=None, ge=1, le=2**63 - 1)
    attempt_index: int | None = Field(default=None, ge=1)
    attempt_limit: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _validate_units(self) -> TaskProgress:
        if self.total is not None and (self.completed is None or self.completed > self.total):
            raise ValueError("total requires completed units within its range")
        if (self.attempt_index is None) != (self.attempt_limit is None) or (
            self.attempt_index is not None
            and self.attempt_limit is not None
            and self.attempt_index > self.attempt_limit
        ):
            raise ValueError("attempt ordinal requires an allowance and must be within it")
        return self


class DependencyView(_Value):
    job_id: str
    task_id: str
    requires_output: bool
    state: TaskState
    output_ref: str | None

    @property
    def satisfied(self) -> bool:
        return self.state == "succeeded" and (
            not self.requires_output or self.output_ref is not None
        )


class TaskView(_Value):
    spec: TaskSpec
    status: TaskStatus
    attempt: int
    output_ref: str | None
    error_code: str | None
    dependencies: tuple[DependencyView, ...]
    started_at: datetime | None
    retry_at: datetime | None
    progress: TaskProgress | None
    abort_requested: bool
    commit_authorized: bool


class JobSnapshot(_Value):
    job_id: str
    not_before: datetime | None
    tasks: tuple[TaskView, ...]
    event_cursor: int
    control: JobControl
    remaining_claims: int | None = None


class TaskClaim(_Value):
    job_id: str
    spec: TaskSpec
    attempt: int
    claim_id: str
    dependencies: tuple[DependencyView, ...]


class InterruptedTask(_Value):
    job_id: str
    spec: TaskSpec
    attempt: int
    claim_id: str
    abort_requested: bool
    commit_authorized: bool
    dependencies: tuple[DependencyView, ...]


class RecoveryDecision(_Value):
    """Verified completion, or confirmation that an attempt can be safely replayed."""

    outcome: Literal["committed", "retry-safe"]
    output_ref: _Ref | None = None

    @model_validator(mode="after")
    def _validate_output(self) -> RecoveryDecision:
        if self.outcome == "retry-safe" and self.output_ref is not None:
            raise ValueError("a retry-safe decision cannot provide an output")
        return self


class JobEvent(_Value):
    cursor: int
    job_id: str
    task_id: str | None
    attempt: int | None
    kind: EventKind
    at: datetime
    progress: TaskProgress | None = None
    error_code: str | None = None


_SCHEMA = (
    """CREATE TABLE jobs (
        seq INTEGER PRIMARY KEY, job_id TEXT NOT NULL UNIQUE,
        spec TEXT NOT NULL, not_before TEXT
    )""",
    """CREATE TABLE tasks (
        job_id TEXT NOT NULL REFERENCES jobs(job_id), task_id TEXT NOT NULL,
        position INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
        attempt INTEGER NOT NULL DEFAULT 0, claim_id TEXT, output_ref TEXT, error_code TEXT,
        PRIMARY KEY (job_id, task_id)
    )""",
    "CREATE INDEX task_ready ON tasks(state, job_id, position)",
    "CREATE UNIQUE INDEX one_running ON tasks(state) WHERE state = 'running'",
    """CREATE TABLE dependencies (
        job_id TEXT NOT NULL, task_id TEXT NOT NULL, position INTEGER NOT NULL,
        upstream_job TEXT NOT NULL, upstream_task TEXT NOT NULL, requires_output INTEGER NOT NULL,
        PRIMARY KEY (job_id, task_id, position),
        FOREIGN KEY (job_id, task_id) REFERENCES tasks(job_id, task_id),
        FOREIGN KEY (upstream_job, upstream_task) REFERENCES tasks(job_id, task_id)
    )""",
    """CREATE TABLE events (
        cursor INTEGER PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(job_id),
        task_id TEXT, attempt INTEGER, kind TEXT NOT NULL, at TEXT NOT NULL
    )""",
)

# Additive migration; existing plans validate with the new single-attempt default.
_LIFECYCLE_SCHEMA = (
    "ALTER TABLE jobs ADD COLUMN control TEXT NOT NULL DEFAULT 'active'",
    "ALTER TABLE tasks ADD COLUMN managed INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE tasks ADD COLUMN started_at TEXT",
    "ALTER TABLE tasks ADD COLUMN retry_at TEXT",
    "ALTER TABLE tasks ADD COLUMN abort_requested INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE tasks ADD COLUMN commit_authorized INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE tasks ADD COLUMN progress_count INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE tasks ADD COLUMN progress TEXT",
    "ALTER TABLE events ADD COLUMN progress TEXT",
    "ALTER TABLE events ADD COLUMN error_code TEXT",
)

_PARALLEL_SCHEMA = (
    "DROP INDEX one_running",
    "CREATE UNIQUE INDEX one_running_per_job ON tasks(job_id) WHERE state = 'running'",
    "ALTER TABLE jobs ADD COLUMN remaining_claims INTEGER",
    "CREATE INDEX event_by_job ON events(job_id, cursor)",
)

_READY = """SELECT t.job_id, t.task_id, t.position, j.spec, t.attempt
FROM tasks t JOIN jobs j ON j.job_id = t.job_id
WHERE t.state = 'pending' AND (j.not_before IS NULL OR j.not_before <= ?)
AND j.control = 'active' AND (t.retry_at IS NULL OR t.retry_at <= ?)
AND (j.remaining_claims IS NULL OR j.remaining_claims > 0)
AND NOT EXISTS (SELECT 1 FROM tasks r WHERE r.state = 'running' AND r.job_id = t.job_id)
AND NOT EXISTS (
    SELECT 1 FROM dependencies d JOIN tasks u
      ON (u.job_id, u.task_id) = (d.upstream_job, d.upstream_task)
    WHERE (d.job_id, d.task_id) = (t.job_id, t.task_id)
      AND (u.state != 'succeeded' OR (d.requires_output AND u.output_ref IS NULL))
)
ORDER BY j.seq, t.position LIMIT 1"""


def _dependency_rows(
    db: sqlite3.Connection, job_id: str, task_id: str | None = None
) -> dict[str, tuple[DependencyView, ...]]:
    rows = db.execute(
        """SELECT d.task_id, d.requires_output, u.job_id, u.task_id, u.state, u.output_ref
        FROM dependencies d JOIN tasks u
          ON (u.job_id, u.task_id) = (d.upstream_job, d.upstream_task)
        WHERE d.job_id = ? AND (? IS NULL OR d.task_id = ?) ORDER BY d.task_id, d.position""",
        (job_id, task_id, task_id),
    )
    views: dict[str, list[DependencyView]] = {}
    for task_id, required, upstream_job, upstream_task, state, output_ref in rows:
        views.setdefault(task_id, []).append(
            DependencyView(
                job_id=upstream_job,
                task_id=upstream_task,
                requires_output=bool(required),
                state=state,
                output_ref=output_ref,
            )
        )
    return {key: tuple(value) for key, value in views.items()}


def _plan_dependencies(job: JobSpec) -> list[tuple[str, str, int, str, str, bool]]:
    task_ids = {task.task_id for task in job.tasks}
    if len(task_ids) != len(job.tasks):
        raise JobQueueError("duplicate task ID")
    graph: dict[str, list[str]] = {}
    edges = []
    for task in job.tasks:
        local = graph.setdefault(task.task_id, [])
        seen: set[tuple[str, str]] = set()
        for position, dep in enumerate(task.depends_on):
            upstream_job = dep.job_id or job.job_id
            key = (upstream_job, dep.task_id)
            if key in seen:
                raise JobQueueError("duplicate dependency")
            seen.add(key)
            if upstream_job == job.job_id:
                if dep.task_id not in task_ids:
                    raise JobQueueError(f"unknown prerequisite task: {dep.task_id}")
                local.append(dep.task_id)
            edges.append((job.job_id, task.task_id, position, *key, dep.requires_output))
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        raise JobQueueError("cyclic task dependencies") from exc
    return edges


def _status(
    row: sqlite3.Row,
    control: JobControl,
    now: str,
    scheduled: bool,
    dependencies: tuple[DependencyView, ...],
) -> TaskStatus:
    if row["state"] != "pending":
        if row["state"] == "running" and row["abort_requested"]:
            return "abort-requested"
        return row["state"]
    if control == "paused":
        return "paused"
    if not all(dep.satisfied for dep in dependencies):
        return "blocked"
    if row["retry_at"] is not None and row["retry_at"] > now:
        return "retry-wait"
    return "scheduled" if scheduled else "queued"


def _stamp(at: str | None) -> datetime | None:
    return datetime.fromisoformat(at) if at is not None else None


def _progress(raw: str | None) -> TaskProgress | None:
    return TaskProgress.model_validate_json(raw) if raw is not None else None


class SqliteJobQueue:
    """Durable claims, lifecycle controls, and progress for a local queue.

    One claim per job can be active. A single managed dispatcher owns the
    bounded parallel worker pool. Manual claims remain queue-wide serial.
    """

    def __init__(self, path: Path, *, clock: Callable[[], datetime] | None = None) -> None:
        self._path = Path(path).resolve()
        self._clock = clock or (lambda: datetime.now(UTC))
        with self._transaction(write=True) as db:
            app_id = db.execute("PRAGMA application_id").fetchone()[0]
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if (app_id, version) == (_APPLICATION_ID, _SCHEMA_VERSION):
                return
            if app_id != _APPLICATION_ID or version not in (1, 2):
                if (
                    app_id
                    or version
                    or db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
                ):
                    raise JobQueueError("not a supported Synirmos job queue database")
                for statement in _SCHEMA:
                    db.execute(statement)
                db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
            if version < 2:
                for statement in _LIFECYCLE_SCHEMA:
                    db.execute(statement)
            for statement in _PARALLEL_SCHEMA:
                db.execute(statement)
            db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    @contextmanager
    def _worker_lock(self) -> Iterator[None]:
        # Keep the file on disk: removing a held lock file can create two owners.
        with self._path.with_suffix(self._path.suffix + ".worker.lock").open("ab") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise DispatcherBusy("queue already has a dispatcher") from exc
            yield

    @contextmanager
    def _transaction(self, *, write: bool) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self._path, timeout=5, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            with db:
                yield db

    def _now(self) -> str:
        now = self._clock()
        if now.utcoffset() is None:
            raise JobQueueError("queue clock must be timezone-aware")
        return now.astimezone(UTC).isoformat(timespec="microseconds")

    @staticmethod
    def _event(
        db: sqlite3.Connection,
        job_id: str,
        kind: EventKind,
        at: str,
        task_id: str | None = None,
        attempt: int | None = None,
        *,
        progress: str | None = None,
        error_code: str | None = None,
    ) -> None:
        db.execute(
            """INSERT INTO events(job_id, task_id, attempt, kind, at, progress, error_code)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (job_id, task_id, attempt, kind, at, progress, error_code),
        )

    def submit(self, spec: JobSpec) -> str:
        """Atomically enqueue one plan. Existing jobs can only be referenced backwards."""
        edges = _plan_dependencies(spec)
        encoded = spec.model_dump_json()
        due = spec.not_before.isoformat(timespec="microseconds") if spec.not_before else None
        with self._transaction(write=True) as db:
            existing = db.execute(
                "SELECT spec FROM jobs WHERE job_id = ?", (spec.job_id,)
            ).fetchone()
            if existing is not None:
                if JobSpec.model_validate_json(existing[0]) != spec:
                    raise JobQueueError("job ID reuse with a different plan")
                return spec.job_id
            db.execute(
                "INSERT INTO jobs(job_id, spec, not_before, remaining_claims) VALUES (?, ?, ?, ?)",
                (spec.job_id, encoded, due, spec.claim_budget),
            )
            db.executemany(
                "INSERT INTO tasks(job_id, task_id, position) VALUES (?, ?, ?)",
                ((spec.job_id, task.task_id, index) for index, task in enumerate(spec.tasks)),
            )
            try:
                db.executemany("INSERT INTO dependencies VALUES (?, ?, ?, ?, ?, ?)", edges)
            except sqlite3.IntegrityError as exc:
                raise JobQueueError("unknown prerequisite in another job") from exc
            self._event(db, spec.job_id, "submitted", self._now())
        return spec.job_id

    def claim(self) -> TaskClaim | None:
        """Claim work manually when no managed dispatcher owns the queue."""
        try:
            with self._worker_lock():
                return self._claim(managed=False)
        except DispatcherBusy:
            return None

    def _claim(self, *, managed: bool, capacity: int = 1) -> TaskClaim | None:
        with self._transaction(write=True) as db:
            if (
                db.execute("SELECT count(*) FROM tasks WHERE state = 'running'").fetchone()[0]
                >= capacity
            ):
                return None
            now = self._now()
            row = db.execute(_READY, (now, now)).fetchone()
            if row is None:
                return None
            job_id, task_id = row["job_id"], row["task_id"]
            db.execute(
                "UPDATE jobs SET remaining_claims = remaining_claims - 1 WHERE job_id = ?",
                (job_id,),
            )
            attempt = row["attempt"] + 1
            claim_id = uuid4().hex
            db.execute(
                """UPDATE tasks SET state = 'running', attempt = ?, claim_id = ?, managed = ?,
                    started_at = ?, retry_at = NULL, progress = NULL, progress_count = 0,
                    error_code = NULL, commit_authorized = 0
                WHERE job_id = ? AND task_id = ?""",
                (attempt, claim_id, managed, now, job_id, task_id),
            )
            self._event(db, job_id, "started", now, task_id, attempt)
            return TaskClaim(
                job_id=job_id,
                spec=JobSpec.model_validate_json(row["spec"]).tasks[row["position"]],
                attempt=attempt,
                claim_id=claim_id,
                dependencies=_dependency_rows(db, job_id, task_id).get(task_id, ()),
            )

    def finish(self, claim: TaskClaim, result: TaskResult) -> None:
        """Finish only the currently running attempt, atomically with its event."""
        job_id, task_id, attempt = claim.job_id, claim.spec.task_id, claim.attempt
        with self._transaction(write=True) as db:
            row = self._running(db, claim)
            now = self._now()
            state, kind, output, retry_at = self._finish_state(row, claim, result, now)
            db.execute(
                """UPDATE tasks SET state = ?, output_ref = ?, error_code = ?, claim_id = ?,
                    retry_at = ?, abort_requested = ?, commit_authorized = ?
                WHERE job_id = ? AND task_id = ?""",
                (
                    state,
                    output,
                    result.error_code,
                    claim.claim_id if state == "interrupted" else None,
                    retry_at,
                    state == "interrupted" and row["abort_requested"],
                    state == "interrupted" and row["commit_authorized"],
                    job_id,
                    task_id,
                ),
            )
            self._event(db, job_id, kind, now, task_id, attempt, error_code=result.error_code)

    @staticmethod
    def _finish_state(
        row: sqlite3.Row, claim: TaskClaim, result: TaskResult, now: str
    ) -> tuple[TaskState, EventKind, str | None, str | None]:
        if row["abort_requested"] and not row["commit_authorized"]:
            return "aborted", "aborted", None, None
        if result.error_code is None:
            return "succeeded", "succeeded", result.output_ref, None
        if row["commit_authorized"]:
            return "interrupted", "interrupted", None, None
        if result.retryable and claim.attempt < claim.spec.max_attempts:
            retry_at = datetime.fromisoformat(now) + timedelta(
                seconds=claim.spec.retry_delay_seconds
            )
            return "pending", "retry-scheduled", None, retry_at.isoformat(timespec="microseconds")
        return "failed", "failed", None, None

    @staticmethod
    def _running(db: sqlite3.Connection, claim: TaskClaim) -> sqlite3.Row:
        row = db.execute(
            """SELECT t.*, j.spec FROM tasks t JOIN jobs j USING(job_id)
            WHERE t.job_id = ? AND t.task_id = ? AND attempt = ? AND claim_id = ?
                AND state = 'running'""",
            (claim.job_id, claim.spec.task_id, claim.attempt, claim.claim_id),
        ).fetchone()
        if (
            row is None
            or JobSpec.model_validate_json(row["spec"]).tasks[row["position"]] != claim.spec
        ):
            raise JobQueueError("not the current running task attempt")
        return row

    def report(self, claim: TaskClaim, progress: TaskProgress) -> bool:
        """Persist a stage and event. Return false after abort or the per-attempt event cap."""
        with self._transaction(write=True) as db:
            row = self._running(db, claim)
            if row["abort_requested"] or row["progress_count"] >= _PROGRESS_LIMIT:
                return False
            encoded = progress.model_dump_json()
            db.execute(
                """UPDATE tasks SET progress = ?, progress_count = progress_count + 1
                WHERE job_id = ? AND task_id = ?""",
                (encoded, claim.job_id, claim.spec.task_id),
            )
            self._event(
                db,
                claim.job_id,
                "progress",
                self._now(),
                claim.spec.task_id,
                claim.attempt,
                progress=encoded,
            )
            return True

    def should_abort(self, claim: TaskClaim) -> bool:
        with self._transaction(write=False) as db:
            return bool(self._running(db, claim)["abort_requested"])

    def authorize_commit(self, claim: TaskClaim) -> bool:
        """Linearize an external-write decision against abort, NOT the write itself.

        Request immediately before one idempotent side effect. If the claim
        fails or disappears after authorization, reconcile before any replay.
        """
        with self._transaction(write=True) as db:
            row = self._running(db, claim)
            if row["commit_authorized"]:
                return True
            if row["abort_requested"]:
                return False
            db.execute(
                "UPDATE tasks SET commit_authorized = 1 WHERE job_id = ? AND task_id = ?",
                (claim.job_id, claim.spec.task_id),
            )
            self._event(
                db,
                claim.job_id,
                "commit-authorized",
                self._now(),
                claim.spec.task_id,
                claim.attempt,
            )
            return True

    @staticmethod
    def _control(db: sqlite3.Connection, job_id: str) -> JobControl:
        row = db.execute("SELECT control FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            raise JobQueueError(f"unknown job: {job_id}")
        return row[0]

    def _set_paused(self, job_id: str, paused: bool) -> bool:
        with self._transaction(write=True) as db:
            current = self._control(db, job_id)
            if current == "aborted":
                raise JobQueueError("cannot pause or resume an aborted job")
            target = "paused" if paused else "active"
            if current == target:
                return False
            db.execute("UPDATE jobs SET control = ? WHERE job_id = ?", (target, job_id))
            self._event(db, job_id, "paused" if paused else "resumed", self._now())
            return True

    def pause(self, job_id: str) -> bool:
        """Prevent new claims while allowing the current one to checkpoint."""
        return self._set_paused(job_id, True)

    def resume(self, job_id: str, *, claim_budget: int | None = None) -> bool:
        """Make unfinished, eligible tasks claimable; do not reset attempts."""
        if claim_budget is None:
            return self._set_paused(job_id, False)
        if type(claim_budget) is not int or not 1 <= claim_budget <= 1024:
            raise JobQueueError("invalid claim budget")
        with self._transaction(write=True) as db:
            if self._control(db, job_id) == "aborted":
                raise JobQueueError("cannot pause or resume an aborted job")
            db.execute(
                "UPDATE jobs SET control = 'active', remaining_claims = ? WHERE job_id = ?",
                (claim_budget, job_id),
            )
            self._event(db, job_id, "resumed", self._now())
            return True

    def abort(self, job_id: str, task_id: str | None = None) -> bool:
        """Abort one task or an entire job. Completed work is not undone."""
        with self._transaction(write=True) as db:
            control = self._control(db, job_id)
            now = self._now()
            changed = task_id is None and control != "aborted"
            if changed:
                db.execute("UPDATE jobs SET control = 'aborted' WHERE job_id = ?", (job_id,))
                self._event(db, job_id, "abort-requested", now)
            rows = db.execute(
                """SELECT * FROM tasks WHERE job_id = ? AND (? IS NULL OR task_id = ?)
                ORDER BY position""",
                (job_id, task_id, task_id),
            ).fetchall()
            if not rows:
                raise JobQueueError(f"unknown task: {task_id}")
            for row in rows:
                changed = self._abort_task(db, row, now) or changed
            return changed

    def _abort_task(self, db: sqlite3.Connection, row: sqlite3.Row, now: str) -> bool:
        if row["state"] in {"succeeded", "aborted"} or row["abort_requested"]:
            return False
        pending = row["state"] == "running" or (
            row["state"] == "interrupted" and row["commit_authorized"]
        )
        job_id, task_id = row["job_id"], row["task_id"]
        db.execute(
            "UPDATE tasks SET state = ?, abort_requested = ?, retry_at = NULL, claim_id = ? "
            "WHERE job_id = ? AND task_id = ?",
            (
                row["state"] if pending else "aborted",
                pending,
                row["claim_id"] if pending else None,
                job_id,
                task_id,
            ),
        )
        kind = "abort-requested" if pending else "aborted"
        self._event(db, job_id, kind, now, task_id, row["attempt"] or None)
        return True

    @staticmethod
    def _task(db: sqlite3.Connection, job_id: str, task_id: str) -> tuple[sqlite3.Row, TaskSpec]:
        row = db.execute(
            "SELECT t.*, j.spec, j.control FROM tasks t JOIN jobs j USING(job_id) "
            "WHERE t.job_id = ? AND t.task_id = ?",
            (job_id, task_id),
        ).fetchone()
        if row is None:
            raise JobQueueError(f"unknown task: {task_id}")
        return row, JobSpec.model_validate_json(row["spec"]).tasks[row["position"]]

    def retry(self, job_id: str, task_id: str) -> None:
        """Retry a failed or interrupted attempt without replenishing its budget.

        For an interrupted external call this is an explicit operator decision;
        after commit authorization, receipt reconciliation is required instead.
        """
        with self._transaction(write=True) as db:
            row, spec = self._task(db, job_id, task_id)
            if (
                row["state"] not in {"failed", "interrupted"}
                or row["commit_authorized"]
                or row["abort_requested"]
                or row["control"] == "aborted"
            ):
                raise JobQueueError("task is not eligible for manual retry")
            if row["attempt"] >= spec.max_attempts:
                raise JobQueueError("task attempt budget exhausted")
            now = self._now()
            db.execute(
                "UPDATE tasks SET state = 'pending', retry_at = NULL, claim_id = NULL "
                "WHERE job_id = ? AND task_id = ?",
                (job_id, task_id),
            )
            self._event(db, job_id, "retry-scheduled", now, task_id, row["attempt"])

    def _interrupt_orphan(self) -> None:
        """Only a worker holding the queue lock may classify its predecessor's claim."""
        with self._transaction(write=True) as db:
            rows = db.execute("SELECT * FROM tasks WHERE state = 'running'").fetchall()
            if any(not row["managed"] for row in rows):
                raise JobQueueError("cannot recover an unmanaged running claim")
            for row in rows:
                self._interrupt_claim(db, row)

    def _interrupt_claim(self, db: sqlite3.Connection, row: sqlite3.Row) -> None:
        job_id, task_id = row["job_id"], row["task_id"]
        code = "worker-interrupted"
        aborted = row["abort_requested"] and not row["commit_authorized"]
        state = "aborted" if aborted else "interrupted"
        db.execute(
            "UPDATE tasks SET state = ?, claim_id = ?, abort_requested = ?, error_code = ? "
            "WHERE job_id = ? AND task_id = ?",
            (
                state,
                None if aborted else row["claim_id"],
                0 if aborted else row["abort_requested"],
                code,
                job_id,
                task_id,
            ),
        )
        self._event(db, job_id, state, self._now(), task_id, row["attempt"], error_code=code)

    def _interrupted(self) -> Iterator[InterruptedTask]:
        cursor = 0
        while True:
            with self._transaction(write=False) as db:
                rows = db.execute(
                    """SELECT t.rowid AS scan_cursor, t.*, j.spec FROM tasks t JOIN jobs j
                    USING(job_id) WHERE t.rowid > ? AND t.state = 'interrupted'
                    ORDER BY t.rowid LIMIT 64""",
                    (cursor,),
                ).fetchall()
                tasks = tuple(self._interrupted_view(db, row) for row in rows)
            if not rows:
                return
            yield from tasks
            cursor = rows[-1]["scan_cursor"]

    def interrupted_task(self, job_id: str, task_id: str) -> InterruptedTask | None:
        """Inspect a specific interrupted attempt before applying a verified recovery decision."""
        with self._transaction(write=False) as db:
            row, _ = self._task(db, job_id, task_id)
            return self._interrupted_view(db, row) if row["state"] == "interrupted" else None

    @staticmethod
    def _interrupted_view(db: sqlite3.Connection, row: sqlite3.Row) -> InterruptedTask:
        job_id, task_id = row["job_id"], row["task_id"]
        return InterruptedTask(
            job_id=job_id,
            spec=JobSpec.model_validate_json(row["spec"]).tasks[row["position"]],
            attempt=row["attempt"],
            claim_id=row["claim_id"],
            abort_requested=bool(row["abort_requested"]),
            commit_authorized=bool(row["commit_authorized"]),
            dependencies=_dependency_rows(db, job_id, task_id).get(task_id, ()),
        )

    def resolve_interrupted(self, task: InterruptedTask, decision: RecoveryDecision) -> bool:
        """Apply a verified receipt or confirm safe replay; never reset spent attempts."""
        job_id, task_id = task.job_id, task.spec.task_id
        with self._transaction(write=True) as db:
            row, spec = self._task(db, job_id, task_id)
            if not self._matches_interrupted(row, spec, task):
                return False
            if decision.outcome == "committed":
                state, error = "succeeded", None
            elif row["abort_requested"] or row["control"] == "aborted":
                state, error = "aborted", None
            elif row["attempt"] >= spec.max_attempts:
                state, error = "failed", "attempt-budget-exhausted"
            else:
                state, error = "pending", None
            db.execute(
                """UPDATE tasks SET state = ?, error_code = ?, output_ref = ?, commit_authorized = 0,
                   claim_id = NULL,
                   abort_requested = 0 WHERE job_id = ? AND task_id = ?""",
                (state, error, decision.output_ref, job_id, task_id),
            )
            self._event(
                db, job_id, "reconciled", self._now(), task_id, task.attempt, error_code=error
            )
            return True

    @staticmethod
    def _matches_interrupted(row: sqlite3.Row, spec: TaskSpec, task: InterruptedTask) -> bool:
        return (
            row["state"] == "interrupted"
            and row["attempt"] == task.attempt
            and row["claim_id"] == task.claim_id
            and spec == task.spec
        )

    def _recovery_failed(self, task: InterruptedTask) -> None:
        with self._transaction(write=True) as db:
            row, spec = self._task(db, task.job_id, task.spec.task_id)
            if self._matches_interrupted(row, spec, task):
                self._event(
                    db,
                    task.job_id,
                    "recovery-failed",
                    self._now(),
                    task.spec.task_id,
                    task.attempt,
                    error_code="recovery-handler-error",
                )

    def snapshot(self, job_id: str) -> JobSnapshot:
        """Read one job and an event high-water mark from the same transaction."""
        with self._transaction(write=False) as db:
            job = db.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if job is None:
                raise JobQueueError(f"unknown job: {job_id}")
            spec = JobSpec.model_validate_json(job["spec"])
            now = self._now()
            scheduled = job["not_before"] is not None and now < job["not_before"]
            dependencies = _dependency_rows(db, job_id)
            rows = db.execute("SELECT * FROM tasks WHERE job_id = ? ORDER BY position", (job_id,))
            tasks = []
            for row in rows:
                upstream = dependencies.get(row["task_id"], ())
                tasks.append(
                    TaskView(
                        spec=spec.tasks[row["position"]],
                        status=(
                            "budget-wait"
                            if row["state"] == "pending"
                            and job["remaining_claims"] == 0
                            and job["control"] == "active"
                            else _status(row, job["control"], now, scheduled, upstream)
                        ),
                        attempt=row["attempt"],
                        output_ref=row["output_ref"],
                        error_code=row["error_code"],
                        dependencies=upstream,
                        started_at=_stamp(row["started_at"]),
                        retry_at=_stamp(row["retry_at"]),
                        progress=_progress(row["progress"]),
                        abort_requested=bool(row["abort_requested"]),
                        commit_authorized=bool(row["commit_authorized"]),
                    )
                )
            cursor = db.execute("SELECT COALESCE(MAX(cursor), 0) FROM events").fetchone()[0]
            return JobSnapshot(
                job_id=job_id,
                not_before=spec.not_before,
                tasks=tuple(tasks),
                event_cursor=cursor,
                control=job["control"],
                remaining_claims=job["remaining_claims"],
            )

    def events(
        self, *, after: int = 0, limit: int = 100, job_id: str | None = None
    ) -> tuple[JobEvent, ...]:
        """Scan queue-wide events; prerequisite changes can affect another job's status."""
        if not 0 <= after <= 2**63 - 1 or not 1 <= limit <= 1000:
            raise JobQueueError("invalid event cursor or page size")
        with self._transaction(write=False) as db:
            if job_id is None:
                rows = db.execute(
                    "SELECT * FROM events WHERE cursor > ? ORDER BY cursor LIMIT ?", (after, limit)
                )
            else:
                rows = db.execute(
                    "SELECT * FROM events WHERE job_id = ? AND cursor > ? ORDER BY cursor LIMIT ?",
                    (job_id, after, limit),
                )
            return tuple(
                JobEvent(
                    **{
                        **dict(row),
                        "at": datetime.fromisoformat(row["at"]),
                        "progress": _progress(row["progress"]),
                    }
                )
                for row in rows
            )
