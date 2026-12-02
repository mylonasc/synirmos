"""Deterministic JERE evaluation against annotated fixtures.

The harness is pure: it measures already-returned :class:`ExtractionCandidates`,
never calls a model, graph, or storage backend. Entity identity for scoring is
the annotation's normalized ``(name, class_id)`` pair; relations resolve their
caller-local endpoint keys to those pairs. This is fixture-local comparison,
not canonical identity, name-based merging, or publication approval.

Structural acceptance (bounded candidate shape, verifiable evidence) is
reported separately from semantic quality (precision, recall and F1 against
labels). Abstention is observable but is not credited as accuracy.
A perfect score on a scripted model only proves the harness and provider agree
with their annotations; it is not evidence of real-model quality.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Self

from pydantic import Field, model_validator

from ...core.contracts import NonBlank
from ...core.documents import ContentMismatchError
from ...core.extraction import ClaimPolarity, ExtractionCandidates
from ...core.models import FrozenModel
from .vocabulary import ProposerVocabulary

__all__ = [
    "EntityLabel",
    "JereGold",
    "JereQuality",
    "JereScore",
    "JereStructure",
    "RelationLabel",
    "load_jere_gold",
    "score_jere",
]


def _identity(name: str, class_id: str) -> tuple[str, str]:
    """Compare annotation labels without inventing canonical identity."""

    return (" ".join(name.split()).casefold(), class_id)


class EntityLabel(FrozenModel):
    """One annotated entity; ``key`` is fixture-local and never canonical."""

    key: NonBlank
    name: NonBlank
    class_id: NonBlank

    @property
    def identity(self) -> tuple[str, str]:
        return _identity(self.name, self.class_id)


class RelationLabel(FrozenModel):
    """One annotated relation over fixture-local entity keys."""

    subject_key: NonBlank
    predicate_id: NonBlank
    object_key: NonBlank
    polarity: ClaimPolarity = ClaimPolarity.POSITIVE


class JereGold(FrozenModel):
    """Labeled input, vocabulary and expected proposals for one fixture."""

    fixture: NonBlank
    text: NonBlank
    vocabulary: ProposerVocabulary = Field(default_factory=ProposerVocabulary)
    entities: tuple[EntityLabel, ...] = ()
    relations: tuple[RelationLabel, ...] = ()

    @model_validator(mode="after")
    def resolvable_relations(self) -> Self:
        keys = [entity.key for entity in self.entities]
        if len(set(keys)) != len(keys):
            raise ValueError("gold entity keys must be unique")
        known = set(keys)
        for relation in self.relations:
            if relation.subject_key not in known or relation.object_key not in known:
                raise ValueError("gold relation endpoints must reference gold entity keys")
        return self


def load_jere_gold(path: str | Path) -> JereGold:
    """Read a JSON fixture; malformed labels fail before any scoring."""

    return JereGold.model_validate_json(Path(path).read_text(encoding="utf-8"))


class JereQuality(FrozenModel):
    """Set-based precision/recall/F1 for one proposal kind."""

    true_positives: int
    predicted: int
    expected: int
    precision: float
    recall: float
    f1: float

    @classmethod
    def measure(
        cls,
        predicted: Sequence[object],
        expected: Sequence[object],
    ) -> JereQuality:
        predicted_set = set(predicted)
        expected_set = set(expected)
        true_positives = len(predicted_set & expected_set)
        if predicted_set:
            precision = true_positives / len(predicted_set)
        else:
            precision = 0.0 if expected_set else 1.0
        recall = true_positives / len(expected_set) if expected_set else 1.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        return cls(
            true_positives=true_positives,
            predicted=len(predicted_set),
            expected=len(expected_set),
            precision=round(precision, 6),
            recall=round(recall, 6),
            f1=round(f1, 6),
        )


class JereStructure(FrozenModel):
    """Observed structural facts, deliberately separate from label accuracy."""

    predicted_entities: int
    predicted_relations: int
    duplicate_entities: int = 0
    duplicate_relations: int = 0
    evidence_failures: int = 0
    evidence_checked: bool = False
    empty_proposals: bool = False


class JereScore(FrozenModel):
    fixture: NonBlank
    entities: JereQuality
    relations: JereQuality
    structure: JereStructure

    def is_structurally_clean(self, *, require_evidence: bool = True) -> bool:
        """True when evidence did not contradict source bytes and was actually checked."""

        return self.structure.evidence_failures == 0 and (
            self.structure.evidence_checked or not require_evidence
        )


def score_jere(
    predicted: ExtractionCandidates,
    gold: JereGold,
    *,
    original: bytes | None = None,
) -> JereScore:
    """Compare proposals with annotations; optionally re-verify evidence bytes."""

    evidence_checked = original is not None
    evidence_failures = 0
    predicted_entities: list[tuple[str, str]] = []
    entity_identity: dict[str, tuple[str, str]] = {}
    for entity in predicted.entities:
        identity = _identity(entity.name, entity.class_id)
        predicted_entities.append(identity)
        entity_identity[entity.local_key] = identity
        if original is not None:
            try:
                for evidence in entity.evidence:
                    evidence.verify(original)
            except (ContentMismatchError, ValueError):
                evidence_failures += 1

    predicted_relations: list[tuple[object, ...]] = []
    for relation in predicted.relations:
        subject = entity_identity[relation.subject_key]
        target = entity_identity[relation.object_key]
        predicted_relations.append(
            (subject, relation.predicate_id, target, relation.polarity.value)
        )
        if original is not None:
            try:
                for evidence in relation.evidence:
                    evidence.verify(original)
            except (ContentMismatchError, ValueError):
                evidence_failures += 1

    gold_identity = {entity.key: entity.identity for entity in gold.entities}
    expected_entities = [entity.identity for entity in gold.entities]
    expected_relations = [
        (
            gold_identity[relation.subject_key],
            relation.predicate_id,
            gold_identity[relation.object_key],
            relation.polarity.value,
        )
        for relation in gold.relations
    ]

    predicted_entity_set = set(predicted_entities)
    predicted_relation_set = set(predicted_relations)
    return JereScore(
        fixture=gold.fixture,
        entities=JereQuality.measure(predicted_entity_set, set(expected_entities)),
        relations=JereQuality.measure(predicted_relation_set, set(expected_relations)),
        structure=JereStructure(
            predicted_entities=len(predicted.entities),
            predicted_relations=len(predicted.relations),
            duplicate_entities=len(predicted_entities) - len(predicted_entity_set),
            duplicate_relations=len(predicted_relations) - len(predicted_relation_set),
            evidence_failures=evidence_failures,
            evidence_checked=evidence_checked,
            empty_proposals=not predicted.entities and not predicted.relations,
        ),
    )
