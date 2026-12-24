"""Local durable job plans and a serial task queue, independent of job handlers.

Use a dedicated SQLite file in a trusted local workspace. The queue records
artifact references, not provider inputs, credentials or graph writes. A
handler must make its artifact durable before reporting the reference here.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator

_APPLICATION_ID = 0x53594A42  # SYJB
_SCHEMA_VERSION = 1
_Key = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^\S+$")]
_Ref = Annotated[str, StringConstraints(min_length=1, max_length=512, pattern=r"^\S+$")]
_Code = Annotated[str, StringConstraints(max_length=64, pattern=r"^[a-z][a-z0-9_.-]*$")]
TaskState = Literal["pending", "running", "succeeded", "failed"]
TaskStatus = Literal["queued", "scheduled", "blocked", "running", "succeeded", "failed"]


class JobQueueError(ValueError):
    """A job plan conflicts with queue state or a transition is invalid."""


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


class JobSpec(_Value):
    version: Literal[1] = 1
    job_id: _Key
    tasks: tuple[TaskSpec, ...] = Field(min_length=1, max_length=1024)
    not_before: AwareDatetime | None = None

    @field_validator("not_before")
    @classmethod
    def _utc(cls, value: datetime | None) -> datetime | None:
        return value.astimezone(UTC) if value is not None else None


class TaskResult(_Value):
    """Success (optionally with an output) or a failure with a diagnostic code."""

    output_ref: _Ref | None = None
    error_code: _Code | None = None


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


class JobSnapshot(_Value):
    job_id: str
    not_before: datetime | None
    tasks: tuple[TaskView, ...]
    event_cursor: int


class TaskClaim(_Value):
    job_id: str
    spec: TaskSpec
    attempt: int
    claim_id: str
    dependencies: tuple[DependencyView, ...]


class JobEvent(_Value):
    cursor: int
    job_id: str
    task_id: str | None
    attempt: int | None
    kind: Literal["submitted", "started", "succeeded", "failed"]
    at: datetime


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

_READY = """SELECT t.job_id, t.task_id, t.position, j.spec, t.attempt
FROM tasks t JOIN jobs j ON j.job_id = t.job_id
WHERE t.state = 'pending' AND (j.not_before IS NULL OR j.not_before <= ?)
AND NOT EXISTS (SELECT 1 FROM tasks WHERE state = 'running')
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
    state: TaskState, scheduled: bool, dependencies: tuple[DependencyView, ...]
) -> TaskStatus:
    if state != "pending":
        return state
    if not all(dep.satisfied for dep in dependencies):
        return "blocked"
    return "scheduled" if scheduled else "queued"


class SqliteJobQueue:
    """Durable claims and lifecycle reads; callers supply the execution loop.

    One claim can be active across all connections. Reopening is read-safe
    during execution and does not infer that an existing worker died. This
    foundation deliberately does not reclaim orphaned attempts automatically.
    """

    def __init__(self, path: Path, *, clock: Callable[[], datetime] | None = None) -> None:
        self._path = Path(path).resolve()
        self._clock = clock or (lambda: datetime.now(UTC))
        with self._transaction(write=True) as db:
            app_id = db.execute("PRAGMA application_id").fetchone()[0]
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if (app_id, version) == (_APPLICATION_ID, _SCHEMA_VERSION):
                return
            if app_id or version or db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                raise JobQueueError("not a supported Synirmos job queue database")
            for statement in _SCHEMA:
                db.execute(statement)
            db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
            db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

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
        kind: str,
        at: str,
        task_id: str | None = None,
        attempt: int | None = None,
    ) -> None:
        db.execute(
            "INSERT INTO events(job_id, task_id, attempt, kind, at) VALUES (?, ?, ?, ?, ?)",
            (job_id, task_id, attempt, kind, at),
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
                "INSERT INTO jobs(job_id, spec, not_before) VALUES (?, ?, ?)",
                (spec.job_id, encoded, due),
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
        """Atomically claim the oldest eligible job's first eligible task."""
        with self._transaction(write=True) as db:
            now = self._now()
            row = db.execute(_READY, (now,)).fetchone()
            if row is None:
                return None
            job_id, task_id = row["job_id"], row["task_id"]
            attempt = row["attempt"] + 1
            claim_id = uuid4().hex
            db.execute(
                """UPDATE tasks SET state = 'running', attempt = ?, claim_id = ?
                WHERE job_id = ? AND task_id = ?""",
                (attempt, claim_id, job_id, task_id),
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
        if result.output_ref is not None and result.error_code is not None:
            raise JobQueueError("failed attempts cannot provide an output reference")
        state = "failed" if result.error_code is not None else "succeeded"
        job_id, task_id, attempt = claim.job_id, claim.spec.task_id, claim.attempt
        with self._transaction(write=True) as db:
            updated = db.execute(
                """UPDATE tasks SET state = ?, output_ref = ?, error_code = ?, claim_id = NULL
                WHERE job_id = ? AND task_id = ? AND attempt = ? AND claim_id = ?
                    AND state = 'running'""",
                (
                    state,
                    result.output_ref,
                    result.error_code,
                    job_id,
                    task_id,
                    attempt,
                    claim.claim_id,
                ),
            )
            if updated.rowcount != 1:
                raise JobQueueError("not the current running task attempt")
            self._event(db, job_id, state, self._now(), task_id, attempt)

    def snapshot(self, job_id: str) -> JobSnapshot:
        """Read one job and an event high-water mark from the same transaction."""
        with self._transaction(write=False) as db:
            job = db.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if job is None:
                raise JobQueueError(f"unknown job: {job_id}")
            spec = JobSpec.model_validate_json(job["spec"])
            scheduled = job["not_before"] is not None and self._now() < job["not_before"]
            dependencies = _dependency_rows(db, job_id)
            rows = db.execute("SELECT * FROM tasks WHERE job_id = ? ORDER BY position", (job_id,))
            tasks = []
            for row in rows:
                upstream = dependencies.get(row["task_id"], ())
                tasks.append(
                    TaskView(
                        spec=spec.tasks[row["position"]],
                        status=_status(row["state"], scheduled, upstream),
                        attempt=row["attempt"],
                        output_ref=row["output_ref"],
                        error_code=row["error_code"],
                        dependencies=upstream,
                    )
                )
            cursor = db.execute("SELECT COALESCE(MAX(cursor), 0) FROM events").fetchone()[0]
            return JobSnapshot(
                job_id=job_id, not_before=spec.not_before, tasks=tuple(tasks), event_cursor=cursor
            )

    def events(self, *, after: int = 0, limit: int = 100) -> tuple[JobEvent, ...]:
        """Scan queue-wide events; prerequisite changes can affect another job's status."""
        if not 0 <= after <= 2**63 - 1 or not 1 <= limit <= 1000:
            raise JobQueueError("invalid event cursor or page size")
        with self._transaction(write=False) as db:
            rows = db.execute(
                "SELECT * FROM events WHERE cursor > ? ORDER BY cursor LIMIT ?", (after, limit)
            )
            return tuple(
                JobEvent(**{**dict(row), "at": datetime.fromisoformat(row["at"])}) for row in rows
            )
