"""Compile an immutable release into the closed extraction vocabulary."""

from __future__ import annotations

from ...extraction.schema import AttributeRule, ExtractionSchema
from .artifacts import validate_release
from .models import OntologyRelease
from .registry import OntologyRegistry


def compile_schema(release: OntologyRelease) -> ExtractionSchema:
    """Active classes/properties only; multiple domain/range entries stay alternatives."""
    from .models import OntologyStatus

    validate_release(release)
    classes = tuple(c.class_id for c in release.classes if c.status is OntologyStatus.ACTIVE)
    active_properties = tuple(p for p in release.properties if p.status is OntologyStatus.ACTIVE)
    properties = tuple(p for p in active_properties if p.datatype is None)
    active = set(classes)
    if any(p not in active for c in release.classes if c.class_id in active for p in c.parent_ids):
        raise ValueError("active class references an inactive parent")
    if any(c not in active for p in active_properties for c in (*p.domains, *p.ranges)):
        raise ValueError("active property references an inactive domain/range")
    registry = OntologyRegistry(
        classes=release.classes, properties=release.properties, updated_at=release.created_at
    )
    return ExtractionSchema(
        allowed_classes=classes,
        allowed_predicates=tuple(p.property_id for p in properties),
        domains={
            p.property_id: registry.allowed_classes_for(p.property_id, "domains")
            for p in properties
        },
        ranges={
            p.property_id: registry.allowed_classes_for(p.property_id, "ranges") for p in properties
        },
        attribute_rules=tuple(
            AttributeRule(
                property_id=p.property_id,
                datatype=p.datatype,
                entity_classes=registry.allowed_classes_for(p.property_id, "domains")
                if p.domains or not p.datatype.relation_predicates
                else (),
            )
            for p in active_properties
            if p.datatype is not None
        ),
    )
