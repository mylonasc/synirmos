"""Compile an immutable release into the closed extraction vocabulary."""

from __future__ import annotations

from ...extraction.correction import CorrectionPolicy
from ...extraction.schema import AttributeRule, ExtractionSchema
from .models import OntologyRelease
from .tbox import tbox_index_for


def canonical_inverse_pairs(release: OntologyRelease) -> tuple[tuple[str, str], ...]:
    """Derive ``(non_contextualizing_inverse, canonical_predicate)`` pairs from a release.

    When property ``Q`` is active and contextualizing and declares
    ``entailment.inverse_of == P`` where ``P`` is non-contextualizing (for
    example ``onto:works_for`` with inverse ``onto:employs``), folding raw
    ``(s, P, t)`` extractions into ``(t, Q, s)`` preserves the canonical
    retrieval direction without losing provenance.
    """
    from .models import OntologyStatus

    active = {p.property_id: p for p in release.properties if p.status is OntologyStatus.ACTIVE}
    pairs: list[tuple[str, str]] = []
    for prop in active.values():
        inverse_id = None if prop.entailment is None else prop.entailment.inverse_of
        if not inverse_id or inverse_id not in active:
            continue
        other = active[inverse_id]
        if prop.contextualizing and not other.contextualizing:
            pairs.append((other.property_id, prop.property_id))
        elif other.contextualizing and not prop.contextualizing:
            pairs.append((prop.property_id, other.property_id))
    return tuple(sorted(set(pairs)))


def correction_policy_for_release(
    release: OntologyRelease,
    *,
    align_known_classes: bool = True,
    canonicalize_inverses: bool = True,
    repair_reversed_endpoints: bool = False,
    drop_unrepairable_relations: bool = False,
) -> CorrectionPolicy:
    """Build a :class:`CorrectionPolicy` populated with the release's canonical inverses."""
    return CorrectionPolicy(
        align_known_classes=align_known_classes,
        canonicalize_inverses=canonicalize_inverses,
        repair_reversed_endpoints=repair_reversed_endpoints,
        drop_unrepairable_relations=drop_unrepairable_relations,
        canonical_inverses=canonical_inverse_pairs(release),
    )


def compile_schema(release: OntologyRelease) -> ExtractionSchema:
    """Active classes/properties only; multiple domain/range entries stay alternatives."""
    from .models import OntologyStatus

    tbox = tbox_index_for(release)
    classes = tuple(c.class_id for c in release.classes if c.status is OntologyStatus.ACTIVE)
    active_properties = tuple(p for p in release.properties if p.status is OntologyStatus.ACTIVE)
    properties = tuple(p for p in active_properties if p.datatype is None)
    active = set(classes)
    if any(p not in active for c in release.classes if c.class_id in active for p in c.parent_ids):
        raise ValueError("active class references an inactive parent")
    if any(c not in active for p in active_properties for c in (*p.domains, *p.ranges)):
        raise ValueError("active property references an inactive domain/range")
    active_prop_ids = {p.property_id for p in active_properties}
    if any(parent not in active_prop_ids for p in active_properties for parent in p.parent_ids):
        raise ValueError("active property references an inactive/unknown parent")
    return ExtractionSchema(
        allowed_classes=classes,
        allowed_predicates=tuple(p.property_id for p in properties),
        domains={
            p.property_id: tbox.allowed_classes_for(p.property_id, "domains") for p in properties
        },
        ranges={
            p.property_id: tbox.allowed_classes_for(p.property_id, "ranges") for p in properties
        },
        attribute_rules=tuple(
            AttributeRule(
                property_id=p.property_id,
                datatype=p.datatype,
                entity_classes=tbox.allowed_classes_for(p.property_id, "domains")
                if p.domains or not p.datatype.relation_predicates
                else (),
            )
            for p in active_properties
            if p.datatype is not None
        ),
    )
