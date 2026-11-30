"""Seed document-domain ontology: the starting contract for ONTO-KG slices.

The seed is declarative (S2-03): the canonical pair lives in
``resources/seed_ontology.{ttl,policy.json}`` and this module only loads it.
The programmatic builder was removed after pinned-fingerprint equivalence was
proven (see ``tests/test_ontology_document.py``).
"""

from __future__ import annotations

from datetime import datetime

from ...core.models import ensure_utc
from .document import load_seed_document
from .registry import OntologyRegistry

__all__ = ["seed_document_ontology"]


def seed_document_ontology(*, at: datetime) -> OntologyRegistry:
    """Load the packaged seed pair as a mutable builder labeled with ``at``."""

    document = load_seed_document()
    registry = document.author()
    if registry.updated_at != ensure_utc(at):
        registry = registry.model_copy(update={"updated_at": ensure_utc(at)})
    return registry
