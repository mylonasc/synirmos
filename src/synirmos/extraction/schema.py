"""Caller-supplied extraction vocabulary; no ontology compiler or agent dependency."""

from __future__ import annotations

from ..core.contracts import ContractModel, NonBlank, json_fingerprint


class ExtractionSchema(ContractModel):
    """Allowed classes/predicates with optional domain/range alternatives.

    Multiple allowed domain/range classes are alternatives, not conjunctive
    native axioms. Empty domain/range means unconstrained for this slice.
    """

    allowed_classes: tuple[NonBlank, ...] = ()
    allowed_predicates: tuple[NonBlank, ...] = ()
    domains: dict[NonBlank, tuple[NonBlank, ...]] = {}
    ranges: dict[NonBlank, tuple[NonBlank, ...]] = {}

    @property
    def fingerprint(self) -> str:
        return json_fingerprint(self.model_dump(mode="json"))

    def check_class(self, class_id: str) -> None:
        if class_id not in self.allowed_classes:
            raise ValueError(f"class {class_id!r} not in extraction schema")

    def check_predicate(self, predicate_id: str, subject_class: str, object_class: str) -> None:
        if predicate_id not in self.allowed_predicates:
            raise ValueError(f"predicate {predicate_id!r} not in extraction schema")
        domains = self.domains.get(predicate_id, ())
        if domains and subject_class not in domains:
            raise ValueError(f"predicate {predicate_id!r} domain excludes {subject_class!r}")
        ranges = self.ranges.get(predicate_id, ())
        if ranges and object_class not in ranges:
            raise ValueError(f"predicate {predicate_id!r} range excludes {object_class!r}")
