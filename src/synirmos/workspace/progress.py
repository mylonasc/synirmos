"""Structured, JSON-serializable progress updates for synchronous KnowledgeBase runs.

``ProgressUpdate`` complements :class:`synirmos.resumable.IngestProgress`, which
tracks durable, checkpointed background jobs managed by
:class:`synirmos.resumable.IngestHandle`. Synchronous calls on
:class:`synirmos.KnowledgeBase` (``ingest_many``, ``ingest``, ``ingest_text``,
``replace_text``, ``sync_index``, ``sync_ontology_index``) emit ``ProgressUpdate``
snapshots via an optional ``on_progress`` callback without creating checkpoints,
background threads, or requiring UI dependencies.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from ..core.logging import get_logger
from ..storage.local_supports import SupportStats

ProgressOperation = Literal[
    "ingest",
    "ingest_many",
    "ingest_text",
    "replace_text",
    "sync_index",
    "sync_ontology_index",
    "link_corpus",
]

ProgressPhase = Literal[
    "started",
    "parsing",
    "skipped",
    "extracting",
    "committing",
    "item_completed",
    "preparing",
    "embedding",
    "indexing",
    "linking",
    "completed",
    "cancelled",
    "failed",
]

_LOGGER = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ProgressUpdate:
    """Immutable, JSON-serializable progress snapshot for synchronous ingestion and sync.

    ``item_index`` identifies the 0-based input position of a document in a stream so
    event ordering remains coherent both for sequential runs and for bounded parallel
    preparation feeding an ordered writer (#270).
    """

    operation: ProgressOperation
    phase: ProgressPhase
    item_index: int | None = None
    source_key: str | None = None
    revision_id: str | None = None
    media_type: str | None = None
    parser_name: str | None = None
    language: str | None = None
    completed_items: int = 0
    skipped_items: int = 0
    processed_items: int = 0
    total_items: int | None = None
    completed_passages: int | None = None
    total_passages: int | None = None
    entities: int = 0
    relationships: int = 0
    passages: int = 0
    supports: SupportStats = field(default_factory=SupportStats)
    diagnostics_count: int = 0
    rejected_count: int = 0
    elapsed_ms: float = 0.0
    item_elapsed_ms: float | None = None
    message: str = ""
    error: str | None = None

    @property
    def fraction(self) -> float | None:
        """Completion ratio in ``[0.0, 1.0]`` when ``total_items`` is positive, else ``None``."""
        if self.total_items is None or self.total_items <= 0:
            return None
        return min(1.0, self.processed_items / self.total_items)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation of this snapshot."""
        return {
            "operation": self.operation,
            "phase": self.phase,
            "item_index": self.item_index,
            "source_key": self.source_key,
            "revision_id": self.revision_id,
            "media_type": self.media_type,
            "parser_name": self.parser_name,
            "language": self.language,
            "completed_items": self.completed_items,
            "skipped_items": self.skipped_items,
            "processed_items": self.processed_items,
            "total_items": self.total_items,
            "completed_passages": self.completed_passages,
            "total_passages": self.total_passages,
            "entities": self.entities,
            "relationships": self.relationships,
            "passages": self.passages,
            "supports": {
                "new": self.supports.new,
                "supported": self.supports.supported,
                "recorded": self.supports.recorded,
            },
            "diagnostics_count": self.diagnostics_count,
            "rejected_count": self.rejected_count,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "item_elapsed_ms": (
                None if self.item_elapsed_ms is None else round(self.item_elapsed_ms, 2)
            ),
            "message": self.message,
            "error": self.error,
        }


ProgressCallback = Callable[[ProgressUpdate], None]


def validate_progress_callback(on_progress: ProgressCallback | None) -> None:
    """Validate that an optional progress callback is callable."""
    if on_progress is not None and not callable(on_progress):
        raise TypeError("on_progress must be callable")


def validate_cancel_event(cancel_event: Any) -> None:
    """Validate that an optional cooperative cancellation token exposes ``is_set()``."""
    if cancel_event is not None and not callable(getattr(cancel_event, "is_set", None)):
        raise TypeError("cancel_event must provide an is_set() method")


def emit_progress(on_progress: ProgressCallback | None, update: ProgressUpdate) -> None:
    """Deliver a progress update without allowing observer errors to abort ingestion.

    Matches :meth:`synirmos.resumable.IngestHandle._emit`: ordinary ``Exception``
    subclasses raised by user callbacks are logged at debug level and suppressed so
    broken UI pipes or logging sinks cannot corrupt an in-flight commit.
    ``BaseException`` (such as ``KeyboardInterrupt``) still propagates.
    """
    if on_progress is None:
        return
    try:
        on_progress(update)
    except Exception:
        _LOGGER.debug("Progress callback raised an exception", exc_info=True)


__all__ = [
    "ProgressCallback",
    "ProgressOperation",
    "ProgressPhase",
    "ProgressUpdate",
    "emit_progress",
    "validate_cancel_event",
    "validate_progress_callback",
]
