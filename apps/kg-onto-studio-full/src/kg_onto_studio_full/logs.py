"""In-memory backend log buffer and top-level log-level control for KG Onto Studio.

Captures contextualized log records from both ``synirmos`` and
``kg_onto_studio_full`` loggers into a bounded, thread-safe ring buffer so the
UI can inspect stage-by-stage backend execution without leaving the app.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from collections import deque
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from synirmos.core.logging import (
    DEFAULT_LOG_LEVEL,
    LOG_LEVEL_ENV,
    StageContextFilter,
    StageFormatter,
    configure_logging,
    get_log_level,
    parse_log_level,
    redact_context,
    set_log_level,
)

APP_LOGGER_NAME = "kg_onto_studio_full"
SUPPORTED_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
_BUFFER_MARKER = "_synirmos_studio_buffer"
_STREAM_MARKER = "_synirmos_studio_stream"


class LogBufferHandler(logging.Handler):
    """Thread-safe ring-buffer logging handler for UI inspection."""

    def __init__(self, *, max_entries: int = 500) -> None:
        super().__init__(level=logging.NOTSET)
        self._lock = threading.Lock()
        self._entries: deque[dict[str, Any]] = deque(maxlen=max_entries)
        self._seq = 0
        self.addFilter(StageContextFilter())
        setattr(self, _BUFFER_MARKER, True)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            stage = getattr(record, "stage", None) or "general"
            raw_ctx = getattr(record, "stage_context", None)
            context = redact_context(raw_ctx) if isinstance(raw_ctx, Mapping) else {}
            message = record.getMessage()
            if record.exc_info and record.exc_info[1] is not None:
                exc = record.exc_info[1]
                message = f"{message} ({type(exc).__name__}: {exc})"
            timestamp = datetime.fromtimestamp(record.created, tz=UTC).isoformat(
                timespec="milliseconds"
            )
            with self._lock:
                self._seq += 1
                self._entries.append(
                    {
                        "seq": self._seq,
                        "timestamp": timestamp,
                        "level": record.levelname,
                        "level_no": record.levelno,
                        "logger": record.name,
                        "stage": stage,
                        "context": context,
                        "message": message,
                    }
                )
        except Exception:
            self.handleError(record)

    def clear(self) -> int:
        """Clear all buffered entries and return how many were removed."""
        with self._lock:
            removed = len(self._entries)
            self._entries.clear()
            return removed

    def query(
        self,
        *,
        limit: int = 200,
        level: str | None = None,
        stage: str | None = None,
        since: int | None = None,
    ) -> dict[str, Any]:
        """Return filtered log entries and metadata for the UI drawer."""
        min_level = parse_log_level(level) if level else logging.NOTSET
        stage_prefix = stage.strip() if isinstance(stage, str) and stage.strip() else None
        clamped_limit = max(1, min(int(limit), 500))
        with self._lock:
            snapshot = list(self._entries)
            total = len(snapshot)
            latest_seq = self._seq
        stages = sorted({entry["stage"] for entry in snapshot})
        filtered = [
            entry
            for entry in snapshot
            if entry["level_no"] >= min_level
            and (since is None or entry["seq"] > since)
            and (
                stage_prefix is None
                or entry["stage"] == stage_prefix
                or entry["stage"].startswith(f"{stage_prefix}.")
            )
        ]
        return {
            "level": get_log_level(),
            "levels": list(SUPPORTED_LOG_LEVELS),
            "env_var": LOG_LEVEL_ENV,
            "total": total,
            "latest_seq": latest_seq,
            "stages": stages,
            "entries": filtered[-clamped_limit:],
        }


def _strip_existing_buffers(logger: logging.Logger) -> None:
    for handler in list(logger.handlers):
        if getattr(handler, _BUFFER_MARKER, False):
            logger.removeHandler(handler)


def _ensure_app_stream_handler(logger: logging.Logger) -> None:
    if any(getattr(handler, _STREAM_MARKER, False) for handler in logger.handlers):
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(StageFormatter())
    handler.addFilter(StageContextFilter())
    setattr(handler, _STREAM_MARKER, True)
    logger.addHandler(handler)


def install_app_logging(
    env: Mapping[str, str] | None = None,
    *,
    max_entries: int = 500,
) -> LogBufferHandler:
    """Configure Synirmos + Studio logging and attach a fresh ring buffer.

    Reads :data:`~synirmos.core.logging.LOG_LEVEL_ENV` (``SYNIRMOS_LOG_LEVEL``)
    from ``env`` (falling back to ``os.environ``, then ``INFO``).
    """
    source_env = env if env is not None else os.environ
    raw_level = (source_env.get(LOG_LEVEL_ENV) or "").strip() or DEFAULT_LOG_LEVEL
    try:
        resolved_level = parse_log_level(raw_level)
    except ValueError:
        resolved_level = parse_log_level(DEFAULT_LOG_LEVEL)

    synirmos_logger = configure_logging(level=resolved_level, force=True)
    app_logger = logging.getLogger(APP_LOGGER_NAME)
    app_logger.setLevel(resolved_level)
    app_logger.propagate = False
    _ensure_app_stream_handler(app_logger)

    buffer = LogBufferHandler(max_entries=max_entries)
    for target in (synirmos_logger, app_logger):
        _strip_existing_buffers(target)
        target.addHandler(buffer)
    return buffer


def set_app_log_level(level: str) -> str:
    """Update the active logging threshold for both Synirmos and Studio."""
    resolved = set_log_level(level)
    logging.getLogger(APP_LOGGER_NAME).setLevel(resolved)
    return get_log_level()
