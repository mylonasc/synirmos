"""Shared strategy descriptors and the studio proposer shape.

Descriptors are the single source of truth for both the HTTP metadata endpoint
and the browser form renderer. A concrete strategy implements ``propose`` for the
neutral port and records diagnostics/confidence for on-screen inspection.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from synirmos.core.contracts import ArtifactSpec
from synirmos.core.extraction import ExtractionCandidates, ExtractionOperation

from ..fields import field as form_field


@dataclass(slots=True)
class ProposalOutcome:
    """Non-neutral information the studio may display, never publish."""

    diagnostics: dict[str, Any] = field(default_factory=dict)
    confidence: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


class StudioExtractor(Protocol):
    """A neutral ``Extractor`` plus task/model identity and diagnostics."""

    outcome: ProposalOutcome

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates: ...

    @property
    def task_spec(self) -> ArtifactSpec: ...

    @property
    def model_spec(self) -> ArtifactSpec: ...

    @property
    def prompt_spec(self) -> ArtifactSpec: ...

    @property
    def tools_spec(self) -> ArtifactSpec: ...


def descriptor(
    *,
    strategy_id: str,
    name: str,
    kind: str,
    status: str,
    summary: str,
    details: list[str],
    fields: list[dict[str, Any]] | None = None,
    capabilities: dict[str, bool] | None = None,
    install_hint: str | None = None,
    tag: str = "",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": strategy_id,
        "name": name,
        "kind": kind,
        "status": status,
        "summary": summary,
        "details": details,
        "fields": fields or [],
        "capabilities": capabilities or {},
        "tag": tag,
    }
    if install_hint:
        payload["install_hint"] = install_hint
    return payload


__all__ = [
    "ProposalOutcome",
    "StudioExtractor",
    "descriptor",
    "form_field",
]
