"""Tests for ontology-grounded neuro-symbolic post-extraction correction (#127)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from synirmos.core.context import ExposureSet
from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import SourceSpan, TextDocument
from synirmos.core.extraction import (
    EntityCandidate,
    EvidenceSpan,
    ExtractionCandidates,
    ExtractionOperation,
    ExtractionSubject,
    RelationCandidate,
)
from synirmos.core.graph import (
    ApprovalStatus,
    EntityRecord,
    ScopeGrant,
    ScopeRequest,
    SnapshotPin,
    Visibility,
)
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.extraction.correction import (
    CorrectingExtractor,
    correct_candidates,
)
from synirmos.extraction.profiles import profile_for_extractor, propose_and_validate
from synirmos.processing.ontology.compiler import (
    canonical_inverse_pairs,
    compile_schema,
    correction_policy_for_release,
)
from synirmos.processing.ontology.models import (
    OntologyClass,
    OntologyProperty,
    OntologyRelease,
    PropertyEntailment,
)
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.sources.text_document import capture_text

T0 = datetime(2026, 6, 1, tzinfo=UTC)
TIMING = RevisionTiming(valid=ValidInterval(start=T0), observed_at=T0, info_horizon=T0)
PERSON = "onto:person"
ORG = "onto:organization"
METHOD = "onto:method"
WORKS_FOR = "onto:works_for"
EMPLOYS = "onto:employs"
USES = "onto:uses"


def _release_with_inverse() -> OntologyRelease:
    registry = OntologyRegistry(updated_at=T0)
    registry, _ = registry.register_class(OntologyClass(class_id=PERSON, name="person"), at=T0)
    registry, _ = registry.register_class(OntologyClass(class_id=ORG, name="organization"), at=T0)
    registry, _ = registry.register_class(OntologyClass(class_id=METHOD, name="method"), at=T0)
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id=EMPLOYS,
            name="employs",
            domains=(ORG,),
            ranges=(PERSON,),
            contextualizing=False,
        ),
        at=T0,
    )
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id=WORKS_FOR,
            name="works for",
            domains=(PERSON,),
            ranges=(ORG,),
            contextualizing=True,
            entailment=PropertyEntailment(inverse_of=EMPLOYS),
        ),
        at=T0,
    )
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id=USES,
            name="uses",
            domains=(PERSON, ORG),
            ranges=(METHOD,),
            contextualizing=True,
        ),
        at=T0,
    )
    return registry.release("rel:corr-v1", at=T0, created_by="test")


def _visibility() -> Visibility:
    return Visibility(
        source_instance="demo",
        collection_ids=("col:demo",),
        approval=ApprovalStatus.APPROVED,
        timing=TIMING,
    )


def _span_for(captured, quote: str) -> EvidenceSpan:
    text = captured.data.decode("utf-8")
    idx = text.index(quote)
    start = len(text[:idx].encode("utf-8"))
    end = start + len(quote.encode("utf-8"))
    return EvidenceSpan(
        span=SourceSpan(
            revision_id=captured.revision.revision_id,
            content=captured.revision.content,
            start=start,
            end=end,
        ),
        quote=quote,
        encoding="utf-8",
    )


def _operation(text: str, schema):
    captured = capture_text(
        text,
        document=TextDocument(key=SourceKey(source_instance="demo", native_key="corr.txt")),
        timing=TIMING,
        media_type="text/plain",
    )
    vis = _visibility()
    subject = ExtractionSubject(
        revision=captured.revision,
        span=SourceSpan(
            revision_id=captured.revision.revision_id,
            content=captured.revision.content,
            start=0,
            end=len(captured.data),
        ),
        text=text,
        visibility=vis,
    )
    point = ReadPoint(valid_time=T0, info_horizon=T0)
    pin = SnapshotPin(
        database_id="test:db",
        snapshot_id="snap:1",
        provenance_fingerprint=json_fingerprint("p"),
        graph_profile_fingerprint=json_fingerprint("g"),
        point=point,
        ontology_release="rel:corr-v1",
    )
    scope = ScopeGrant(
        principal_id="u",
        authorization_fingerprint=json_fingerprint("a"),
        snapshot=pin,
        collection_ids=("col:demo",),
        source_instances=("demo",),
    ).restrict(ScopeRequest(point=point))

    class _StubExtractor:
        def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
            return ExtractionCandidates(operation=operation, run_id=run_id)

    op = ExtractionOperation(
        subject=subject,
        profile=profile_for_extractor(_StubExtractor(), schema, ontology_release="rel:corr-v1"),
        exposure=ExposureSet(scope=scope, contexts=()),
    )
    return op, captured


def test_canonical_inverse_pairs_and_policy_for_release():
    release = _release_with_inverse()
    pairs = canonical_inverse_pairs(release)
    # WORKS_FOR precedes EMPLOYS in declaration order, so EMPLOYS folds into WORKS_FOR.
    assert pairs == ((EMPLOYS, WORKS_FOR),)
    policy = correction_policy_for_release(release)
    assert policy.canonical_inverses == ((EMPLOYS, WORKS_FOR),)
    assert policy.align_known_classes is True
    assert policy.canonicalize_inverses is True
    assert policy.repair_reversed_endpoints is False
    assert policy.drop_unrepairable_relations is False


def test_aligns_recurring_entity_class_from_unambiguous_known_kg_priors():
    release = _release_with_inverse()
    schema = compile_schema(release)
    text = "Ada Vale uses the Aurora method at North Observatory."
    op, captured = _operation(text, schema)

    known = (
        EntityRecord(
            entity_id="ent:aurora",
            version_id="v1",
            labels=(METHOD,),
            properties={"name": "Aurora method", "class_id": METHOD},
            visibility=_visibility(),
            evidence_ids=("ev:1",),
        ),
        # Conflicting prior for "North Observatory" must NOT force a class change.
        EntityRecord(
            entity_id="ent:no-1",
            version_id="v1",
            labels=(ORG,),
            properties={"name": "North Observatory", "class_id": ORG},
            visibility=_visibility(),
            evidence_ids=("ev:2",),
        ),
        EntityRecord(
            entity_id="ent:no-2",
            version_id="v1",
            labels=(METHOD,),
            properties={"name": "North Observatory", "class_id": METHOD},
            visibility=_visibility(),
            evidence_ids=("ev:3",),
        ),
    )
    raw = ExtractionCandidates(
        operation=op,
        run_id="run:align",
        entities=(
            EntityCandidate(
                operation_id=op.operation_id,
                local_key="e0",
                name="Ada Vale",
                class_id=PERSON,
                evidence=(_span_for(captured, "Ada Vale"),),
            ),
            EntityCandidate(
                operation_id=op.operation_id,
                local_key="e1",
                name="the Aurora method",
                class_id=ORG,  # drifted class!
                evidence=(_span_for(captured, "the Aurora method"),),
            ),
            EntityCandidate(
                operation_id=op.operation_id,
                local_key="e2",
                name="North Observatory",
                class_id=ORG,
                evidence=(_span_for(captured, "North Observatory"),),
            ),
        ),
        relations=(
            RelationCandidate(
                operation_id=op.operation_id,
                local_key="r0",
                subject_key="e0",
                predicate_id=USES,
                object_key="e1",
                evidence=(_span_for(captured, "Ada Vale uses the Aurora method"),),
            ),
        ),
    )

    corrected, report = correct_candidates(
        raw, schema, policy=correction_policy_for_release(release), known_entities=known
    )
    assert corrected.entities[1].class_id == METHOD
    assert corrected.entities[2].class_id == ORG
    assert report.aligned_classes == 1
    assert report.repaired_count == 1
    assert report.actions[0].kind == "aligned_entity_class"


def test_canonicalizes_declared_inverse_and_deduplicates_preserving_evidence():
    release = _release_with_inverse()
    schema = compile_schema(release)
    text = "North Observatory employs Ada Vale. Ada Vale works for North Observatory."
    op, captured = _operation(text, schema)

    raw = ExtractionCandidates(
        operation=op,
        run_id="run:inv",
        entities=(
            EntityCandidate(
                operation_id=op.operation_id,
                local_key="e0",
                name="Ada Vale",
                class_id=PERSON,
                evidence=(_span_for(captured, "Ada Vale"),),
            ),
            EntityCandidate(
                operation_id=op.operation_id,
                local_key="e1",
                name="North Observatory",
                class_id=ORG,
                evidence=(_span_for(captured, "North Observatory"),),
            ),
        ),
        relations=(
            RelationCandidate(
                operation_id=op.operation_id,
                local_key="r0",
                subject_key="e1",
                predicate_id=EMPLOYS,
                object_key="e0",
                evidence=(_span_for(captured, "North Observatory employs Ada Vale"),),
            ),
            RelationCandidate(
                operation_id=op.operation_id,
                local_key="r1",
                subject_key="e0",
                predicate_id=WORKS_FOR,
                object_key="e1",
                evidence=(_span_for(captured, "Ada Vale works for North Observatory"),),
            ),
        ),
    )

    corrected, report = correct_candidates(
        raw, schema, policy=correction_policy_for_release(release)
    )
    assert len(corrected.relations) == 1
    rel = corrected.relations[0]
    assert (rel.subject_key, rel.predicate_id, rel.object_key) == ("e0", WORKS_FOR, "e1")
    assert len(rel.evidence) == 2
    assert report.canonicalized_inverses == 1
    assert report.dropped_count == 1


def test_reversed_endpoints_opt_in_and_unrepairable_relation_pruning():
    release = _release_with_inverse()
    schema = compile_schema(release)
    text = "North Observatory works for Ada Vale. North Observatory uses Ada Vale."
    op, captured = _operation(text, schema)

    raw = ExtractionCandidates(
        operation=op,
        run_id="run:rev",
        entities=(
            EntityCandidate(
                operation_id=op.operation_id,
                local_key="e0",
                name="Ada Vale",
                class_id=PERSON,
                evidence=(_span_for(captured, "Ada Vale"),),
            ),
            EntityCandidate(
                operation_id=op.operation_id,
                local_key="e1",
                name="North Observatory",
                class_id=ORG,
                evidence=(_span_for(captured, "North Observatory"),),
            ),
        ),
        relations=(
            RelationCandidate(
                operation_id=op.operation_id,
                local_key="r0",
                subject_key="e1",  # reversed!
                predicate_id=WORKS_FOR,
                object_key="e0",
                evidence=(_span_for(captured, "North Observatory works for Ada Vale"),),
            ),
            RelationCandidate(
                operation_id=op.operation_id,
                local_key="r1",
                subject_key="e1",
                predicate_id=USES,
                object_key="e0",  # unrepairable: neither PERSON nor ORG is METHOD
                evidence=(_span_for(captured, "North Observatory uses Ada Vale"),),
            ),
        ),
    )

    # Default policy keeps invalid drafts intact for closed-world validation to reject.
    untouched, default_report = correct_candidates(
        raw, schema, policy=correction_policy_for_release(release)
    )
    assert untouched == raw
    assert default_report.actions == ()

    # Opt-in policy repairs the reversed relation and prunes the unrepairable one.
    repaired, repair_report = correct_candidates(
        raw,
        schema,
        policy=correction_policy_for_release(
            release,
            repair_reversed_endpoints=True,
            drop_unrepairable_relations=True,
        ),
    )
    assert len(repaired.relations) == 1
    assert (
        repaired.relations[0].subject_key,
        repaired.relations[0].predicate_id,
        repaired.relations[0].object_key,
    ) == ("e0", WORKS_FOR, "e1")
    assert repair_report.repaired_count == 1
    assert repair_report.dropped_count == 1


def test_correcting_extractor_decorator_integrates_with_propose_and_validate():
    release = _release_with_inverse()
    schema = compile_schema(release)
    text = "North Observatory employs Ada Vale."
    op, captured = _operation(text, schema)

    class _StaticExtractor:
        def __init__(self):
            self.report = {"source": "static"}

        def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
            return ExtractionCandidates(
                operation=operation,
                run_id=run_id,
                entities=(
                    EntityCandidate(
                        operation_id=operation.operation_id,
                        local_key="e0",
                        name="Ada Vale",
                        class_id=PERSON,
                        evidence=(_span_for(captured, "Ada Vale"),),
                    ),
                    EntityCandidate(
                        operation_id=operation.operation_id,
                        local_key="e1",
                        name="North Observatory",
                        class_id=ORG,
                        evidence=(_span_for(captured, "North Observatory"),),
                    ),
                ),
                relations=(
                    RelationCandidate(
                        operation_id=operation.operation_id,
                        local_key="r0",
                        subject_key="e1",
                        predicate_id=EMPLOYS,
                        object_key="e0",
                        evidence=(_span_for(captured, "North Observatory employs Ada Vale"),),
                    ),
                ),
            )

    policy = correction_policy_for_release(release)
    wrapper = CorrectingExtractor(_StaticExtractor(), schema, policy=policy)
    profile = profile_for_extractor(wrapper, schema, ontology_release="rel:corr-v1")
    op2 = op.model_copy(update={"profile": profile})

    admitted, gaps = propose_and_validate(op2, wrapper, schema, captured.data, run_id="run:wrap")
    assert gaps == ()
    assert len(admitted.relations) == 1
    assert admitted.relations[0].predicate_id == WORKS_FOR
    assert wrapper.correction_report.canonicalized_inverses == 1
    assert wrapper.report == {"source": "static"}
    assert wrapper.inner is not None
    assert wrapper.policy == policy

    with pytest.raises(TypeError, match="Extractor"):
        CorrectingExtractor("not-an-extractor", schema)  # type: ignore[arg-type]
