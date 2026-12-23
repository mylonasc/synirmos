"""Ontology-grounded neuro-symbolic post-extraction correction.

Inspired by *Better Later than Sooner* (arXiv:2605.29168), this neutral stage
repairs and canonicalizes extracted candidates **after** raw proposal and
**before** closed-world validation and human review. Every transformation is
deterministic, strictly auditable via :class:`CorrectionReport`, preserves
verbatim byte-verified evidence spans without inventing evidence, and never
approves or writes to the graph.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from ..core.contracts import ArtifactSpec, json_fingerprint
from ..core.extraction import (
    EntityCandidate,
    ExtractionCandidates,
    ExtractionOperation,
    RelationCandidate,
)
from ..core.graph import EntityRecord
from ..core.logging import get_logger
from ..core.models import FrozenModel
from ..core.ports.extraction import Extractor
from .schema import ExtractionSchema

__all__ = [
    "CorrectingExtractor",
    "CorrectionAction",
    "CorrectionPolicy",
    "CorrectionReport",
    "correct_candidates",
]

_LOGGER = get_logger(__name__)

CorrectionKind = Literal[
    "aligned_entity_class",
    "canonicalized_inverse",
    "reversed_endpoints",
    "deduplicated_relation",
    "dropped_schema_mismatch",
]


class CorrectionPolicy(FrozenModel):
    """Explicit opt-in rules for ontology-grounded post-extraction correction."""

    align_known_classes: bool = True
    canonicalize_inverses: bool = True
    repair_reversed_endpoints: bool = False
    drop_unrepairable_relations: bool = False
    canonical_inverses: tuple[tuple[str, str], ...] = ()


class CorrectionAction(FrozenModel):
    """One auditable post-extraction repair or pruning decision."""

    kind: CorrectionKind
    candidate_key: str
    before: str
    after: str
    rationale: str


class CorrectionReport(FrozenModel):
    """Summary of all neuro-symbolic corrections applied to a proposal."""

    actions: tuple[CorrectionAction, ...] = ()

    @property
    def repaired_count(self) -> int:
        return sum(
            1
            for a in self.actions
            if a.kind in ("aligned_entity_class", "canonicalized_inverse", "reversed_endpoints")
        )

    @property
    def dropped_count(self) -> int:
        return sum(
            1
            for a in self.actions
            if a.kind in ("deduplicated_relation", "dropped_schema_mismatch")
        )

    @property
    def aligned_classes(self) -> int:
        return sum(1 for a in self.actions if a.kind == "aligned_entity_class")

    @property
    def canonicalized_inverses(self) -> int:
        return sum(1 for a in self.actions if a.kind == "canonicalized_inverse")


def _normalize_name(name: str) -> str:
    cleaned = " ".join(name.strip().split()).casefold()
    for article in ("the ", "a ", "an "):
        if cleaned.startswith(article):
            return cleaned[len(article) :]
    return cleaned


def _known_class_priors(
    known_entities: Sequence[EntityRecord],
    allowed_classes: frozenset[str],
) -> dict[str, str]:
    """Return normalized name -> unique approved ``class_id`` from the evolving KG."""
    buckets: dict[str, set[str]] = {}
    for entity in known_entities:
        props = entity.properties.to_dict()
        name = props.get("name")
        class_id = props.get("class_id")
        if (
            isinstance(name, str)
            and name.strip()
            and isinstance(class_id, str)
            and class_id in allowed_classes
        ):
            buckets.setdefault(_normalize_name(name), set()).add(class_id)
    return {norm: next(iter(classes)) for norm, classes in buckets.items() if len(classes) == 1}


def _schema_accepts(
    schema: ExtractionSchema,
    predicate_id: str,
    subject_class: str,
    object_class: str,
) -> bool:
    try:
        schema.check_predicate(predicate_id, subject_class, object_class)
    except ValueError:
        return False
    return True


def _align_entities(
    entities: tuple[EntityCandidate, ...],
    priors: dict[str, str],
    actions: list[CorrectionAction],
) -> tuple[EntityCandidate, ...]:
    if not priors:
        return entities
    updated: list[EntityCandidate] = []
    for entity in entities:
        prior = priors.get(_normalize_name(entity.name))
        if prior is not None and prior != entity.class_id:
            actions.append(
                CorrectionAction(
                    kind="aligned_entity_class",
                    candidate_key=entity.local_key,
                    before=entity.class_id,
                    after=prior,
                    rationale=(f"Aligned class of {entity.name!r} to approved KG class {prior!r}"),
                )
            )
            updated.append(entity.model_copy(update={"class_id": prior}))
        else:
            updated.append(entity)
    return tuple(updated)


def _correct_one_relation(
    relation: RelationCandidate,
    *,
    class_of: dict[str, str],
    schema: ExtractionSchema,
    policy: CorrectionPolicy,
    inverse_map: dict[str, str],
    actions: list[CorrectionAction],
) -> RelationCandidate | None:
    s_cls = class_of.get(relation.subject_key)
    o_cls = class_of.get(relation.object_key)
    if s_cls is None or o_cls is None:
        return relation

    current = relation
    if policy.canonicalize_inverses and current.predicate_id in inverse_map:
        canonical_pred = inverse_map[current.predicate_id]
        if _schema_accepts(schema, canonical_pred, o_cls, s_cls):
            actions.append(
                CorrectionAction(
                    kind="canonicalized_inverse",
                    candidate_key=current.local_key,
                    before=f"({current.subject_key}, {current.predicate_id}, {current.object_key})",
                    after=f"({current.object_key}, {canonical_pred}, {current.subject_key})",
                    rationale=(
                        f"Folded declared inverse {current.predicate_id!r} "
                        f"into canonical predicate {canonical_pred!r}"
                    ),
                )
            )
            current = current.model_copy(
                update={
                    "subject_key": current.object_key,
                    "object_key": current.subject_key,
                    "predicate_id": canonical_pred,
                }
            )
            s_cls, o_cls = o_cls, s_cls

    if not _schema_accepts(schema, current.predicate_id, s_cls, o_cls):
        if policy.repair_reversed_endpoints and _schema_accepts(
            schema, current.predicate_id, o_cls, s_cls
        ):
            actions.append(
                CorrectionAction(
                    kind="reversed_endpoints",
                    candidate_key=current.local_key,
                    before=f"({current.subject_key}, {current.predicate_id}, {current.object_key})",
                    after=f"({current.object_key}, {current.predicate_id}, {current.subject_key})",
                    rationale=(
                        f"Swapped endpoints to satisfy {current.predicate_id!r} "
                        f"domain/range ({o_cls} -> {s_cls})"
                    ),
                )
            )
            current = current.model_copy(
                update={
                    "subject_key": current.object_key,
                    "object_key": current.subject_key,
                }
            )
        elif policy.drop_unrepairable_relations:
            actions.append(
                CorrectionAction(
                    kind="dropped_schema_mismatch",
                    candidate_key=current.local_key,
                    before=f"({current.subject_key}, {current.predicate_id}, {current.object_key})",
                    after="dropped",
                    rationale=(
                        f"Predicate {current.predicate_id!r} rejects endpoint classes "
                        f"({s_cls}, {o_cls})"
                    ),
                )
            )
            return None
    return current


def _deduplicate_relations(
    relations: list[RelationCandidate],
    actions: list[CorrectionAction],
) -> tuple[RelationCandidate, ...]:
    by_sig: dict[tuple, RelationCandidate] = {}
    order: list[tuple] = []
    for rel in relations:
        sig = (
            rel.subject_key,
            rel.predicate_id,
            rel.object_key,
            rel.polarity,
            rel.epistemic_world,
            rel.holder_agent_id,
        )
        existing = by_sig.get(sig)
        if existing is None:
            by_sig[sig] = rel
            order.append(sig)
            continue
        merged_evidence = tuple(dict.fromkeys((*existing.evidence, *rel.evidence)))
        by_sig[sig] = existing.model_copy(update={"evidence": merged_evidence})
        actions.append(
            CorrectionAction(
                kind="deduplicated_relation",
                candidate_key=rel.local_key,
                before=f"({rel.subject_key}, {rel.predicate_id}, {rel.object_key})",
                after=existing.local_key,
                rationale=(
                    f"Merged duplicate relation into {existing.local_key!r} "
                    "while preserving distinct evidence spans"
                ),
            )
        )
    return tuple(by_sig[sig] for sig in order)


def correct_candidates(
    candidates: ExtractionCandidates,
    schema: ExtractionSchema,
    *,
    policy: CorrectionPolicy | None = None,
    known_entities: Sequence[EntityRecord] = (),
) -> tuple[ExtractionCandidates, CorrectionReport]:
    """Apply deterministic ontology-grounded post-extraction corrections.

    Args:
        candidates: Raw extracted candidates from any ``Extractor``.
        schema: Compiled :class:`ExtractionSchema` for the active release.
        policy: Explicit correction toggles and declared inverse pairs.
        known_entities: Optional already-approved KG entities supplying
            unambiguous class priors for recurring mentions.

    Returns:
        ``(corrected_candidates, CorrectionReport)`` with every repair logged.
    """
    active_policy = policy or CorrectionPolicy()
    actions: list[CorrectionAction] = []
    allowed_classes = frozenset(schema.allowed_classes)

    entities = candidates.entities
    if active_policy.align_known_classes and known_entities:
        priors = _known_class_priors(known_entities, allowed_classes)
        entities = _align_entities(entities, priors, actions)

    class_of = {e.local_key: e.class_id for e in entities}
    inverse_map = dict(active_policy.canonical_inverses)
    repaired_relations: list[RelationCandidate] = []
    for rel in candidates.relations:
        fixed = _correct_one_relation(
            rel,
            class_of=class_of,
            schema=schema,
            policy=active_policy,
            inverse_map=inverse_map,
            actions=actions,
        )
        if fixed is not None:
            repaired_relations.append(fixed)

    deduped_relations = _deduplicate_relations(repaired_relations, actions)
    report = CorrectionReport(actions=tuple(actions))
    if actions:
        _LOGGER.info(
            "Post-extraction correction applied %d action(s): repaired=%d dropped=%d",
            len(actions),
            report.repaired_count,
            report.dropped_count,
        )
        corrected = candidates.model_copy(
            update={"entities": entities, "relations": deduped_relations}
        )
        return corrected, report
    return candidates, report


class CorrectingExtractor:
    """Composable :class:`Extractor` decorator applying post-extraction correction.

    Wraps any neutral :class:`Extractor` and applies :func:`correct_candidates`
    between raw proposal and downstream closed-world validation, keeping the
    trust boundary in ``propose_and_validate`` unchanged while folding the
    correction policy into the derived ``task_spec`` fingerprint.
    """

    def __init__(
        self,
        inner: Extractor,
        schema: ExtractionSchema,
        *,
        policy: CorrectionPolicy | None = None,
        known_entities: Sequence[EntityRecord] = (),
    ) -> None:
        if not isinstance(inner, Extractor):
            raise TypeError("inner must implement the neutral Extractor port")
        self._inner = inner
        self._schema = schema
        self._policy = policy or CorrectionPolicy()
        self._known_entities = tuple(known_entities)
        self._correction_report = CorrectionReport()

    @property
    def inner(self) -> Extractor:
        return self._inner

    @property
    def policy(self) -> CorrectionPolicy:
        return self._policy

    @property
    def correction_report(self) -> CorrectionReport:
        return self._correction_report

    @property
    def report(self) -> Any:
        return getattr(self._inner, "report", None)

    @property
    def task_spec(self) -> ArtifactSpec:
        inner_task = getattr(self._inner, "task_spec", None)
        base = (
            inner_task.model_dump(mode="json")
            if isinstance(inner_task, ArtifactSpec)
            else {"inner": f"{type(self._inner).__module__}:{type(self._inner).__qualname__}"}
        )
        return ArtifactSpec(
            implementation=f"{__name__}:CorrectingExtractor",
            implementation_version="1",
            config_fingerprint=json_fingerprint(
                {
                    "inner": base,
                    "policy": self._policy.model_dump(mode="json"),
                    "known_entity_count": len(self._known_entities),
                }
            ),
        )

    @property
    def model_spec(self) -> ArtifactSpec | None:
        spec = getattr(self._inner, "model_spec", None)
        return spec if isinstance(spec, ArtifactSpec) else None

    @property
    def prompt_spec(self) -> ArtifactSpec | None:
        spec = getattr(self._inner, "prompt_spec", None)
        return spec if isinstance(spec, ArtifactSpec) else None

    @property
    def tools_spec(self) -> ArtifactSpec | None:
        spec = getattr(self._inner, "tools_spec", None)
        return spec if isinstance(spec, ArtifactSpec) else None

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
        raw = self._inner.propose(operation, run_id=run_id)
        corrected, report = correct_candidates(
            raw,
            self._schema,
            policy=self._policy,
            known_entities=self._known_entities,
        )
        self._correction_report = report
        return corrected
