"""Offline worker demo: `uv run python examples/onto_kg/job_worker_lifecycle.py`."""

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep

from synirmos.runtime.job_worker import JobDispatcher, TaskContext
from synirmos.runtime.jobs import (
    Dependency,
    JobSpec,
    SqliteJobQueue,
    TaskProgress,
    TaskResult,
    TaskSpec,
)


def main() -> None:
    with TemporaryDirectory() as directory:
        path = Path(directory) / "jobs.sqlite3"
        queue = SqliteJobQueue(path)
        queue.submit(
            JobSpec(
                job_id="chapter",
                tasks=(
                    TaskSpec(task_id="p1", kind="extract"),
                    TaskSpec(
                        task_id="link-p1",
                        kind="link",
                        depends_on=(Dependency(task_id="p1", requires_output=True),),
                    ),
                ),
            )
        )
        waiting, release = Event(), Event()

        def extract(ctx: TaskContext) -> TaskResult:
            ctx.report(TaskProgress(stage="provider-wait"))
            waiting.set()
            assert release.wait(5)
            if not ctx.authorize_commit():
                return TaskResult()
            (path.parent / "candidates.txt").write_text("example candidate", encoding="utf-8")
            return TaskResult(output_ref="candidates.txt")

        def link(ctx: TaskContext) -> TaskResult:
            assert ctx.claim.dependencies[0].output_ref == "candidates.txt"
            ctx.report(TaskProgress(stage="linking", completed=1, total=1))
            return TaskResult()

        worker = JobDispatcher(queue, {"extract": extract, "link": link})
        worker.start()
        try:
            assert waiting.wait(5)
            view = queue.snapshot("chapter")
            assert view.tasks[0].progress is not None
            print(f"Extraction: {view.tasks[0].progress.stage}; linking: {view.tasks[1].status}")
            queue.pause("chapter")
            release.set()
            _wait_for(queue, ["succeeded", "paused"])
            print("Extraction checkpoint saved; linking paused.")
            queue.resume("chapter")
            _wait_for(queue, ["succeeded", "succeeded"])
            for event in queue.events(after=view.event_cursor):
                print(event.cursor, event.task_id or "chapter", event.kind)
        finally:
            release.set()
            assert worker.stop(timeout=5)


def _wait_for(queue: SqliteJobQueue, expected: list[str]) -> None:
    end = monotonic() + 5
    while monotonic() < end:
        if [task.status for task in queue.snapshot("chapter").tasks] == expected:
            return
        sleep(0.01)
    raise RuntimeError(f"Job did not reach {expected!r}")


if __name__ == "__main__":
    main()
