"""Stage-contextualized, environment-controlled logging for Synirmos.

Provides a lightweight, stdlib-only structured logging layer built on Python's
standard :mod:`logging` and :mod:`contextvars` modules:

- **Top-level level control:** Read from the ``SYNIRMOS_LOG_LEVEL`` environment
  variable (``DEBUG``, ``INFO``, ``WARNING``, ``ERROR``, ``CRITICAL``) or set
  programmatically via :func:`configure_logging` and :func:`set_log_level`.
- **Stage contextualization:** :func:`log_stage` binds a hierarchical processing
  stage name (for example, ``"extraction.jere"`` or ``"extraction.jere.tool"``)
  and optional non-secret key-value fields into context variables that are
  automatically attached to every log record emitted inside the block.
- **Secret redaction:** Keys resembling credentials (``api_key``, ``token``,
  ``secret``, ``password``, ``authorization``) are automatically redacted so
  sensitive values never leak into log streams or UI log viewers.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Final, TextIO

__all__ = [
    "DEFAULT_LOG_LEVEL",
    "LOGGER_NAME",
    "LOG_LEVEL_ENV",
    "StageContextFilter",
    "StageFormatter",
    "configure_logging",
    "current_log_context",
    "current_stage",
    "get_log_level",
    "get_logger",
    "log_stage",
    "parse_log_level",
    "redact_context",
    "set_log_level",
]

LOGGER_NAME: Final[str] = "synirmos"
LOG_LEVEL_ENV: Final[str] = "SYNIRMOS_LOG_LEVEL"
DEFAULT_LOG_LEVEL: Final[str] = "INFO"

_VALID_LEVELS: Final[dict[str, int]] = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "WARN": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}
_SECRET_TOKENS: Final[tuple[str, ...]] = (
    "api_key",
    "apikey",
    "authorization",
    "password",
    "passwd",
    "secret",
    "token",
)

_STAGE_STACK: ContextVar[tuple[str, ...]] = ContextVar("synirmos_log_stage_stack", default=())
_CONTEXT_FIELDS: ContextVar[dict[str, Any] | None] = ContextVar(
    "synirmos_log_context_fields", default=None
)


def _is_sensitive_key(key: str) -> bool:
    """Return ``True`` when a context field name resembles a credential."""
    lowered = key.lower()
    return any(token in lowered for token in _SECRET_TOKENS)


def redact_context(fields: Mapping[str, Any] | None) -> dict[str, Any]:
    """Copy a context mapping while recursively redacting credential-like keys.

    Args:
        fields: Optional key-value context mapping.

    Returns:
        A new dictionary safe to emit to log handlers or JSON APIs.
    """
    if not fields:
        return {}
    cleaned: dict[str, Any] = {}
    for key, value in fields.items():
        key_str = str(key)
        if _is_sensitive_key(key_str):
            cleaned[key_str] = "***"
        elif isinstance(value, Mapping):
            cleaned[key_str] = redact_context(value)
        elif isinstance(value, (str, int, float, bool)) or value is None:
            cleaned[key_str] = value
        else:
            cleaned[key_str] = str(value)
    return cleaned


def parse_log_level(level: str | int | None, *, default: str = DEFAULT_LOG_LEVEL) -> int:
    """Parse a logging level name or integer into a standard :mod:`logging` level.

    Args:
        level: Level name (case-insensitive), integer level, or ``None`` to use
            ``default``.
        default: Fallback level name when ``level`` is ``None`` or blank.

    Returns:
        Numeric :mod:`logging` level constant.

    Raises:
        ValueError: If ``level`` is not a recognized logging level.
    """
    if level is None:
        return _VALID_LEVELS[default.upper()]
    if isinstance(level, bool):
        raise ValueError(f"Unsupported log level: {level!r}")
    if isinstance(level, int):
        if level < 0:
            raise ValueError(f"Log level must be non-negative, got {level}")
        return level
    if isinstance(level, str):
        cleaned = level.strip().upper()
        if not cleaned:
            return _VALID_LEVELS[default.upper()]
        if cleaned in _VALID_LEVELS:
            return _VALID_LEVELS[cleaned]
        raise ValueError(
            f"Unsupported log level {level!r}; choose from DEBUG, INFO, WARNING, ERROR, CRITICAL"
        )
    raise ValueError(f"Unsupported log level type: {type(level).__name__}")


def current_stage() -> str:
    """Return the active hierarchical processing stage (or ``"general"``)."""
    stack = _STAGE_STACK.get()
    return ".".join(stack) if stack else "general"


def current_log_context() -> dict[str, Any]:
    """Return a copy of the active stage's redacted key-value context fields."""
    fields = _CONTEXT_FIELDS.get()
    return dict(fields) if fields else {}


@contextmanager
def log_stage(stage: str, **fields: Any) -> Iterator[None]:
    """Bind a hierarchical processing stage and context fields for nested log calls.

    Stages nest cleanly (for example, entering ``"tool"`` inside
    ``"extraction.jere"`` yields ``"extraction.jere.tool"``). Context variables
    are always restored on exit, even when an exception propagates.

    Args:
        stage: Non-blank stage segment (for example, ``"extraction.jere"``).
        **fields: Optional contextual key-value metadata attached to every log
            record emitted within this block.
    """
    cleaned = stage.strip()
    segments = tuple(part.strip() for part in cleaned.split(".") if part.strip())
    if not segments:
        raise ValueError("log stage must not be blank")
    prev_stack = _STAGE_STACK.get()
    overlap = 0
    for count in range(min(len(prev_stack), len(segments)), 0, -1):
        if prev_stack[-count:] == segments[:count]:
            overlap = count
            break
    next_stack = (*prev_stack, *segments[overlap:])
    prev_fields = _CONTEXT_FIELDS.get()
    merged = dict(prev_fields) if prev_fields else {}
    merged.update(redact_context(fields))
    stack_token = _STAGE_STACK.set(next_stack)
    fields_token = _CONTEXT_FIELDS.set(merged)
    try:
        yield
    finally:
        _STAGE_STACK.reset(stack_token)
        _CONTEXT_FIELDS.reset(fields_token)


class StageContextFilter(logging.Filter):
    """Attach active processing stage and redacted context to every ``LogRecord``."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Populate ``record.stage`` and ``record.stage_context`` in place."""
        explicit_stage = getattr(record, "stage", None)
        record.stage = (
            str(explicit_stage)
            if isinstance(explicit_stage, str) and explicit_stage
            else current_stage()
        )
        base_context = current_log_context()
        explicit_context = getattr(record, "stage_context", None)
        if isinstance(explicit_context, Mapping):
            base_context.update(redact_context(explicit_context))
        record.stage_context = base_context
        return True


class StageFormatter(logging.Formatter):
    """Human-readable formatter including ISO-like timestamp, level, stage, and context."""

    def __init__(self) -> None:
        super().__init__(
            fmt="%(asctime)s %(levelname)-7s [%(stage)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )

    def format(self, record: logging.LogRecord) -> str:
        """Render the formatted log line with compact ``key=value`` context fields."""
        if not hasattr(record, "stage"):
            record.stage = current_stage()
        rendered = super().format(record)
        context = getattr(record, "stage_context", None)
        if isinstance(context, Mapping) and context:
            pairs = " ".join(f"{key}={value}" for key, value in context.items())
            return f"{rendered} | {pairs}"
        return rendered


def get_logger(name: str) -> logging.Logger:
    """Return a logger in the ``synirmos`` namespace with stage context attached.

    Args:
        name: Module or subsystem name (for example, ``__name__``).

    Returns:
        A configured :class:`logging.Logger` instance.
    """
    full_name = (
        name
        if name == LOGGER_NAME or name.startswith(f"{LOGGER_NAME}.")
        else f"{LOGGER_NAME}.{name}"
    )
    logger = logging.getLogger(full_name)
    if not any(isinstance(flt, StageContextFilter) for flt in logger.filters):
        logger.addFilter(StageContextFilter())
    return logger


def get_log_level() -> str:
    """Return the effective level name currently set on the top-level ``synirmos`` logger."""
    root = logging.getLogger(LOGGER_NAME)
    effective = (
        root.level
        if root.level != logging.NOTSET
        else parse_log_level(os.environ.get(LOG_LEVEL_ENV))
    )
    return logging.getLevelName(effective)


def set_log_level(level: str | int) -> int:
    """Set the top-level ``synirmos`` logger level dynamically at runtime.

    Args:
        level: Target logging level name or integer.

    Returns:
        The resolved numeric logging level.
    """
    numeric = parse_log_level(level)
    root = logging.getLogger(LOGGER_NAME)
    root.setLevel(numeric)
    for handler in root.handlers:
        if getattr(handler, "_synirmos_managed", False):
            handler.setLevel(numeric)
    return numeric


def configure_logging(
    level: str | int | None = None,
    *,
    stream: TextIO | None = None,
    env: Mapping[str, str] | None = None,
    force: bool = False,
) -> logging.Logger:
    """Configure the top-level ``synirmos`` logger from an explicit level or ``SYNIRMOS_LOG_LEVEL``.

    Args:
        level: Optional explicit level name or integer. When ``None``, reads
            ``SYNIRMOS_LOG_LEVEL`` from ``env`` (or :data:`os.environ`),
            defaulting to ``"INFO"``.
        stream: Optional text stream for the managed :class:`logging.StreamHandler`.
            Defaults to :data:`sys.stderr`.
        env: Optional environment mapping overriding :data:`os.environ`.
        force: When ``True``, replaces any existing managed stream handler.

    Returns:
        The top-level ``synirmos`` :class:`logging.Logger`.
    """
    source_env = os.environ if env is None else env
    resolved = parse_log_level(level if level is not None else source_env.get(LOG_LEVEL_ENV))
    root = logging.getLogger(LOGGER_NAME)
    root.setLevel(resolved)
    if not any(isinstance(flt, StageContextFilter) for flt in root.filters):
        root.addFilter(StageContextFilter())

    existing = [h for h in root.handlers if getattr(h, "_synirmos_managed", False)]
    if force:
        for handler in existing:
            root.removeHandler(handler)
        existing = []
    if not existing:
        handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
        handler.setFormatter(StageFormatter())
        handler.addFilter(StageContextFilter())
        handler.setLevel(resolved)
        handler._synirmos_managed = True  # type: ignore[attr-defined]
        root.addHandler(handler)
    else:
        for handler in existing:
            handler.setLevel(resolved)
    return root


def _bootstrap_root_logger() -> None:
    """Attach a ``NullHandler`` by default, or activate stream logging if ``SYNIRMOS_LOG_LEVEL`` is set."""
    root = logging.getLogger(LOGGER_NAME)
    if not any(isinstance(flt, StageContextFilter) for flt in root.filters):
        root.addFilter(StageContextFilter())
    raw_env = os.environ.get(LOG_LEVEL_ENV)
    if raw_env and raw_env.strip():
        try:
            configure_logging(raw_env)
            return
        except ValueError:
            pass
    if not root.handlers:
        root.addHandler(logging.NullHandler())


_bootstrap_root_logger()
