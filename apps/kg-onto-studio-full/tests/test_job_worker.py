import os
from contextlib import closing
from datetime import UTC, datetime, timedelta
from multiprocessing import get_context
from sqlite3 import connect
from threading import Event
from time import monotonic, sleep

import pytest
from kg_onto_studio_full.job_runtime.job_worker import JobDispatcher
from kg_onto_studio_full.job_runtime.jobs import (
    _APPLICATION_ID,
    _SCHEMA,
    Dependency,
    DispatcherBusy,
    JobQueueError,
    JobSpec,
    RecoveryDecision,
    SqliteJobQueue,
    TaskProgress,
    TaskResult,
    TaskSpec,
)
from pydantic import ValidationError


def task(name, **kwargs):
    return TaskSpec(task_id=name, kind=name, **kwargs)


def submit(queue, *tasks):
    queue.submit(JobSpec(job_id="chapter", tasks=tasks))


def statuses(queue):
    return [item.status for item in queue.snapshot("chapter").tasks]


def wait_status(queue, expected):
    deadline = monotonic() + 5
    while statuses(queue) != expected and monotonic() < deadline:
        sleep(0.01)
    assert statuses(queue) == expected


def test_blocking_progress_pause_resume_and_worker_ownership(tmp_path):
    path = tmp_path / "jobs.db"
    queue = SqliteJobQueue(path)
    submit(queue, task("extract"), task("link", depends_on=(Dependency(task_id="extract"),)))
    waiting, release = Event(), Event()
    link_runs = []

    def extract(ctx):
        assert ctx.report(TaskProgress(stage="provider-wait"))
        waiting.set()
        assert release.wait(5)
        assert not ctx.should_abort()
        return TaskResult(output_ref="artifact:1")

    def link(ctx):
        link_runs.append(ctx.claim.dependencies[0].output_ref)
        return TaskResult()

    worker = JobDispatcher(queue, {"extract": extract, "link": link}, poll_interval=0.01)
    assert worker.stop()
    worker.start()
    try:
        assert waiting.wait(5)
        observer = SqliteJobQueue(path)
        with pytest.raises(JobQueueError, match="already running"):
            worker.start()
        other = JobDispatcher(observer, {})
        with pytest.raises(DispatcherBusy):
            other.start()
        assert observer.claim() is None
        snapshot = observer.snapshot("chapter")
        assert snapshot.tasks[0].progress == TaskProgress(stage="provider-wait")
        assert snapshot.tasks[0].started_at is not None
        assert observer.events()[-1].progress == snapshot.tasks[0].progress
        assert observer.pause("chapter") and not observer.pause("chapter")
        assert statuses(queue) == ["running", "paused"]
        release.set()
        wait_status(observer, ["succeeded", "paused"])
        assert link_runs == []
        assert SqliteJobQueue(path).snapshot("chapter").control == "paused"
        assert observer.resume("chapter") and not observer.resume("chapter")
        wait_status(observer, ["succeeded", "succeeded"])
        assert link_runs == ["artifact:1"]
        event_kinds = [e.kind for e in observer.events(after=snapshot.event_cursor)]
        assert event_kinds == ["paused", "succeeded", "resumed", "started", "succeeded"]
    finally:
        release.set()
        assert worker.stop(timeout=5)
    assert worker.error is None


@pytest.mark.parametrize("commit_first", [False, True])
def test_running_abort_and_commit_authorization(tmp_path, commit_first):
    queue = SqliteJobQueue(tmp_path / "jobs.db")
    submit(queue, task("stage"), task("link"))
    waiting, release = Event(), Event()
    writes = []

    def stage(ctx):
        if commit_first:
            assert ctx.authorize_commit()
        waiting.set()
        assert release.wait(5)
        assert ctx.should_abort()
        assert not ctx.report(TaskProgress(stage="late-progress"))
        if ctx.authorize_commit():
            writes.append("staged")
        return TaskResult(output_ref="staged:1")

    worker = JobDispatcher(queue, {"stage": stage}, poll_interval=0.01)
    worker.start()
    try:
        assert waiting.wait(5)
        assert not worker.stop(timeout=0.01)
        with pytest.raises(DispatcherBusy):
            JobDispatcher(queue, {}).start()
        assert queue.abort("chapter")
        assert not queue.abort("chapter")
        assert statuses(queue) == ["abort-requested", "aborted"]
        with pytest.raises(JobQueueError, match="aborted job"):
            queue.resume("chapter")
    finally:
        release.set()
        assert worker.stop(timeout=5)
    assert writes == (["staged"] if commit_first else [])
    assert statuses(queue) == ["succeeded" if commit_first else "aborted", "aborted"]
    output = queue.snapshot("chapter").tasks[0].output_ref
    assert output == ("staged:1" if commit_first else None)


def test_task_abort_blocks_only_its_dependents(tmp_path):
    queue = SqliteJobQueue(tmp_path / "jobs.db")
    submit(queue, task("x"), task("y", depends_on=(Dependency(task_id="x"),)), task("z"))
    with pytest.raises(JobQueueError, match="unknown task"):
        queue.abort("chapter", "missing")
    assert queue.abort("chapter", "x") and not queue.abort("chapter", "x")
    assert statuses(queue) == ["aborted", "blocked", "queued"]
    claim = queue.claim()
    assert claim.spec.task_id == "z"
    queue.finish(claim, TaskResult())
    assert queue.claim() is None


def test_persisted_delay_and_attempt_budget_do_not_reset(tmp_path):
    path = tmp_path / "jobs.db"
    now = datetime(2026, 1, 1, tzinfo=UTC)

    def clock():
        return now

    queue = SqliteJobQueue(path, clock=clock)
    submit(queue, task("extract", max_attempts=3, retry_delay_seconds=10))
    first = queue.claim()
    queue.finish(first, TaskResult(error_code="temporary", retryable=True))
    queue = SqliteJobQueue(path, clock=clock)
    assert statuses(queue) == ["retry-wait"] and queue.claim() is None
    assert queue.snapshot("chapter").tasks[0].retry_at == now + timedelta(seconds=10)
    now += timedelta(seconds=10)
    second = queue.claim()
    assert second.attempt == 2
    with pytest.raises(JobQueueError, match="current running"):
        queue.report(first, TaskProgress(stage="stale"))
    queue.finish(second, TaskResult(error_code="invalid"))
    assert statuses(queue) == ["failed"] and queue.claim() is None
    queue.retry("chapter", "extract")
    third = queue.claim()
    assert third.attempt == 3
    queue.finish(third, TaskResult(error_code="temporary", retryable=True))
    assert statuses(queue) == ["failed"] and queue.claim() is None
    with pytest.raises(JobQueueError, match="attempt budget exhausted"):
        queue.retry("chapter", "extract")
    assert [e.error_code for e in queue.events() if e.error_code] == [
        "temporary",
        "invalid",
        "temporary",
    ]


def _crash_with_receipt(path):
    queue = SqliteJobQueue(path)

    def stage(ctx):
        if not ctx.report(TaskProgress(stage="staging")) or not ctx.authorize_commit():
            os._exit(2)
        path.with_suffix(".receipt").write_text("staged:1", encoding="utf-8")
        os._exit(37)

    dispatcher = JobDispatcher(queue, {"stage": stage}, poll_interval=0.01)
    dispatcher.start()
    Event().wait(10)  # Keep the process main thread alive until the simulated crash.


def test_process_death_reconciles_receipt_without_reexecution(tmp_path):
    path = tmp_path / "jobs.db"
    queue = SqliteJobQueue(path)
    submit(
        queue,
        task("stage", max_attempts=2),
        task("link", depends_on=(Dependency(task_id="stage", requires_output=True),)),
    )
    process = get_context("spawn").Process(target=_crash_with_receipt, args=(path,))
    process.start()
    try:
        process.join(10)
        assert process.exitcode == 37
    finally:
        if process.is_alive():
            process.kill()
            process.join(5)
        process.close()
    queue = SqliteJobQueue(path)
    assert statuses(queue) == ["running", "blocked"]  # Open alone does not infer death.
    worker = JobDispatcher(queue, {}, poll_interval=0.01)
    worker.start()
    try:
        assert statuses(queue) == ["interrupted", "blocked"]
        with pytest.raises(JobQueueError, match="not eligible"):
            queue.retry("chapter", "stage")
    finally:
        assert worker.stop(timeout=5)

    calls, upstream = [], []

    def recover(task):
        calls.append(task)
        return RecoveryDecision(
            outcome="committed", output_ref=path.with_suffix(".receipt").read_text()
        )

    def link(ctx):
        upstream.append(ctx.claim.dependencies[0].output_ref)
        return TaskResult()

    worker = JobDispatcher(queue, {"link": link}, recovery={"stage": recover}, poll_interval=0.01)
    worker.start()
    try:
        wait_status(queue, ["succeeded", "succeeded"])
    finally:
        assert worker.stop(timeout=5)
    assert len(calls) == 1 and calls[0].commit_authorized
    assert upstream == ["staged:1"]
    assert queue.snapshot("chapter").tasks[0].attempt == 1
    assert not queue.resolve_interrupted(calls[0], RecoveryDecision(outcome="retry-safe"))


@pytest.mark.parametrize(
    ("mode", "budget", "expected"),
    [
        ("unknown", 2, "interrupted"),
        ("error", 2, "interrupted"),
        ("safe", 1, "failed"),
        ("safe", 2, "succeeded"),
        ("aborted", 2, "aborted"),
    ],
)
def test_recovery_decisions(tmp_path, mode, budget, expected):
    queue = SqliteJobQueue(tmp_path / "jobs.db")
    submit(queue, task("stage", max_attempts=budget), task("unrelated"))
    claim = queue.claim()
    assert queue.authorize_commit(claim)
    queue.finish(claim, TaskResult(error_code="uncertain-write", retryable=True))
    if mode == "aborted":
        assert queue.abort("chapter", "stage")
        assert queue.snapshot("chapter").tasks[0].abort_requested

    def recover(task):
        assert task.attempt == 1
        if mode == "unknown":
            return None
        if mode == "error":
            raise RuntimeError("private provider input")
        return RecoveryDecision(outcome="retry-safe")

    handlers = {key: lambda _: TaskResult() for key in ("stage", "unrelated")}
    worker = JobDispatcher(queue, handlers, recovery={"stage": recover}, poll_interval=0.01)
    worker.start()
    try:
        wait_status(queue, [expected, "succeeded"])
    finally:
        assert worker.stop(timeout=5)
    if mode == "error":
        failure = next(e for e in queue.events() if e.kind == "recovery-failed")
        assert failure.error_code == "recovery-handler-error"
    assert queue.snapshot("chapter").tasks[0].attempt == (2 if expected == "succeeded" else 1)


def test_migration_and_running_manual_claim_is_not_stolen(tmp_path):
    path = tmp_path / "jobs.db"
    with closing(connect(path)) as db, db:
        for statement in _SCHEMA:
            db.execute(statement)
        db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
        db.execute("PRAGMA user_version = 1")
        # The original envelope did not have retry settings.
        db.execute(
            "INSERT INTO jobs(job_id, spec) VALUES ('chapter', ?)",
            ('{"version":1,"job_id":"chapter","tasks":[{"task_id":"x","kind":"x"}]}',),
        )
        db.execute("INSERT INTO tasks(job_id, task_id, position) VALUES ('chapter','x',0)")
    queue = SqliteJobQueue(path)
    claim = queue.claim()
    assert claim.spec.max_attempts == 1
    dispatcher = JobDispatcher(queue, {})
    with pytest.raises(JobQueueError, match="unmanaged running claim"):
        dispatcher.start()
    queue.finish(claim, TaskResult())
    assert statuses(queue) == ["succeeded"]


@pytest.mark.parametrize("abort_first", [False, True])
def test_orphan_without_commit_permit_is_never_automatically_retried(tmp_path, abort_first):
    queue = SqliteJobQueue(tmp_path / "jobs.db")
    submit(queue, task("extract", max_attempts=2))
    with queue._worker_lock():
        original = queue._claim(managed=True)
        if abort_first:
            assert queue.abort("chapter", "extract")
    calls = []

    def extract(ctx):
        calls.append(ctx.claim.attempt)
        return TaskResult()

    worker = JobDispatcher(queue, {"extract": extract}, poll_interval=0.01)
    worker.start()
    try:
        assert statuses(queue) == ["aborted" if abort_first else "interrupted"]
        assert queue.snapshot("chapter").tasks[0].attempt == 1
        with pytest.raises(JobQueueError, match="current running"):
            queue.finish(original, TaskResult())
        if abort_first:
            with pytest.raises(JobQueueError, match="not eligible"):
                queue.retry("chapter", "extract")
        else:
            queue.retry("chapter", "extract")  # Explicit replay, within the existing budget.
            wait_status(queue, ["succeeded"])
    finally:
        assert worker.stop(timeout=5)
    assert calls == ([] if abort_first else [2])


def test_progress_cap_validation_and_safe_handler_failures(tmp_path):
    queue = SqliteJobQueue(tmp_path / "jobs.db")
    submit(queue, task("measure"), task("exception"), task("unknown"))
    with pytest.raises(ValidationError, match="completed units"):
        TaskProgress(stage="validate", completed=3, total=2)
    with pytest.raises(ValidationError, match="retried"):
        TaskResult(retryable=True)
    with pytest.raises(ValidationError, match="cannot provide"):
        RecoveryDecision(outcome="retry-safe", output_ref="artifact:1")
    with pytest.raises(ValueError, match="poll interval"):
        JobDispatcher(queue, {}, poll_interval=0)

    def measure(ctx):
        for count in range(256):
            assert ctx.report(TaskProgress(stage="units", completed=count))
        assert not ctx.report(TaskProgress(stage="overflow"))
        return TaskResult()

    def fail(_):
        raise RuntimeError("private details")

    worker = JobDispatcher(queue, {"measure": measure, "exception": fail}, poll_interval=0.01)
    worker.start()
    try:
        wait_status(queue, ["succeeded", "failed", "failed"])
    finally:
        assert worker.stop(timeout=5)
    events = queue.events(limit=300)
    assert sum(e.kind == "progress" for e in events) == 256
    assert [e.error_code for e in events if e.kind == "failed"] == [
        "handler-error",
        "unknown-handler",
    ]


def test_parallel_claims_and_orphan_recovery_preserve_dependencies(tmp_path):
    queue = SqliteJobQueue(tmp_path / "jobs.db")
    queue.submit(JobSpec(job_id="first", tasks=(task("a1"), task("a2")), claim_budget=1))
    queue.submit(JobSpec(job_id="second", tasks=(task("b1"),)))
    queue.submit(
        JobSpec(
            job_id="dependent",
            tasks=(
                task(
                    "c1",
                    depends_on=(Dependency(job_id="first", task_id="a1", requires_output=True),),
                ),
            ),
        )
    )
    with queue._worker_lock():
        first = queue._claim(managed=True, capacity=2)
        second = queue._claim(managed=True, capacity=2)
        assert (first.job_id, second.job_id) == ("first", "second")
        assert queue._claim(managed=True, capacity=2) is None
    dispatcher = JobDispatcher(queue, {}, workers=2)
    dispatcher.start()
    try:
        assert queue.snapshot("first").tasks[0].status == "interrupted"
        assert queue.snapshot("first").tasks[1].status == "budget-wait"
        assert queue.snapshot("second").tasks[0].status == "interrupted"
        assert queue.snapshot("dependent").tasks[0].status == "blocked"
        with pytest.raises(JobQueueError, match="current running"):
            queue.finish(first, TaskResult(output_ref="stale"))
    finally:
        assert dispatcher.stop(timeout=5)
    interrupted = queue.interrupted_task("first", "a1")
    assert interrupted is not None
    assert queue.resolve_interrupted(
        interrupted, RecoveryDecision(outcome="committed", output_ref="artifact:1")
    )
    assert queue.claim().job_id == "dependent"
    assert [e.kind for e in queue.events(job_id="first")] == [
        "submitted",
        "started",
        "interrupted",
        "reconciled",
    ]
