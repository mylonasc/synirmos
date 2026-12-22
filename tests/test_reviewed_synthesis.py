"""Reviewed cross-chunk synthesis on LMDB: per-span byte proofs, scope and horizon rules.

Every span of a synthesis claim re-verifies against the frozen bytes of its own
revision, and its cited chunk occurrence and evidence record must be visible at
the review pin with matching content. Single-chunk claims, repeated spans,
shared evidence, foreign predicates, invisible supports and backdated reviews
are all refused; retraction restores absence without touching observed records.
"""

from datetime import UTC, datetime, timedelta

import pytest

from synirmos.core.context import ContextRequest, EvidenceRecord, KnowledgeQuery
from synirmos.core.contracts import json_fingerprint
from synirmos.core.documents import ContentMismatchError, ContentReference, SourceSpan
from synirmos.core.graph import (
    ApprovalStatus,
    ApprovedVersionReview,
    GraphWriteBatch,
    Properties,
    ScopeGrant,
    ScopeRequest,
    Visibility,
)
from synirmos.core.models import GraphSettings
from synirmos.core.synthesis import (
    PublishedSynthesisRef,
    SynthesisClaim,
    SynthesisDecision,
    SynthesisRetraction,
    SynthesisSpan,
    verify_synthesis_spans,
)
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.runtime.publication import PublicationError
from synirmos.runtime.synthesis import record_reviewed_synthesis, retract_reviewed_synthesis
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.batches import iter_write_batches
from synirmos.storage.mappings.evidence import EvidenceMapper
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider, OntologyMapper
from synirmos.storage.mappings.resolved import ResolvedMapper
from synirmos.storage.mappings.synthesis import (
    REVIEWED_LABEL,
    SynthesisMapper,
    read_decision,
)
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy

STORY = datetime(2026, 12, 1, tzinfo=UTC)
REVIEW = STORY + timedelta(days=1)
WITHDRAWN = REVIEW + timedelta(days=1)
LATE = STORY + timedelta(days=5)

PERSON, ORG = "onto:person", "onto:organization"
LEDGER = "onto:attested_in"
EV_SOURCE, EV_COLLECTION = "evidence:synthesis", "evidence:synthesis:col"
REVISION = "revision:chapter"
LATE_REVISION = "revision:late-note"

CHUNK_A = b"Ada arrived at the wharf before dawn. "
CHUNK_B = b"The clerks of Acme denied the ledger was signed."
LATE_CHUNK = b"Late note from the archive: the ledger copy was forged."
BODY = CHUNK_A + CHUNK_B
CUT = len(CHUNK_A)
QUOTE_A = CHUNK_A[:24].decode()
QUOTE_B = CHUNK_B[:21].decode()
QUOTE_LATE = LATE_CHUNK[10:34].decode()


def _content(data: bytes = BODY) -> ContentReference:
    return ContentReference.from_bytes(data)


def _span_at(
    evidence_id: str,
    chunk_id: str,
    revision: str,
    data: bytes,
    start: int,
    end: int,
    quote: str,
) -> SynthesisSpan:
    return SynthesisSpan(
        evidence_id=evidence_id,
        chunk_occurrence_id=chunk_id,
        span=SourceSpan(revision_id=revision, content=_content(data), start=start, end=end),
        quote=quote,
    )


def _span(evidence_id: str, chunk_id: str, start: int, end: int, quote: str) -> SynthesisSpan:
    return _span_at(evidence_id, chunk_id, REVISION, BODY, start, end, quote)


def span_a() -> SynthesisSpan:
    return _span("ev:wharf", "chunk:wharf", 0, 24, QUOTE_A)


def span_b() -> SynthesisSpan:
    return _span("ev:ledger", "chunk:ledger", CUT, CUT + 21, QUOTE_B)


def span_late() -> SynthesisSpan:
    """A span whose capture only becomes knowable after the review pin."""
    return _span_at(
        "ev:late-note", "chunk:late-note", LATE_REVISION, LATE_CHUNK, 10, 34, QUOTE_LATE
    )


def _claim(spans=None, **changes) -> SynthesisClaim:
    fields = {
        "subject_id": "entity:ada",
        "predicate_id": LEDGER,
        "object_id": "entity:acme",
        "valid": ValidInterval(start=STORY),
        "rationale": "wharf timing and the denial quote jointly attest the ledger",
        "spans": tuple(spans) if spans is not None else (span_a(), span_b()),
    }
    fields.update(changes)
    return SynthesisClaim(**fields)


def _review(decision_id: str = "review:s1", decided_at: datetime = REVIEW):
    return ApprovedVersionReview(
        decision_id=decision_id,
        actor_id="editor",
        rationale="both quotes re-checked against the captured chapter",
        decided_at=decided_at,
    )


def _decision(claim: SynthesisClaim | None = None, **review) -> SynthesisDecision:
    return SynthesisDecision(claim=claim or _claim(), review=_review(**review))


@pytest.fixture
def world(tmp_path):
    """A pinned chapter in two chunks, each with its own cited evidence record."""
    registry = OntologyRegistry(updated_at=STORY)
    registry, _ = registry.register_class(OntologyClass(class_id=PERSON, name="Person"), at=STORY)
    registry, _ = registry.register_class(
        OntologyClass(class_id=ORG, name="Organization"), at=STORY
    )
    registry, _ = registry.register_property(
        OntologyProperty(property_id=LEDGER, name="attestedIn", contextualizing=True), at=STORY
    )
    release = registry.release("v1", at=STORY, created_by="test")

    ontology_mapper = OntologyMapper()
    resolved_mapper = ResolvedMapper(domain_predicates=(LEDGER,))
    evidence_mapper = EvidenceMapper()
    synthesis_mapper = SynthesisMapper()
    # EvidenceMapper intentionally carries no source/collection constants: the
    # caller owns evidence visibility, so name them explicitly.
    source_instances = (
        ontology_mapper.source_instance,
        resolved_mapper.source_instance,
        synthesis_mapper.source_instance,
        EV_SOURCE,
    )
    collection_ids = (
        ontology_mapper.collection_id,
        resolved_mapper.collection_id,
        synthesis_mapper.collection_id,
        EV_COLLECTION,
    )
    policy = WritePolicy(
        principal_id="host",
        authorization_fingerprint=json_fingerprint("a"),
        source_instances=source_instances,
        collection_ids=collection_ids,
        approvals=(ApprovalStatus.APPROVED,),
    )
    # Synthesis writes pin the exact activation, so their policy must carry it.
    synthesis_policy = policy.model_copy(
        update={"ontology_release": ontology_mapper.release_id("v1")}
    )
    timing = RevisionTiming(valid=ValidInterval(start=STORY), observed_at=STORY, info_horizon=STORY)
    late_timing = RevisionTiming(
        valid=ValidInterval(start=STORY), observed_at=LATE, info_horizon=LATE
    )

    def visibility(source: str, collection: str, when: RevisionTiming = timing) -> Visibility:
        return Visibility(
            source_instance=source,
            collection_ids=(collection,),
            approval=ApprovalStatus.APPROVED,
            timing=when,
        )

    def chunk(
        chunk_id: str,
        start: int,
        end: int,
        text: str,
        *,
        revision: str = REVISION,
        evidence_id: str,
        when: RevisionTiming = timing,
    ):
        write = resolved_mapper.chunk_node(
            chunk_id,
            visibility=visibility(
                resolved_mapper.source_instance, resolved_mapper.collection_id, when
            ),
        )
        return write.model_copy(
            update={
                "properties": Properties(
                    {
                        "revision_id": revision,
                        "span_start": start,
                        "span_end": end,
                        "text": text,
                    }
                ),
                "evidence_ids": (evidence_id,),
            }
        )

    def entity(entity_id: str, class_id: str, name: str):
        return resolved_mapper.entity(
            entity_id,
            class_id,
            name,
            ontology_version="v1",
            operation_id="op:1",
            visibility=visibility(resolved_mapper.source_instance, resolved_mapper.collection_id),
            assertion_id=f"assert:{entity_id}",
        )

    def evidence(
        evidence_id: str,
        start: int,
        end: int,
        quote: str,
        *,
        revision: str = REVISION,
        data: bytes = BODY,
        when: RevisionTiming = timing,
    ) -> EvidenceRecord:
        return EvidenceRecord(
            evidence_id=evidence_id,
            version_id=revision,
            visibility=visibility(EV_SOURCE, EV_COLLECTION, when),
            span=SourceSpan(revision_id=revision, content=_content(data), start=start, end=end),
            properties=Properties({"quote": quote}),
        )

    store = GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    )
    onto_writer = store.writer(profile=ontology_mapper.profile, policy=policy)
    for batch in iter_write_batches(
        list(ontology_mapper.project(release)),
        context=ontology_mapper.context(run_id="t", capture_id="v1"),
        payload_size=onto_writer.encoded_payload_bytes,
    ):
        onto_writer.write(batch)
    store.writer(profile=resolved_mapper.profile, policy=policy).write(
        GraphWriteBatch(
            context=resolved_mapper.context(run_id="t", capture_id="chapter"),
            entities=(
                chunk("chunk:wharf", 0, CUT, CHUNK_A.decode(), evidence_id="ev:wharf"),
                chunk("chunk:ledger", CUT, len(BODY), CHUNK_B.decode(), evidence_id="ev:ledger"),
                chunk(
                    "chunk:late-note",
                    0,
                    len(LATE_CHUNK),
                    LATE_CHUNK.decode(),
                    revision=LATE_REVISION,
                    evidence_id="ev:late-note",
                    when=late_timing,
                ),
                entity("entity:ada", PERSON, "Ada"),
                entity("entity:acme", ORG, "Acme"),
            ),
        )
    )
    store.writer(profile=evidence_mapper.profile, policy=policy).write(
        GraphWriteBatch(
            context=evidence_mapper.context(run_id="t", operation_id="rev:chapter"),
            entities=(
                evidence_mapper.project(evidence("ev:wharf", 0, 24, QUOTE_A)),
                evidence_mapper.project(evidence("ev:ledger", CUT, CUT + 21, QUOTE_B)),
                evidence_mapper.project(
                    evidence(
                        "ev:late-note",
                        10,
                        34,
                        QUOTE_LATE,
                        revision=LATE_REVISION,
                        data=LATE_CHUNK,
                        when=late_timing,
                    )
                ),
            ),
        )
    )
    store.prepare_reads()
    try:
        yield {
            "store": store,
            "mappers": dict(
                ontology=ontology_mapper,
                resolved=resolved_mapper,
                evidence=evidence_mapper,
                synthesis=synthesis_mapper,
            ),
            "policy": policy,
            "synthesis_policy": synthesis_policy,
            "source_instances": source_instances,
            "collection_ids": collection_ids,
            "release_id": ontology_mapper.release_id("v1"),
            "bytes": {REVISION: BODY, LATE_REVISION: LATE_CHUNK},
        }
    finally:
        store.close()


def _scope(world, *, known: datetime = REVIEW) -> ScopeGrant:
    resolved = world["mappers"]["resolved"]
    point = ReadPoint(valid_time=STORY, info_horizon=known)
    return ScopeGrant(
        principal_id="u",
        authorization_fingerprint=json_fingerprint("a"),
        snapshot=GestaltReadSessionFactory(world["store"]).pin(
            graph_profile_fingerprint=resolved.profile.fingerprint,
            point=point,
            ontology_release=world["release_id"],
        ),
        collection_ids=world["collection_ids"],
        source_instances=world["source_instances"],
        approvals=(ApprovalStatus.APPROVED,),
    ).restrict(ScopeRequest(point=point))


def _record(world, decision: SynthesisDecision, *, known: datetime = REVIEW, revisions=None):
    """Review at the current head; returns the mapper's decision-node identity."""
    mapper = world["mappers"]["synthesis"]
    with GestaltReadSessionFactory(world["store"]).open(_scope(world, known=known)) as session:
        ontology = GraphOntologyContextProvider().select_pinned(reader=session.reader)
        return record_reviewed_synthesis(
            decision,
            reader=session.reader,
            ontology=ontology,
            revisions=world["bytes"] if revisions is None else revisions,
            mapper=mapper,
            writer=world["store"].writer(profile=mapper.profile, policy=world["synthesis_policy"]),
            run_id=world["store"].run_id,
        )


def _synthesis(world, claim: SynthesisClaim, *, known: datetime = REVIEW):
    mapper = world["mappers"]["synthesis"]
    identity = mapper.synthesis_id(claim.claim_id)
    with GestaltReadSessionFactory(world["store"]).open(_scope(world, known=known)) as session:
        result = session.reader.read(
            ContextRequest(
                subject_id="test:reviewed-synthesis",
                scope=session.scope,
                query=KnowledgeQuery(entity_ids=(identity,)),
            )
        )
    return next((item for item in result.entities if item.labels == (REVIEWED_LABEL,)), None)


def _retract(world, claim: SynthesisClaim, *, decided_at: datetime = WITHDRAWN):
    record = _synthesis(world, claim)
    assert record is not None
    retraction = SynthesisRetraction(
        target=PublishedSynthesisRef(entity_id=record.entity_id, version_id=record.version_id),
        review=_review(decision_id="review:s2", decided_at=decided_at),
        valid=claim.valid,
    )
    mapper = world["mappers"]["synthesis"]
    with GestaltReadSessionFactory(world["store"]).open(_scope(world, known=decided_at)) as session:
        ontology = GraphOntologyContextProvider().select_pinned(reader=session.reader)
        return retract_reviewed_synthesis(
            retraction,
            reader=session.reader,
            ontology=ontology,
            mapper=mapper,
            writer=world["store"].writer(profile=mapper.profile, policy=world["synthesis_policy"]),
            run_id=world["store"].run_id,
        )


def test_reviewed_synthesis_persists_one_self_authenticating_decision(world):
    claim = _claim()
    _record(world, _decision(claim))
    record = _synthesis(world, claim, known=REVIEW)
    assert record is not None and record.visibility.reviewed_at == REVIEW
    assert record.evidence_ids == ("ev:ledger", "ev:wharf")
    assert read_decision(record) == _decision(claim)
    # The claim's own spans, quotes and per-revision bindings survive round-trip.
    restored = read_decision(record).claim
    assert {span.chunk_occurrence_id for span in restored.spans} == {"chunk:wharf", "chunk:ledger"}
    verify_synthesis_spans(restored, world["bytes"])


def test_identical_review_replays_the_same_version(world):
    decision = _decision()
    _record(world, decision)
    first = _synthesis(world, decision.claim, known=REVIEW)
    _record(world, decision)
    assert _synthesis(world, decision.claim, known=REVIEW) is not None
    assert _synthesis(world, decision.claim, known=REVIEW).version_id == first.version_id


def test_different_review_of_the_same_claim_is_refused(world):
    claim = _claim()
    _record(world, _decision(claim, decision_id="review:s1"))
    with pytest.raises(PublicationError, match="already occupies"):
        _record(world, _decision(claim, decision_id="review:other"))


def test_tampered_revision_bytes_are_refused(world):
    tampered = bytearray(BODY)
    tampered[5] = ord("o")
    with pytest.raises(ContentMismatchError):
        _record(world, _decision(), revisions={REVISION: bytes(tampered)})


def test_missing_frozen_revision_is_refused(world):
    with pytest.raises(ContentMismatchError, match="no frozen bytes"):
        _record(world, _decision(), revisions={})


def test_span_outside_its_pinned_chunk_window_is_refused(world):
    spanning = _span("ev:wharf", "chunk:wharf", 0, CUT + 1, BODY[: CUT + 1].decode())
    with pytest.raises(PublicationError, match="outside its pinned chunk window"):
        _record(world, _decision(_claim(spans=(spanning, span_b()))))


def test_span_must_match_its_own_cited_evidence_record(world):
    # Bytes verify (the quotes are real) but the citation names the wrong record.
    crossed = (
        _span("ev:ledger", "chunk:wharf", 0, 24, QUOTE_A),
        _span("ev:wharf", "chunk:ledger", CUT, CUT + 21, QUOTE_B),
    )
    with pytest.raises(PublicationError, match="does not cite this evidence"):
        _record(world, _decision(_claim(spans=crossed)))
    # Same chunk and evidence, but offsets disagree with the recorded citation.
    shifted = _span("ev:wharf", "chunk:wharf", 1, 24, CHUNK_A[1:24].decode())
    with pytest.raises(PublicationError, match="differs from its cited evidence record"):
        _record(world, _decision(_claim(spans=(shifted, span_b()))))


def test_single_chunk_claim_is_not_a_synthesis():
    same_chunk = _span("ev:wharf", "chunk:wharf", 5, 20, CHUNK_A[5:20].decode())
    with pytest.raises(ValueError, match="at least two chunk occurrences"):
        _claim(spans=(span_a(), same_chunk))


def test_repeated_span_or_shared_evidence_is_not_a_synthesis():
    with pytest.raises(ValueError, match="repeat the same span"):
        _claim(spans=(span_a(), span_b(), span_a()))
    shared = _span("ev:wharf", "chunk:ledger", CUT, CUT + 21, QUOTE_B)
    with pytest.raises(ValueError, match="its own cited evidence record"):
        _claim(spans=(span_a(), shared))


def test_foreign_predicate_is_refused(world):
    with pytest.raises(PublicationError, match="active in the pinned release"):
        _record(world, _decision(_claim(predicate_id="onto:invented")))


def test_invisible_support_is_refused_at_the_pin(world):
    # The late note's capture clock is after the review pin, so at that pin it
    # can never support a review, even though its bytes are real.
    late = _claim(spans=(span_a(), span_late()))
    with pytest.raises(PublicationError, match="not a visible Chunk record"):
        _record(world, _decision(late), known=REVIEW)
    # The same span supports a review made after its capture horizon.
    at_late = _decision(late, decision_id="review:late", decided_at=LATE)
    _record(world, at_late, known=LATE)
    assert _synthesis(world, late, known=LATE) is not None
    # And a review can never be backdated before the pin it is made at.
    backdated = _decision(_claim(), decision_id="review:s0", decided_at=STORY)
    with pytest.raises(PublicationError, match="cannot be backdated"):
        _record(world, backdated, known=REVIEW)


def test_retraction_restores_absence_without_touching_supports(world):
    claim = _claim()
    _record(world, _decision(claim))
    assert _synthesis(world, claim, known=REVIEW) is not None
    _retract(world, claim)
    assert _synthesis(world, claim, known=WITHDRAWN) is None
    assert _synthesis(world, claim, known=STORY) is None
    # The cited supports are untouched: the same decision is re-reviewable at a
    # later clock as a fresh audited record.
    later = WITHDRAWN + timedelta(days=1)
    _record(world, _decision(claim, decision_id="review:s3", decided_at=later), known=later)
    fresh = _synthesis(world, claim, known=later)
    assert fresh is not None and fresh.version_id is not None
    assert read_decision(fresh).review.decision_id == "review:s3"


def test_verify_synthesis_spans_checks_each_revision_separately():
    other = b"a second chapter, quoted exactly once"
    first = SynthesisSpan(
        evidence_id="ev:x",
        chunk_occurrence_id="chunk:x",
        span=SourceSpan(
            revision_id="rev:one", content=_content(b"first chapter bytes"), start=0, end=5
        ),
        quote="first",
    )
    second = SynthesisSpan(
        evidence_id="ev:y",
        chunk_occurrence_id="chunk:y",
        span=SourceSpan(revision_id="rev:two", content=_content(other), start=7, end=15),
        quote=other[7:15].decode(),
    )
    claim = SynthesisClaim(
        subject_id="entity:a",
        predicate_id=LEDGER,
        object_id="entity:b",
        valid=ValidInterval(start=STORY),
        rationale="two chapters",
        spans=(first, second),
    )
    verify_synthesis_spans(claim, {"rev:one": b"first chapter bytes", "rev:two": other})
    with pytest.raises(ContentMismatchError, match="rev:two"):
        verify_synthesis_spans(
            claim, {"rev:one": b"first chapter bytes", "rev:two": b"tampered chapter"}
        )
