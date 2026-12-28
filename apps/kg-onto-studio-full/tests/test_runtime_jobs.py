from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from sqlite3 import connect
from threading import Barrier

import pytest
from kg_onto_studio_full.job_runtime.jobs import (
    Dependency,
    JobQueueError,
    JobSpec,
    SqliteJobQueue,
    TaskResult,
    TaskSpec,
)
from pydantic import ValidationError

START = datetime(2026, 1, 1, tzinfo=UTC)


def task(name, *dependencies):
    return TaskSpec(task_id=name, kind=name, depends_on=dependencies)


def spec(name, *tasks, not_before=None):
    return JobSpec(job_id=name, tasks=tasks, not_before=not_before)


def test_resume_observation_and_linking_after_reopen(tmp_path):
    path = tmp_path / "jobs.sqlite3"
    queue = SqliteJobQueue(path)
    extraction = spec(
        "chapter",
        task("link", Dependency(task_id="extract", requires_output=True)),
        task("extract"),
    )
    assert queue.submit(extraction) == queue.submit(extraction) == "chapter"
    initial = queue.snapshot("chapter")
    assert [t.status for t in initial.tasks] == ["blocked", "queued"]
    claim = queue.claim()
    assert claim.spec.task_id == "extract"
    assert claim.attempt == 1

    observer = SqliteJobQueue(path)
    assert observer.snapshot("chapter").tasks[1].status == "running"
    assert observer.claim() is None
    observer.finish(claim, TaskResult(output_ref="candidate-artifact:1"))
    with pytest.raises(JobQueueError, match="current running"):
        queue.finish(claim, TaskResult(output_ref="stale-output"))

    queue = SqliteJobQueue(path)
    link = queue.claim()
    assert link.spec.task_id == "link"
    assert link.dependencies[0].output_ref == "candidate-artifact:1"
    queue.finish(link, TaskResult())
    assert queue.claim() is None
    assert [t.status for t in queue.snapshot("chapter").tasks] == ["succeeded", "succeeded"]
    first, second = queue.events(after=initial.event_cursor, limit=2)
    assert [(e.kind, e.task_id, e.attempt) for e in (first, second)] == [
        ("started", "extract", 1),
        ("succeeded", "extract", 1),
    ]
    assert [e.kind for e in queue.events(after=second.cursor)] == ["started", "succeeded"]


def test_cross_job_dependencies_distinguish_failure_from_no_output(tmp_path):
    queue = SqliteJobQueue(tmp_path / "jobs.sqlite3")
    queue.submit(spec("source", task("empty"), task("failed")))
    queue.submit(
        spec(
            "links",
            task(
                "needs_output", Dependency(job_id="source", task_id="empty", requires_output=True)
            ),
            task("needs_success", Dependency(job_id="source", task_id="empty")),
            task("needs_failed", Dependency(job_id="source", task_id="failed")),
        )
    )
    assert all(t.status == "blocked" for t in queue.snapshot("links").tasks)
    cursor = queue.snapshot("links").event_cursor
    queue.finish(queue.claim(), TaskResult())
    assert [e.job_id for e in queue.events(after=cursor)] == ["source", "source"]
    queue.finish(queue.claim(), TaskResult(error_code="invalid-candidates"))
    claim = queue.claim()
    assert (claim.job_id, claim.spec.task_id) == ("links", "needs_success")
    queue.finish(claim, TaskResult())
    assert queue.claim() is None
    needs_output, _, needs_failed = queue.snapshot("links").tasks
    assert needs_output.status == needs_failed.status == "blocked"
    assert needs_output.dependencies[0].state == "succeeded"
    assert needs_failed.dependencies[0].state == "failed"
    assert queue.snapshot("source").tasks[1].error_code == "invalid-candidates"


def test_deterministic_claiming_skips_future_jobs(tmp_path):
    time = START

    def clock():
        return time

    due = (START + timedelta(microseconds=1)).astimezone(timezone(timedelta(hours=3)))
    queue = SqliteJobQueue(tmp_path / "jobs.sqlite3", clock=clock)
    queue.submit(spec("scheduled", task("extract"), not_before=due))
    queue.submit(spec("second", task("one"), task("two")))
    queue.submit(spec("third", task("one")))
    assert queue.snapshot("scheduled").tasks[0].status == "scheduled"
    claim = queue.claim()
    assert (claim.job_id, claim.spec.task_id) == ("second", "one")
    queue.finish(claim, TaskResult())
    time += timedelta(microseconds=1)
    assert queue.snapshot("scheduled").tasks[0].status == "queued"
    for job_id, task_id in [("scheduled", "extract"), ("second", "two"), ("third", "one")]:
        claim = queue.claim()
        assert (claim.job_id, claim.spec.task_id) == (job_id, task_id)
        queue.finish(claim, TaskResult())


@pytest.mark.parametrize(
    ("tasks", "error"),
    [
        ((task("a"), task("a")), "duplicate task"),
        ((task("a", Dependency(task_id="a")),), "cyclic"),
        ((task("a", Dependency(task_id="b")), task("b", Dependency(task_id="a"))), "cyclic"),
        ((task("a", Dependency(task_id="missing")),), "unknown prerequisite"),
        ((task("a", Dependency(job_id="missing", task_id="a")),), "unknown prerequisite"),
        (
            (task("a"), task("b", Dependency(task_id="a"), Dependency(job_id="x", task_id="a"))),
            "duplicate dependency",
        ),
    ],
)
def test_rejects_invalid_graph_without_partial_submission(tmp_path, tasks, error):
    queue = SqliteJobQueue(tmp_path / "jobs.sqlite3")
    with pytest.raises(JobQueueError, match=error):
        queue.submit(spec("x", *tasks))
    assert queue.events() == ()
    with pytest.raises(JobQueueError, match="unknown job"):
        queue.snapshot("x")
    queue.submit(spec("x", task("a")))
    with pytest.raises(JobQueueError, match="different plan"):
        queue.submit(spec("x", task("b")))
    assert len(queue.events()) == 1


def test_only_one_connection_can_claim_running_slot(tmp_path):
    path = tmp_path / "jobs.sqlite3"
    queue = SqliteJobQueue(path)
    queue.submit(spec("a", task("extract")))
    queue.submit(spec("b", task("extract")))
    workers = 6
    barrier = Barrier(workers, timeout=5)

    def race(_):
        other = SqliteJobQueue(path)
        barrier.wait()
        return other.claim()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        claims = [result for result in pool.map(race, range(workers)) if result is not None]
    assert len(claims) == 1
    assert claims[0].job_id == "a"
    queue.finish(claims[0], TaskResult())
    assert queue.claim().job_id == "b"


def test_contract_and_storage_boundaries(tmp_path):
    path = tmp_path / "jobs.sqlite3"
    queue = SqliteJobQueue(path)
    with pytest.raises(ValidationError):
        spec("empty")
    with pytest.raises(ValidationError):
        spec("naive", task("extract"), not_before=START.replace(tzinfo=None))
    with pytest.raises(ValidationError):
        TaskResult(error_code="free text is not a code")
    with pytest.raises(JobQueueError, match="page size"):
        queue.events(limit=1001)
    queue.submit(spec("a", task("extract")))
    claim = queue.claim()
    with pytest.raises(JobQueueError, match="current running"):
        queue.finish(claim.model_copy(update={"attempt": 2}), TaskResult())
    with pytest.raises(JobQueueError, match="current running"):
        queue.finish(claim.model_copy(update={"claim_id": "other-claim"}), TaskResult())
    with pytest.raises(ValidationError, match="cannot provide"):
        queue.finish(claim, TaskResult(output_ref="artifact:1", error_code="failed"))
    assert queue.snapshot("a").tasks[0].status == "running"

    naive = SqliteJobQueue(tmp_path / "naive.sqlite3", clock=lambda: START.replace(tzinfo=None))
    with pytest.raises(JobQueueError, match="timezone-aware"):
        naive.submit(spec("a", task("extract")))
    assert naive.events() == ()

    other = tmp_path / "catalog.sqlite3"
    db = connect(other)
    try:
        db.execute("CREATE TABLE catalog (data TEXT)")
    finally:
        db.close()
    with pytest.raises(JobQueueError, match="not a supported"):
        SqliteJobQueue(other)
