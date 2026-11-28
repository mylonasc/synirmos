"""Compile an immutable release into the closed extraction vocabulary."""

from __future__ import annotations

from ...extraction.schema import ExtractionSchema
from .models import OntologyRelease


def compile_schema(release: OntologyRelease) -> ExtractionSchema:
    """Active classes/properties only; multiple domain/range entries stay alternatives."""
    from .models import OntologyStatus

    classes = tuple(c.class_id for c in release.classes if c.status is OntologyStatus.ACTIVE)
    properties = tuple(p for p in release.properties if p.status is OntologyStatus.ACTIVE)
    return ExtractionSchema(
        allowed_classes=classes,
        allowed_predicates=tuple(p.property_id for p in properties),
        domains={p.property_id: tuple(p.domains) for p in properties if p.domains},
        ranges={p.property_id: tuple(p.ranges) for p in properties if p.ranges},
    )
