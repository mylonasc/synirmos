"""Traversal expansions from the pinned release's own Horn declarations.

These mirror, one declaration step at a time, the same SubPropertyOf,
InverseOf and Symmetric axioms ``processing.ontology.native`` emits into the
compiled program. Rule composition and transitive closure remain native
entailment — reported with proofs by point reasoning — and are never
synthesized here. A derived edge is only ever presented as derived, together
with the observed base edge that grounds it.

No storage, model or transport access: release metadata in, pure data out.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..processing.ontology.artifacts import validate_release
from ..processing.ontology.models import OntologyRelease, OntologyStatus

if TYPE_CHECKING:
    from ..processing.ontology.models import OntologyProperty


def contextual_predicates(release: OntologyRelease) -> tuple[str, ...]:
    """Inspect validated metadata; this helper alone grants no policy authority."""
    validate_release(release)
    return tuple(
        sorted(
            p.property_id
            for p in release.properties
            if p.contextualizing and p.status == OntologyStatus.ACTIVE
        )
    )


@dataclass(frozen=True)
class InferenceRules:
    """Per-predicate expansion tables admitted by one validated release.

    Gate (policy): an expansion fires only when its base predicate or its
    derived predicate is contextualizing-and-active (``allowed``). This is
    retrieval policy, not entailment: the native program has no contextual
    flag, so what this admits is always a subset of native entailment while
    keeping context construction gated on declared context predicates.
    """

    allowed: tuple[str, ...]
    # base predicate -> allowed active ancestors (SubPropertyOf, transitive).
    subproperty_parents: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # base predicate -> derived predicates from either side of an InverseOf.
    inverse_flips: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # active symmetric predicates that are themselves contextualizing.
    symmetric_flips: frozenset[str] = frozenset()

    @property
    def forward_predicates(self) -> frozenset[str]:
        """Stored predicates an outgoing fanout must fetch (exact + subproperty bases)."""
        return frozenset(self.allowed) | frozenset(self.subproperty_parents)

    @property
    def reverse_predicates(self) -> frozenset[str]:
        """Stored predicates whose incoming links can ground a flipped derived edge."""
        return frozenset(self.inverse_flips) | self.symmetric_flips


def _parents_of(prop: OntologyProperty, active: dict[str, OntologyProperty]) -> tuple[str, ...]:
    """Active ancestors via parent_ids, cycle-guarded, in declaration order."""
    seen: set[str] = set()
    out: list[str] = []
    pending = list(prop.parent_ids)
    while pending:
        parent = pending.pop(0)
        if parent in seen:
            continue
        seen.add(parent)
        item = active.get(parent)
        if item is not None:
            out.append(parent)
            pending.extend(item.parent_ids)
    return tuple(out)


def traversal_rules(release: OntologyRelease, allowed: tuple[str, ...]) -> InferenceRules:
    """Build the single-step expansion tables for one validated release pin."""
    validate_release(release)
    active = {p.property_id: p for p in release.properties if p.status == OntologyStatus.ACTIVE}
    allowed_set = set(allowed)
    subproperty_parents: dict[str, tuple[str, ...]] = {}
    inverse_flips: dict[str, set[str]] = {}
    for property_id, prop in active.items():
        parents = tuple(p for p in _parents_of(prop, active) if p in allowed_set)
        if parents:
            subproperty_parents[property_id] = parents
        if prop.entailment is None:
            continue
        target = prop.entailment.inverse_of
        if target is not None and target in active:
            # InverseOf(property_id, target) is bidirectional in the native
            # program: either edge direction grounds the other predicate.
            if property_id in allowed_set or target in allowed_set:
                inverse_flips.setdefault(property_id, set()).add(target)
                inverse_flips.setdefault(target, set()).add(property_id)
    symmetric_flips = frozenset(
        property_id
        for property_id, prop in active.items()
        if prop.entailment is not None and prop.entailment.symmetric and property_id in allowed_set
    )
    return InferenceRules(
        allowed=allowed,
        subproperty_parents=subproperty_parents,
        inverse_flips={key: tuple(sorted(values)) for key, values in inverse_flips.items()},
        symmetric_flips=symmetric_flips,
    )


def rule_declarations(release: OntologyRelease) -> dict[str, int]:
    """Count the declared expansions, for the output's inference summary."""
    active = {p.property_id for p in release.properties if p.status == OntologyStatus.ACTIVE}
    inverse = sum(
        1
        for p in release.properties
        if p.status == OntologyStatus.ACTIVE
        and p.entailment is not None
        and p.entailment.inverse_of in active
    )
    symmetric = sum(
        1
        for p in release.properties
        if p.status == OntologyStatus.ACTIVE and p.entailment is not None and p.entailment.symmetric
    )
    subproperty = sum(
        1
        for p in release.properties
        if p.status == OntologyStatus.ACTIVE
        for parent in p.parent_ids
        if parent in active
    )
    return {"inverse_of": inverse, "symmetric": symmetric, "subproperty": subproperty}


def derived_facts(
    rules: InferenceRules, source_id: str, predicate_id: str, target_id: str
) -> tuple[tuple[str, str, str, str], ...]:
    """Cited-direction expansions of one observed positive edge.

    Returns ``(derivation, derived_source, derived_predicate, derived_target)``
    tuples in deterministic order; the base edge itself is never re-emitted.
    """
    out: list[tuple[str, str, str, str]] = []
    for parent in rules.subproperty_parents.get(predicate_id, ()):
        if parent != predicate_id:
            out.append(("subproperty", source_id, parent, target_id))
    for flip in rules.inverse_flips.get(predicate_id, ()):
        out.append(("inverse", target_id, flip, source_id))
    if predicate_id in rules.symmetric_flips:
        out.append(("symmetric", target_id, predicate_id, source_id))
    return tuple(sorted(out))
