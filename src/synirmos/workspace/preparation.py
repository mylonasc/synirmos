"""Bounded ordered preparation. Only the consumer owns the graph and commits."""

from collections import deque
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from threading import Event

from pydantic import TypeAdapter

from ..parsing.enrichment import Enrichment
from ..pipeline import IngestCancelledError, PipelineRun
from ..sources.text_document import CapturedDocument

Prepared = Enrichment | PipelineRun | None
_WIRE = TypeAdapter(Prepared)


def ordered_preparation(
    sources: Iterable[CapturedDocument],
    prepare: Callable[[int, CapturedDocument, Event], Prepared],
    *,
    workers: int,
    max_in_flight: int | None,
    max_in_flight_bytes: int,
    cancel_event: Event | None,
) -> Iterator[tuple[int, CapturedDocument, Prepared]]:
    """Reserve one equal slot before each pull, including blocked completions."""
    window = workers if max_in_flight is None else max_in_flight
    for name, value in (
        ("workers", workers),
        ("max_in_flight", window),
        ("max_in_flight_bytes", max_in_flight_bytes),
    ):
        if type(value) is not int or value < 1:
            raise ValueError(f"{name} must be a positive integer")
    stop = Event()

    def check_cancelled():
        if cancel_event is not None and cancel_event.is_set():
            raise IngestCancelledError("Document ingestion cancelled")

    check_cancelled()
    iterator = iter(sources)
    if workers == 1:
        idx = 0
        while True:
            check_cancelled()
            try:
                source = next(iterator)
            except StopIteration:
                return
            yield idx, source, prepare(idx, source, stop)
            idx += 1

    slot = max_in_flight_bytes // window

    def work(idx: int, source: CapturedDocument, size: int) -> Prepared:
        check_cancelled()
        result = prepare(idx, source, stop)
        if size + len(_WIRE.dump_json(result)) > slot:
            raise ValueError("Prepared document exceeds max_in_flight_bytes per slot")
        return result

    pending: deque[tuple[int, CapturedDocument, Future[Prepared]]] = deque()
    error = None
    exhausted = False
    submitted = 0
    pool = ThreadPoolExecutor(
        max_workers=min(workers, window), thread_name_prefix="synirmos-prepare"
    )
    try:
        while True:
            check_cancelled()
            while not exhausted and len(pending) < window:
                check_cancelled()
                try:
                    source = next(iterator)
                    size = len(source.data) + len(source.revision.model_dump_json().encode())
                    if size > slot:
                        raise ValueError("Capture exceeds max_in_flight_bytes per slot")
                except StopIteration:
                    exhausted = True
                except Exception as exc:
                    # An input failure follows every previously submitted item.
                    error = exc
                    exhausted = True
                else:
                    idx = submitted
                    submitted += 1
                    pending.append((idx, source, pool.submit(work, idx, source, size)))
            if not pending:
                if error is not None:
                    raise error
                return
            idx, source, future = pending.popleft()
            if cancel_event is not None:
                while not future.done():
                    check_cancelled()
                    wait((future,), timeout=0.05)
            result = future.result()
            check_cancelled()
            yield idx, source, result
            del idx, source, future, result
    finally:
        stop.set()
        pool.shutdown(wait=True, cancel_futures=True)
