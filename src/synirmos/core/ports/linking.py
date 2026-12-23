"""Entity-linking capability port, with no canonical graph write authority."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..linking import LinkingContext, LinkingReport

__all__ = ["EntityLinker"]


@runtime_checkable
class EntityLinker(Protocol):
    """Propose canonical entity links for validated extraction candidates.

    Implementations may be deterministic (exact/normalized name matching),
    lexical/fuzzy, vector-indexed, LLM-disambiguating, composite pipelines, or
    bounded agentic loops inspecting a scoped graph subset during ingestion.

    Invariants:
        - Read-only: linkers never mutate graph storage or approve publication.
        - Scoped: every proposed ``target_entity_id`` must belong to the pinned
          ``known_entities`` (or their active canonical representatives) in
          ``context``.
        - Auditable: every proposal records its strategy, confidence, ranked
          alternatives, and human-readable rationale.
    """

    name: str
    version: str

    def link(self, context: LinkingContext, *, run_id: str) -> LinkingReport: ...
