"""Explicit, reusable JERE limits.

Limits are ordinary library configuration supplied to
:class:`~synirmos.processing.agentic.JereExtractor`; they are not a new TOML
surface. Every field is part of the provider cache identity, so changing a limit
invalidates cached proposals rather than reusing output produced under different
bounds. Character and count limits are provider bounds, not model-token,
memory-time or wall-clock guarantees.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from ...core.models import FrozenModel

__all__ = ["JERE_METHOD", "JERE_METHOD_VERSION", "JereLimits"]

JERE_METHOD = "jere-basic"
JERE_METHOD_VERSION = "3"


class JereLimits(FrozenModel):
    """Bounded context, observation, tool-step, timeout, and proposal sizes for one provider."""

    max_context_chars: int = Field(default=4000, ge=1)
    max_observation_chars: int = Field(default=2000, ge=1)
    max_entities: int = Field(default=32, ge=1)
    max_relations: int = Field(default=64, ge=1)
    max_tool_steps: int = Field(default=10, ge=0)
    request_timeout_seconds: float | None = Field(default=30.0, gt=0.0)
    inline_known_entities: int = Field(default=32, ge=0, le=200)
    enable_graph_tools: bool = Field(default=True)
    enable_subject_tools: bool | Literal["auto"] = Field(default="auto")
    allow_repeated_entity_quotes: bool = Field(default=True)
