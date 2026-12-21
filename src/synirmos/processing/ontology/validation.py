"""Compile validation plans without adding rules to an ontology's Horn program."""

from dataclasses import dataclass

from gestaltdb.ontology import TYPE_PREDICATE
from gestaltdb.reasoning.structural import (
    CardinalityBound,
    ExclusiveGroup,
    RequiredField,
    StructuralSuite,
)
from gestaltdb.reasoning.validation import ValidationSuite, find_unsatisfiable

from .models import OntologyRelease, OntologyStatus


@dataclass(frozen=True)
class ValidationPlan:
    consistency: ValidationSuite
    structural: StructuralSuite

    subclasses: tuple[tuple[str, str], ...]

    def unsatisfiable(self) -> tuple[str, ...]:
        return find_unsatisfiable(self.subclasses, self.consistency.disjoint)


def compile_validation(release: OntologyRelease) -> ValidationPlan | None:
    """Called only after exact release and reference validation."""
    classes = sorted((c.class_id, c.validation) for c in release.classes if c.validation)
    props = [(p.property_id, p.validation) for p in release.properties if p.validation]
    if not classes and not props:
        return None
    consistency = ValidationSuite(
        membership=TYPE_PREDICATE,
        disjoint=tuple((c, other) for c, v in classes for other in v.disjoint_with),
        disjoint_properties=tuple((p, other) for p, v in props for other in v.disjoint_with),
        irreflexive=tuple(p for p, v in props if v.irreflexive),
        functional=tuple(p for p, v in props if v.functional_conflict),
    )
    structural = StructuralSuite(
        membership=TYPE_PREDICATE,
        closed_classes=tuple(c for c, v in classes if v.closed),
        required=tuple(RequiredField(c, p) for c, v in classes for p in v.required),
        cardinalities=tuple(
            CardinalityBound(c, b.property_id, b.minimum, b.maximum)
            for c, v in classes
            for b in v.cardinalities
        ),
        exclusive=tuple(
            ExclusiveGroup(c, g.properties, g.mode) for c, v in classes for g in v.exclusive
        ),
    )
    subclasses = tuple(
        sorted(
            (c.class_id, p)
            for c in release.classes
            if c.status == OntologyStatus.ACTIVE
            for p in c.parent_ids
        )
    )
    return ValidationPlan(consistency, structural, subclasses)
