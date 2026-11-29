"""Caller-supplied extraction vocabulary for one agent run; no ontology engine.

A flat allow-list only: classes and predicates the model may emit, verbatim.
Domain/range, inheritance, and closed-world admissibility stay downstream
(schema validation), never in the agent. The provider binds the vocabulary
fingerprint into cache keys and retry-stable operation identity comes from the
caller's operation, so a changed vocabulary can never reuse another run's
proposals.
"""

from __future__ import annotations

from ...core.contracts import NonBlank, json_fingerprint
from ...core.models import FrozenModel


class ProposerVocabulary(FrozenModel):
    """Exact closed vocabulary for model output; membership checks only."""

    allowed_classes: tuple[NonBlank, ...] = ()
    allowed_predicates: tuple[NonBlank, ...] = ()

    @property
    def fingerprint(self) -> str:
        return json_fingerprint(
            {
                "classes": sorted(set(self.allowed_classes)),
                "predicates": sorted(set(self.allowed_predicates)),
            }
        )

    def check_class(self, class_id: str) -> None:
        if class_id not in set(self.allowed_classes):
            raise ValueError(f"class {class_id!r} is not in the proposer vocabulary")

    def check_predicate(self, predicate_id: str) -> None:
        if predicate_id not in set(self.allowed_predicates):
            raise ValueError(f"predicate {predicate_id!r} is not in the proposer vocabulary")
