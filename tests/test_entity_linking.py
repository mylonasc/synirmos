"""Tests for the pluggable EntityLinker port, concrete linkers, and apply helper."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from synirmos.core.context import ExposureSet
from synirmos.core.contracts import ArtifactSpec, SourceKey, json_fingerprint
from synirmos.core.documents import ContentReference, DocumentRevision, SourceSpan, TextDocument
from synirmos.core.extraction import (
    EntityCandidate,
    EvidenceSpan,
    ExtractionCandidates,
    ExtractionLimits,
    ExtractionOperation,
    ExtractionProfile,
    ExtractionSubject,
    RelationCandidate,
)
from synirmos.core.graph import (
    ApprovalStatus,
    EntityRecord,
    Properties,
    ScopeGrant,
    ScopeRequest,
    SnapshotPin,
    Visibility,
)
from synirmos.core.linking import (
    LinkingContext,
    LinkingPolicy,
    LinkProposal,
    LinkStatus,
)
from synirmos.core.ports.linking import EntityLinker
from synirmos.core.supports import ReviewedSameAs
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.integrations.llm_providers.base import (
    ChatModelConfig,
    EmbeddingModelConfig,
    LLMProvider,
    ProviderConfig,
)
from synirmos.resolution import (
    CompositeEntityLinker,
    ExactNameEntityLinker,
    FuzzyNameEntityLinker,
    LLMDisambiguatingEntityLinker,
    apply_link_proposals,
    canonical_representatives,
)
from synirmos.storage.mappings.equality import REVIEWED_LABEL

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
TIMING = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)


def _visibility(source: str = "resolution:canonical") -> Visibility:
    return Visibility(
        source_instance=source,
        collection_ids=(f"{source}:col",),
        approval=ApprovalStatus.APPROVED,
        timing=TIMING,
    )


def _known_entity(
    entity_id: str,
    name: str,
    class_id: str = "onto:person",
    *,
    source: str = "resolution:canonical",
    aliases: tuple[str, ...] = (),
) -> EntityRecord:
    props: dict[str, object] = {"name": name, "class_id": class_id}
    if aliases:
        props["aliases"] = list(aliases)
    return EntityRecord(
        entity_id=entity_id,
        version_id=f"ver:{entity_id}",
        labels=(class_id,),
        visibility=_visibility(source),
        properties=Properties(props),
    )


def _same_as(decision_id: str, left_id: str, right_id: str) -> EntityRecord:
    payload = ReviewedSameAs(
        left_id=left_id,
        right_id=right_id,
        decision_id=decision_id,
        actor_id="reviewer",
        rationale="Verified same individual",
        decided_at=NOW,
    ).model_dump(mode="json")
    return EntityRecord(
        entity_id=f"reviewed-equality:{decision_id}",
        version_id=f"ver:{decision_id}",
        labels=(REVIEWED_LABEL,),
        visibility=_visibility("resolution:reviewed-identity"),
        properties=Properties({"decision": payload}),
    )


def _candidates_for(
    text: str,
    mentions: list[tuple[str, str, str, str]],
    *,
    relations: list[tuple[str, str, str, str, str]] = (),
    source: str = "documents:test",
    extra_sources: tuple[str, ...] = ("resolution:canonical", "resolution:reviewed-identity"),
) -> tuple[ExtractionCandidates, bytes]:
    data = text.encode("utf-8")
    revision = DocumentRevision(
        document=TextDocument(key=SourceKey(source_instance=source, native_key="doc:1")),
        content=ContentReference.from_bytes(data),
        timing=TIMING,
        media_type="text/plain",
        encoding="utf-8",
    )
    span = SourceSpan(
        revision_id=revision.revision_id,
        content=revision.content,
        start=0,
        end=len(data),
    )
    subject = ExtractionSubject(
        revision=revision,
        span=span,
        text=text,
        visibility=_visibility(source),
    )
    point = ReadPoint(valid_time=NOW, info_horizon=NOW)
    pin = SnapshotPin(
        database_id="test:db",
        snapshot_id="snap:1",
        provenance_fingerprint=json_fingerprint("p"),
        graph_profile_fingerprint=json_fingerprint("g"),
        point=point,
        ontology_release="release:v1",
    )
    all_sources = (source, *extra_sources)
    scope = ScopeGrant(
        principal_id="reviewer",
        authorization_fingerprint=json_fingerprint("auth"),
        snapshot=pin,
        collection_ids=tuple(f"{s}:col" for s in all_sources),
        source_instances=all_sources,
    ).restrict(ScopeRequest(point=point))

    def spec(label: str) -> ArtifactSpec:
        return ArtifactSpec(
            implementation=f"test:{label}",
            implementation_version="1",
            config_fingerprint=json_fingerprint(label),
        )

    profile = ExtractionProfile(
        task=spec("task"),
        model=spec("model"),
        prompt=spec("prompt"),
        tools=spec("tools"),
        schema_fingerprint=json_fingerprint("schema"),
        ontology_release="release:v1",
        limits=ExtractionLimits(),
    )
    operation = ExtractionOperation(
        subject=subject,
        profile=profile,
        exposure=ExposureSet(scope=scope, contexts=()),
    )

    def ev_for(quote: str) -> tuple[EvidenceSpan, ...]:
        start = data.index(quote.encode("utf-8"))
        end = start + len(quote.encode("utf-8"))
        return (
            EvidenceSpan(
                span=SourceSpan(
                    revision_id=revision.revision_id,
                    content=revision.content,
                    start=start,
                    end=end,
                ),
                quote=quote,
            ),
        )

    entities = tuple(
        EntityCandidate(
            operation_id=operation.operation_id,
            local_key=key,
            name=name,
            class_id=class_id,
            evidence=ev_for(quote),
        )
        for key, name, class_id, quote in mentions
    )
    rels = tuple(
        RelationCandidate(
            operation_id=operation.operation_id,
            local_key=key,
            subject_key=src,
            predicate_id=pred,
            object_key=tgt,
            evidence=ev_for(quote),
        )
        for key, src, pred, tgt, quote in relations
    )
    return (
        ExtractionCandidates(
            operation=operation,
            run_id="run:extract-1",
            entities=entities,
            relations=rels,
        ),
        data,
    )


def test_linking_contracts_and_protocol_conformance():
    assert isinstance(ExactNameEntityLinker(), EntityLinker)
    assert isinstance(FuzzyNameEntityLinker(), EntityLinker)
    assert isinstance(CompositeEntityLinker((ExactNameEntityLinker(),)), EntityLinker)

    with pytest.raises(ValueError, match="needs a target"):
        LinkProposal(
            local_key="e0",
            mention_name="Ada",
            class_id="onto:person",
            status=LinkStatus.LINKED,
            target_entity_id=None,
            strategy="exact_name",
        )
    with pytest.raises(ValueError, match="must not set target_entity_id"):
        LinkProposal(
            local_key="e0",
            mention_name="Ada",
            class_id="onto:person",
            status=LinkStatus.NEW,
            target_entity_id="entity:1",
            strategy="exact_name",
        )
    with pytest.raises(ValueError, match="min_candidate_score"):
        LinkingPolicy(min_candidate_score=0.95, auto_link_threshold=0.80)


def test_exact_name_linker_matches_class_discourse_and_reviewed_same_as():
    candidates, _ = _candidates_for(
        "Ada Vale met A. Vale at North Observatory.",
        [
            ("e0", "Ada Vale", "onto:person", "Ada Vale"),
            ("e1", "North Observatory", "onto:organization", "North Observatory"),
            ("e2", "A. Vale", "onto:researcher", "A. Vale"),
        ],
    )
    ada_1 = _known_entity("entity:ada-1", "Ada Vale", "onto:person")
    ada_alias = _known_entity("entity:ada-2", "A. Vale", "onto:person")
    org = _known_entity("entity:obs", "North Observatory", "onto:organization")
    merge = _same_as("d1", "entity:ada-1", "entity:ada-2")

    rep_map, members = canonical_representatives((ada_1, ada_alias, org), (merge,))
    assert rep_map == {"entity:ada-2": "entity:ada-1"}
    assert members["entity:ada-1"] == ("entity:ada-1", "entity:ada-2")

    ctx = LinkingContext(
        candidates=candidates,
        known_entities=(ada_1, ada_alias, org),
        identity_decisions=(merge,),
        class_ancestors={"onto:researcher": ("onto:person",)},
        same_document_entity_ids=("entity:ada-1",),
    )
    report = ExactNameEntityLinker().link(ctx, run_id="link:1")
    assert report.linked_count == 3
    assert report.ambiguous_count == 0
    assert report.new_count == 0
    assert report.equivalence_classes == {"entity:ada-2": "entity:ada-1"}

    p0 = report.proposal_for("e0")
    assert p0 is not None and p0.status == LinkStatus.LINKED
    assert p0.target_entity_id == "entity:ada-1"
    assert p0.confidence == 1.0  # 0.95 + 0.05 same_document_boost

    p1 = report.proposal_for("e1")
    assert p1 is not None and p1.target_entity_id == "entity:obs"

    # "A. Vale" resolves through ReviewedSameAs + onto:researcher subclass of onto:person!
    p2 = report.proposal_for("e2")
    assert p2 is not None and p2.status == LinkStatus.LINKED
    assert p2.target_entity_id == "entity:ada-1"


def test_exact_name_linker_marks_ambiguous_homonyms():
    candidates, _ = _candidates_for(
        "Ada Vale visited.",
        [("e0", "Ada Vale", "onto:person", "Ada Vale")],
    )
    ada_a = _known_entity("entity:ada-a", "Ada Vale", "onto:person")
    ada_b = _known_entity("entity:ada-b", "Ada Vale", "onto:person")
    ctx = LinkingContext(candidates=candidates, known_entities=(ada_a, ada_b))
    report = ExactNameEntityLinker().link(ctx, run_id="link:homonyms")
    p0 = report.proposal_for("e0")
    assert p0 is not None
    assert p0.status == LinkStatus.AMBIGUOUS
    assert p0.target_entity_id is None
    assert len(p0.candidates) == 2


def test_fuzzy_name_linker_handles_initials_and_respects_threshold():
    candidates, _ = _candidates_for(
        "A. Vale met Clara.",
        [
            ("e0", "A. Vale", "onto:person", "A. Vale"),
            ("e1", "Clara", "onto:person", "Clara"),
        ],
    )
    ada = _known_entity("entity:ada", "Ada Vale", "onto:person")

    # Under default policy (0.85 threshold), "A. Vale" links to "Ada Vale" (0.88).
    report_auto = FuzzyNameEntityLinker().link(
        LinkingContext(candidates=candidates, known_entities=(ada,)),
        run_id="link:fuzzy-auto",
    )
    assert report_auto.proposal_for("e0").status == LinkStatus.LINKED
    assert report_auto.proposal_for("e0").target_entity_id == "entity:ada"
    assert report_auto.proposal_for("e1").status == LinkStatus.NEW

    # Under stricter policy (0.90 threshold), "A. Vale" surfaces as AMBIGUOUS for review.
    report_review = FuzzyNameEntityLinker().link(
        LinkingContext(
            candidates=candidates,
            known_entities=(ada,),
            policy=LinkingPolicy(auto_link_threshold=0.90),
        ),
        run_id="link:fuzzy-review",
    )
    p0 = report_review.proposal_for("e0")
    assert p0.status == LinkStatus.AMBIGUOUS
    assert p0.candidates[0].entity_id == "entity:ada"


def test_composite_and_llm_disambiguator_only_calls_llm_for_ambiguous():
    candidates, _ = _candidates_for(
        "Ada Vale and A. Vale visited North Observatory.",
        [
            ("e0", "Ada Vale", "onto:person", "Ada Vale"),
            ("e1", "A. Vale", "onto:person", "A. Vale"),
        ],
    )
    ada_1 = _known_entity("entity:ada-1", "Ada Vale", "onto:person")
    ada_2 = _known_entity("entity:ada-2", "Alice Vale", "onto:person")

    seen_prompts: list[str] = []

    class DummyProviderConfig(ProviderConfig):
        provider: str = "dummy"

    class CountingFakeChat(GenericFakeChatModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            seen_prompts.append(str(messages[-1].content))
            return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)

    fake_chat = CountingFakeChat(
        messages=iter(
            [
                AIMessage(
                    content=json.dumps(
                        {
                            "choice": 1,
                            "confidence": 0.94,
                            "rationale": "A. Vale matches Ada Vale in this passage.",
                        }
                    )
                )
            ]
        )
    )

    class DummyProvider(LLMProvider[DummyProviderConfig]):
        provider_name = "dummy"
        config_type = DummyProviderConfig

        def _create_chat_model(self, config: ChatModelConfig):
            return fake_chat

        def _create_embedding_model(self, config: EmbeddingModelConfig):
            raise NotImplementedError

    llm_linker = LLMDisambiguatingEntityLinker.from_provider(
        DummyProvider(),
        "dummy-chat",
        request_timeout_seconds=10.0,
    )
    pipeline = CompositeEntityLinker((ExactNameEntityLinker(), FuzzyNameEntityLinker(), llm_linker))
    report = pipeline.link(
        LinkingContext(
            candidates=candidates,
            known_entities=(ada_1, ada_2),
            policy=LinkingPolicy(auto_link_threshold=0.90),
        ),
        run_id="link:composite",
    )

    # Exact match ("Ada Vale") resolved in stage 1; LLM was ONLY called once for "A. Vale"!
    assert len(seen_prompts) == 1
    assert "A. Vale" in seen_prompts[0]
    assert "entity:ada-1" not in seen_prompts[0]  # No raw opaque IDs in prompt menu
    assert report.proposal_for("e0").target_entity_id == "entity:ada-1"
    assert report.proposal_for("e0").strategy == "exact_name"
    assert report.proposal_for("e1").status == LinkStatus.LINKED
    assert report.proposal_for("e1").target_entity_id == "entity:ada-1"
    assert report.proposal_for("e1").strategy == "llm_disambiguator"


def test_llm_disambiguator_fails_closed_on_timeout():
    candidates, _ = _candidates_for(
        "A. Vale visited.",
        [("e0", "A. Vale", "onto:person", "A. Vale")],
    )
    ada_1 = _known_entity("entity:ada-1", "Ada Vale", "onto:person")
    ada_2 = _known_entity("entity:ada-2", "Alice Vale", "onto:person")

    class SlowChat(GenericFakeChatModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            time.sleep(0.2)
            return ChatResult(
                generations=[
                    ChatGeneration(message=AIMessage(content='{"choice": 1, "confidence": 0.99}'))
                ]
            )

    llm_linker = LLMDisambiguatingEntityLinker(
        SlowChat(messages=iter([AIMessage(content="{}")])),
        request_timeout_seconds=0.04,
    )
    report = llm_linker.link(
        LinkingContext(candidates=candidates, known_entities=(ada_1, ada_2)),
        run_id="link:timeout",
    )
    p0 = report.proposal_for("e0")
    assert p0.status == LinkStatus.AMBIGUOUS
    assert p0.target_entity_id is None
    assert "timed out" in p0.rationale


def test_apply_link_proposals_attaches_exposure_supports_overrides_and_fails_closed():
    candidates, _ = _candidates_for(
        "Ada Vale works at North Observatory.",
        [
            ("e0", "Ada Vale", "onto:person", "Ada Vale"),
            ("e1", "North Observatory", "onto:organization", "North Observatory"),
        ],
        relations=[("r0", "e0", "onto:works_for", "e1", "Ada Vale works at North Observatory.")],
    )
    ada = _known_entity("entity:ada", "Ada Vale", "onto:person")
    obs = _known_entity("entity:obs", "North Observatory", "onto:organization")

    report = ExactNameEntityLinker().link(
        LinkingContext(candidates=candidates, known_entities=(ada, obs)),
        run_id="link:apply",
    )
    applied = apply_link_proposals(candidates, report, known_entities=(ada, obs))
    assert {e.local_key: e.reuse_entity_id for e in applied.entities} == {
        "e0": "entity:ada",
        "e1": "entity:obs",
    }
    assert set(applied.operation.exposure.entity_ids) == {"entity:ada", "entity:obs"}
    assert applied.relations[0].operation_id == applied.operation.operation_id

    # Reviewer override can unlink e1 back to None while keeping e0 linked.
    unlinked = apply_link_proposals(
        applied,
        known_entities=(ada, obs),
        overrides={"e1": None},
    )
    assert {e.local_key: e.reuse_entity_id for e in unlinked.entities} == {
        "e0": "entity:ada",
        "e1": None,
    }

    # Fail closed on unknown entity key or unexposed target.
    with pytest.raises(ValueError, match="unknown entity keys"):
        apply_link_proposals(candidates, known_entities=(ada,), overrides={"missing": "entity:ada"})
    with pytest.raises(ValueError, match="unexposed entity"):
        apply_link_proposals(candidates, known_entities=(), overrides={"e0": "entity:missing"})
