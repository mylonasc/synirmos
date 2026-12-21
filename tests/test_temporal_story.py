"""Offline LMDB story demo: uv run --locked pytest -qs tests/test_temporal_story.py."""

from dataclasses import replace
from datetime import timedelta

from synirmos.core.context import ContextRequest, EvidenceRecord
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import SourceSpan, TextDocument
from synirmos.core.extraction import ClaimFrame, ClaimPolarity, ReviewDecision
from synirmos.core.graph import ApprovalStatus, GraphWriteBatch, Properties, Visibility
from synirmos.core.models import GraphSettings
from synirmos.core.reasoning import EpistemicQuery, GroundFact
from synirmos.core.supports import PublishedSupportRef, ReviewedSupportChange
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.facade import KnowledgeStore, PublishedRelease, Session
from synirmos.sources.text_document import capture_text
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.mappings.evidence import EvidenceMapper
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.point_reasoning import GestaltPointReasoningSession
from synirmos.storage.write_policy import WritePolicy
from tests.test_reviewed_equality import (
    ALIAS,
    DECISION,
    REVIEW,
    STORY,
    UNMERGE,
    VALID,
    WORKS,
    _conclusions,
    _decisions,
    _merge,
    _review_at,
    _target,
    _unmerge,
)
from tests.test_reviewed_equality import (
    world as story_fixture,
)

story = story_fixture
BELIEF = ClaimFrame(epistemic_world="alice:belief", holder_agent_id="alice")
DENIED = REVIEW + timedelta(hours=1)
FLASHBACK = REVIEW + timedelta(hours=2)
WITHDRAWN = REVIEW + timedelta(hours=3)


def _policy(story):
    return WritePolicy(
        principal_id="editor",
        authorization_fingerprint=story.scope.authorization_fingerprint,
        source_instances=story.scope.source_instances,
        collection_ids=story.scope.collection_ids,
        approvals=(ApprovalStatus.APPROVED,),
        ontology_release=story.scope.snapshot.ontology_release,
    )


def _append(story, reads, key, text, at, polarity, frame=None):
    """Publish a reviewed fixture with its own later source clock and original bytes."""
    source = "pub:test"
    frame = frame or ClaimFrame()
    timing = RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at)
    captured = capture_text(
        text,
        document=TextDocument(key=SourceKey(source_instance=source, native_key=key)),
        timing=timing,
        media_type="text/plain",
    )
    revision = captured.revision
    reads[revision.revision_id] = captured.data
    evidence = EvidenceRecord(
        evidence_id=f"quote:{key}",
        version_id=f"version:{key}",
        visibility=Visibility(
            source_instance=source,
            collection_ids=("pub:test:col",),
            approval=ApprovalStatus.APPROVED,
            timing=timing,
        ),
        properties=Properties({"quote": text}),
        span=SourceSpan(
            revision_id=revision.revision_id,
            content=revision.content,
            start=0,
            end=len(captured.data),
        ),
    )
    evidence_mapper = EvidenceMapper()
    policy = _policy(story).model_copy(update={"ontology_release": None})
    story.store.writer(profile=evidence_mapper.profile, policy=policy).write(
        GraphWriteBatch(
            context=evidence_mapper.context(run_id="t", operation_id=key),
            entities=(evidence_mapper.project(evidence),),
        )
    )
    mapper = story.mappers[-1]
    target = story.works.target_id
    review = ReviewDecision(
        decision_id=f"approval:{key}",
        actor_id="editor",
        decided_at=at,
        status=ApprovalStatus.APPROVED,
        rationale="Checked the dated staff note",
    )
    claim = mapper.domain_relationship(
        ALIAS,
        WORKS,
        target,
        frame=frame,
        polarity=polarity,
        ontology_version="v1",
        operation_id=key,
        assertion_id=key,
        review=review,
        statement_id=frame.statement_id(ALIAS, WORKS, target, polarity),
        evidence_ids=(evidence.evidence_id,),
        visibility=story.works.visibility.model_copy(
            update={"reviewed_at": at, "timing": timing.model_copy(update={"valid": VALID})}
        ),
    )
    story.store.writer(profile=mapper.profile, policy=policy).write(
        GraphWriteBatch(
            context=mapper.context(run_id="t", capture_id=revision.revision_id),
            relationships=(claim,),
        )
    )
    story.store.prepare_reads()
    return claim.relationship_id


def _inspect(story, scope, reads):
    assert scope.snapshot.point.valid_time == STORY
    fact = GroundFact(subject=ALIAS, predicate=WORKS, object=story.works.target_id)
    with story.sessions().open(scope) as session:
        reasoning = GestaltPointReasoningSession(
            session.reader, GraphOntologyContextProvider(), frozen_reads=reads
        )
        belief = reasoning.evaluate_epistemic(
            EpistemicQuery(fact=fact, world=BELIEF.epistemic_world)
        )
        objective = reasoning.evaluate_epistemic(EpistemicQuery(fact=fact))
    assert belief.status == "supported" and belief.supports[0].holder_agent_id == "alice"
    for result in (belief, objective):
        assert not result.gaps
        for support in result.supports:
            (citation,) = support.leaf.citations
            assert (
                citation.span.extract(reads[citation.span.revision_id]).decode() == citation.quote
            )
    print(scope.snapshot.point.info_horizon, "Alice:", belief.status, "world:", objective.status)
    return belief, objective


def _withdraw(story, scope, relationship_id):
    with story.sessions().open(scope) as inner:
        policy = GraphOntologyContextProvider().select_pinned(reader=inner.reader)
        session = Session(inner, ontology=PublishedRelease(policy.release, policy.activation_id))
        graph = inner.reader.read(ContextRequest(subject_id="review", scope=scope))
        target = next(r for r in graph.relationships if r.relationship_id == relationship_id)
        change = ReviewedSupportChange(
            target=PublishedSupportRef.from_record(target),
            valid=VALID,
            review=_review_at(
                "withdraw:denial", WITHDRAWN, rationale="The roster disproves the denial"
            ),
        )
        KnowledgeStore(story.store, run_id="t").revise_support(
            session, change, policy=_policy(story)
        )


def test_temporal_story(story, tmp_path):
    reads = {story.captured.revision.revision_id: story.captured.data}
    _append(
        story,
        reads,
        "belief",
        "Alice believes Ada Lovelace worked at Acme.",
        REVIEW,
        ClaimPolarity.POSITIVE,
        BELIEF,
    )
    early = story.pin()
    first = _inspect(story, early, reads)
    assert first[1].status == "unknown"
    denial = _append(
        story, reads, "denial", "Ada Lovelace did not work at Acme.", DENIED, ClaimPolarity.NEGATIVE
    )
    _append(
        story,
        reads,
        "roster",
        f"The roster for {STORY.date()} lists Ada Lovelace at Acme.",
        FLASHBACK,
        ClaimPolarity.POSITIVE,
    )
    late = story.pin(known=FLASHBACK)
    assert _inspect(story, story.pin(known=REVIEW), reads)[1].status == "unknown"
    assert _inspect(story, story.pin(known=DENIED), reads)[1].status == "refuted"
    both = _inspect(story, late, reads)
    assert both[1].status == "both" and len(both[1].supports) == 2
    story.store.close()
    with GestaltGraphStore.open(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        story = replace(story, store=store)
        assert _inspect(story, early, reads) == first
        _withdraw(story, late, denial)
        assert _inspect(story, story.pin(known=WITHDRAWN), reads)[1].status == "supported"
        _merge(story, known=WITHDRAWN)
        merged = story.pin(known=DECISION)
        result = _conclusions(story, merged)
        assert result.complete and result.equality.classes
        (decision,) = _decisions(story, merged).values()
        _unmerge(story, merged, target=_target(decision))
        assert not _conclusions(story, story.pin(known=UNMERGE)).equality.classes
        assert _inspect(story, late, reads) == both
        assert _inspect(story, early, reads) == first
