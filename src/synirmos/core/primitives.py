"""Foundational neutral value primitives shared across core contracts.

Kept free of legacy repository configuration models so importing neutral
document, graph, context, extraction, or reasoning contracts never pulls in
repository TOML settings.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

__all__ = ["CoverageGap", "CoverageStatus", "FrozenModel", "ensure_utc"]


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must include a UTC offset")
    return value.astimezone(UTC)


class FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CoverageStatus(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


class CoverageGap(FrozenModel):
    code: str
    status: CoverageStatus
    message: str
    source: str
    source_ids: tuple[str, ...] = ()
    retryable: bool = False
