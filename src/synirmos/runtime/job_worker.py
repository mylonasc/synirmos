"""A managed local worker for the SQLite job queue. No graph or model imports."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from threading import Event, Lock, Thread, current_thread, local

from .jobs import (
    InterruptedTask,
    JobQueueError,
    RecoveryDecision,
    SqliteJobQueue,
    TaskClaim,
    TaskProgress,
    TaskResult,
)


@dataclass(frozen=True)
class TaskContext:
    """Attempt-scoped progress, cancellation and side-effect authorization."""

    claim: TaskClaim
    _queue: SqliteJobQueue

    def report(self, progress: TaskProgress) -> bool:
        return self._queue.report(self.claim, progress)

    def should_abort(self) -> bool:
        return self._queue.should_abort(self.claim)

    def authorize_commit(self) -> bool:
        return self._queue.authorize_commit(self.claim)


TaskHandler = Callable[[TaskContext], TaskResult]
RecoveryHandler = Callable[[InterruptedTask], RecoveryDecision | None]


class JobDispatcher:
    """Run independent jobs in a bounded, application-managed worker pool.

    Callers must stop the dispatcher before closing handler resources. A stop
    timeout does not release ownership or imply that a handler/provider stopped.
    Recovery handlers inspect durable evidence only; None leaves the original
    attempt interrupted. No provider call is retried merely because of restart.
    """

    def __init__(
        self,
        queue: SqliteJobQueue,
        handlers: Mapping[str, TaskHandler],
        *,
        recovery: Mapping[str, RecoveryHandler] | None = None,
        poll_interval: float = 0.25,
        workers: int = 1,
    ) -> None:
        if not 0 < poll_interval <= 60:
            raise ValueError("poll interval must be positive and at most 60 seconds")
        if type(workers) is not int or not 1 <= workers <= 16:
            raise ValueError("workers must be between 1 and 16")
        self._queue = queue
        self._handlers = dict(handlers)
        self._recovery = dict(recovery or {})
        self._poll_interval = poll_interval
        self._workers = workers
        self._worker_context = local()
        self._guard = Lock()
        self._stop = Event()
        self._thread: Thread | None = None
        self._error: str | None = None

    @property
    def error(self) -> str | None:
        """A safe diagnostic if the worker loop exited unexpectedly."""
        return self._error

    def start(self) -> None:
        """Acquire ownership and launch the worker; report startup errors to the caller."""
        ready = Event()
        startup_errors: list[Exception] = []
        with self._guard:
            if self._thread is not None and self._thread.is_alive():
                raise JobQueueError("dispatcher is already running")
            self._stop.clear()
            self._error = None
            thread = Thread(target=self._run, args=(ready, startup_errors), name="synirmos-jobs")
            self._thread = thread
            thread.start()
        ready.wait()
        if startup_errors:
            thread.join()
            raise startup_errors[0]

    def stop(self, timeout: float | None = None) -> bool:
        """Stop dispatch and wait for in-flight work. False means it still owns the queue."""
        with self._guard:
            self._stop.set()
            thread = self._thread
        if thread is None:
            return True
        if thread is current_thread() or getattr(self._worker_context, "running", False):
            return False
        thread.join(timeout)
        return not thread.is_alive()

    def _run(self, ready: Event, startup_errors: list[Exception]) -> None:
        try:
            with self._queue._worker_lock():
                self._queue._interrupt_orphan()
                ready.set()
                self._recover()
                self._dispatch()
        except Exception as exc:
            if not ready.is_set():
                startup_errors.append(exc)
            else:
                self._error = "worker-error"
        finally:
            ready.set()

    def _dispatch(self) -> None:
        with ThreadPoolExecutor(
            max_workers=self._workers, thread_name_prefix="synirmos-task"
        ) as pool:
            active = set()
            while not self._stop.is_set():
                while len(active) < self._workers:
                    with self._guard:
                        if self._stop.is_set():
                            return
                        claim = self._queue._claim(managed=True, capacity=self._workers)
                        if claim is None:
                            break
                        active.add(pool.submit(self._execute_owned, claim))
                if not active:
                    self._stop.wait(self._poll_interval)
                    continue
                finished, active = wait(
                    active, timeout=self._poll_interval, return_when=FIRST_COMPLETED
                )
                for future in finished:
                    future.result()

    def _execute_owned(self, claim: TaskClaim) -> None:
        self._worker_context.running = True
        try:
            self._execute(claim)
        finally:
            self._worker_context.running = False

    def _recover(self) -> None:
        if not self._recovery:
            return
        for task in self._queue._interrupted():
            if self._stop.is_set():
                return
            recover = self._recovery.get(task.spec.kind)
            if recover is not None:
                try:
                    decision = recover(task)
                    if decision is not None and not isinstance(decision, RecoveryDecision):
                        raise TypeError("recovery handler must return RecoveryDecision or None")
                except Exception:
                    self._queue._recovery_failed(task)
                    continue
                if decision is not None:
                    self._queue.resolve_interrupted(task, decision)

    def _execute(self, claim: TaskClaim) -> None:
        handler = self._handlers.get(claim.spec.kind)
        if self._queue.should_abort(claim):
            result = TaskResult()
        elif handler is None:
            result = TaskResult(error_code="unknown-handler")
        else:
            try:
                result = handler(TaskContext(claim, self._queue))
                if not isinstance(result, TaskResult):
                    raise TypeError("handler must return TaskResult")
            except Exception:
                # No exception text in events; it may contain source or provider details.
                result = TaskResult(error_code="handler-error")
        self._queue.finish(claim, result)
