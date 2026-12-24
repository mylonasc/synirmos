"""Run with `uv run python examples/onto_kg/local_job_queue.py` (no models or graph)."""

from pathlib import Path
from tempfile import TemporaryDirectory

from synirmos.runtime.jobs import Dependency, JobSpec, SqliteJobQueue, TaskResult, TaskSpec


def main() -> None:
    with TemporaryDirectory() as directory:
        path = Path(directory) / "jobs.sqlite3"
        queue = SqliteJobQueue(path)
        queue.submit(JobSpec(job_id="chapter", tasks=(TaskSpec(task_id="p1", kind="extract"),)))
        queue.submit(
            JobSpec(
                job_id="link-chapter",
                tasks=(
                    TaskSpec(
                        task_id="p1",
                        kind="link",
                        depends_on=(
                            Dependency(job_id="chapter", task_id="p1", requires_output=True),
                        ),
                    ),
                ),
            )
        )
        snapshot = queue.snapshot("link-chapter")
        print(f"link: {snapshot.tasks[0].status}")
        extraction = queue.claim()
        assert extraction is not None and extraction.spec.kind == "extract"
        # Persist a stand-in for the candidate artifact before advancing queue state.
        (path.parent / "candidates.txt").write_text("example entity candidate", encoding="utf-8")
        queue.finish(extraction, TaskResult(output_ref="candidates.txt"))

        queue = SqliteJobQueue(path)
        linking = queue.claim()
        assert linking is not None and linking.spec.kind == "link"
        assert linking.dependencies[0].output_ref == "candidates.txt"
        assert (path.parent / "candidates.txt").read_text(
            encoding="utf-8"
        ) == "example entity candidate"
        queue.finish(linking, TaskResult())
        for event in queue.events(after=snapshot.event_cursor):
            print(f"{event.cursor}: {event.job_id}/{event.task_id} {event.kind}")


if __name__ == "__main__":
    main()
