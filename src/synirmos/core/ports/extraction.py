"""Candidate-producing extraction capability, with no canonical graph writer."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from ..extraction import ExtractionCandidates, ExtractionOperation


@runtime_checkable
class Extractor(Protocol):
    """Host verifies source bytes/access/schema fingerprints before model dispatch.

    Runtime owns actual token/call budgets, consent, exposure receipts and retry
    cache. A successful retry reuses captured inputs/operation identity, retaining
    run lineage separately. Same operation/key with changed payload is a conflict
    to stage or reject, not permission to publish another canonical fact. Results
    are structurally grounded proposals; validation, resolution and approval are
    separate application policies. No direct graph write authority is supplied.
    """

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates: ...


@dataclass(frozen=True)
class ExtractionActivity:
    """Optional host observation: codes and attempt ordinals, never payloads."""

    report: Callable[[str, int, int], None]
    should_abort: Callable[[], bool]
    fail: Callable[[str], None]


_activity: ContextVar[ExtractionActivity | None] = ContextVar("extraction_activity", default=None)


@contextmanager
def observe_extraction(activity: ExtractionActivity) -> Iterator[None]:
    """Bind one invocation, including extraction adapters that decorate another extractor."""
    token = _activity.set(activity)
    try:
        yield
    finally:
        _activity.reset(token)


def current_extraction_activity() -> ExtractionActivity | None:
    return _activity.get()
