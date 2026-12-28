"""End-to-end KnowledgeBase lifecycle, staging, ontology induction, and reasoning tests."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from synirmos import KnowledgeBase, Ontology
from synirmos.core.context import ContextRequest
from synirmos.core.contracts import ArtifactSpec, json_fingerprint
from synirmos.core.documents import ChunkContent, ChunkOccurrence, ContentReference, SourceSpan
from synirmos.core.extraction import (
    EntityCandidate,
    EvidenceSpan,
    ExtractionCandidates,
    ExtractionOperation,
    RelationCandidate,
    ReviewDecision,
)
from synirmos.core.graph import ApprovalStatus, ApprovedVersionReview
from synirmos.core.parsing import ParsedDocument, TextSection
from synirmos.core.reasoning import (
    EqualityPolicy,
    HornRule,
    RuleAtom,
    RulePack,
    RuleVariable,
    WorldAccessibility,
)
from synirmos.core.supports import (
    PublishedEqualityRef,
    PublishedSupportRef,
    ReviewedEqualityMerge,
    ReviewedEqualityUnmerge,
    ReviewedSupportChange,
)
from synirmos.core.synthesis import (
    PublishedSynthesisRef,
    SynthesisClaim,
    SynthesisDecision,
    SynthesisRetraction,
    SynthesisSpan,
)
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.parsing.text import decode_utf8
from synirmos.processing.ontology.document import OntologyDocument
from synirmos.processing.ontology.induction import CorpusPassage
from synirmos.processing.ontology.induction_review import InductionReview, TermDecision
from synirmos.processing.ontology.models import (
    OntologyClass,
    OntologyProperty,
    PropertyEntailment,
)
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.retrieval.retriever import retrieve
from synirmos.runtime.publication import PublicationError
from synirmos.staging import KnowledgeStaging, PublishedRelease, ValidatedProposal
from synirmos.storage.document_ingest import IngestedDocument
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider

NOW = datetime(2026, 12, 1, tzinfo=UTC)
TIMING = RevisionTiming(
    valid=ValidInterval(start=NOW - timedelta(days=1)), observed_at=NOW, info_horizon=NOW
)


class StaffNotesParser:
    """Line-per-section custom parser preserving UTF-8 + CRLF byte offsets."""

    def __init__(self, *, tag: str = "v1") -> None:
        self.tag = tag

    def parse(self, revision, data):
        decoded = decode_utf8(revision, data, max_bytes=256 * 1024)
        sections = []
        offset = 0
        for line in decoded.text.splitlines(keepends=True):
            body = line.rstrip("\r\n")
            if body.strip():
                sections.append(
                    TextSection(
                        ordinal=len(sections), span=decoded.span(offset, offset + len(body))
                    )
                )
            offset += len(line)
        return ParsedDocument(
            revision_id=revision.revision_id,
            content=revision.content,
            parser=ArtifactSpec(
                implementation="test:staff-notes",
                implementation_version=self.tag,
                config_fingerprint=json_fingerprint({"tag": self.tag, "mode": "line-sections"}),
            ),
            text=decoded.text,
            text_span=decoded.span(0, len(decoded.text)),
            sections=tuple(sections),
        )


class LineChunker:
    """Deterministic custom chunker emitting one chunk per non-empty line."""

    def chunk(self, revision, data):
        decoded = decode_utf8(revision, data, max_bytes=256 * 1024)
        spec = ArtifactSpec(
            implementation="test:line-chunker",
            implementation_version="1",
            config_fingerprint=json_fingerprint({"mode": "lines"}),
        )
        offset = 0
        for line in decoded.text.splitlines(keepends=True):
            body = line.rstrip("\r\n")
            if body.strip():
                span = decoded.span(offset, offset + len(body))
                raw = span.extract(data)
                content = ChunkContent(content=ContentReference.from_bytes(raw), chunker=spec)
                yield ChunkOccurrence(chunk=content, span=span)
            offset += len(line)


class MinimalCustomExtractor:
    """Minimal Extractor implementer with no *_spec attributes."""

    version = "2"

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
        subject = operation.subject
        idx = subject.text.find("Ada works for Harbor")
        if idx < 0:
            return ExtractionCandidates(operation=operation, run_id=run_id)
        prefix = len(subject.text[:idx].encode("utf-8"))
        base = subject.span.start + prefix

        def make_span(start: int, length: int, quote: str) -> EvidenceSpan:
            return EvidenceSpan(
                span=SourceSpan(
                    revision_id=subject.span.revision_id,
                    content=subject.span.content,
                    start=start,
                    end=start + length,
                ),
                quote=quote,
            )

        return ExtractionCandidates(
            operation=operation,
            run_id=run_id,
            entities=(
                EntityCandidate(
                    operation_id=operation.operation_id,
                    local_key="e0",
                    name="Ada",
                    class_id="onto:person",
                    evidence=(make_span(base, len(b"Ada"), "Ada"),),
                ),
                EntityCandidate(
                    operation_id=operation.operation_id,
                    local_key="e1",
                    name="Harbor",
                    class_id="onto:organization",
                    evidence=(make_span(base + len(b"Ada works for "), len(b"Harbor"), "Harbor"),),
                ),
            ),
            relations=(
                RelationCandidate(
                    operation_id=operation.operation_id,
                    local_key="r0",
                    subject_key="e0",
                    predicate_id="onto:works_for",
                    object_key="e1",
                    evidence=(
                        make_span(base, len(b"Ada works for Harbor"), "Ada works for Harbor"),
                    ),
                ),
            ),
        )


def _registry(at: datetime = NOW) -> OntologyRegistry:
    reg = OntologyRegistry(updated_at=at)
    reg, _ = reg.register_class(OntologyClass(class_id="onto:person", name="Person"), at=at)
    reg, _ = reg.register_class(
        OntologyClass(class_id="onto:organization", name="Organization"), at=at
    )
    reg, _ = reg.register_property(
        OntologyProperty(
            property_id="onto:works_for",
            name="works for",
            domains=("onto:person",),
            ranges=("onto:organization",),
            contextualizing=True,
        ),
        at=at,
    )
    reg, _ = reg.register_property(
        OntologyProperty(
            property_id="onto:employs",
            name="employs",
            domains=("onto:organization",),
            ranges=("onto:person",),
            contextualizing=True,
            entailment=PropertyEntailment(inverse_of="onto:works_for"),
        ),
        at=at,
    )
    return reg


def _decision(
    decision_id: str,
    status: ApprovalStatus = ApprovalStatus.APPROVED,
    at: datetime = NOW,
) -> ReviewDecision:
    return ReviewDecision(
        decision_id=decision_id,
        actor_id="reviewer:one",
        decided_at=at,
        status=status,
        rationale="verified against source text",
    )


def test_custom_parser_staging_review_apply_and_reasoning_on_knowledge_base(tmp_path):
    """End-to-end policy-free workflow: publish ontology, custom parser, stage, apply, reason."""
    body = "Note — café\r\nAda works for Harbor\r\n"
    with KnowledgeBase.open(tmp_path / "kb", run_id="demo") as kb:
        published = kb.publish_ontology(
            OntologyDocument.from_registry(_registry(), version="v1"), at=NOW
        )
        assert isinstance(published, PublishedRelease)
        assert kb.select_ontology(as_of=NOW).activation_id == published.activation_id

        doc = kb.ingest_document(
            "staff-note",
            "Staff Note",
            body,
            timing=TIMING,
            parser=StaffNotesParser(),
            chunker=LineChunker(),
            media_type="text/plain",
        )
        assert isinstance(doc, IngestedDocument)
        assert len(doc.chunks) == 2

        staging = kb.staging(tmp_path / "staging.jsonl", release=published)
        assert isinstance(staging, KnowledgeStaging)

        with kb.read_view(as_of=NOW, ontology_release=published.activation_id) as before:
            proposal = staging.propose(
                doc, MinimalCustomExtractor(), scope=before.scope, target=doc.chunks[1]
            )
            assert isinstance(proposal, ValidatedProposal) and not proposal.gaps
            staged_id = staging.stage(proposal)
            rows, _ = staging.list()
            assert len(rows) == 1 and staging.get(staged_id)["staged_id"] == staged_id
            # Unpublished proposals cannot be committed and do not appear in graph reads.
            with pytest.raises(PublicationError, match="approved"):
                staging.apply(staged_id)
            empty = retrieve(
                "Ada", before.scope, reader=before.reader, ontology=GraphOntologyContextProvider()
            )
            assert not empty["traversed"]

        receipt = staging.apply(staged_id, decision=_decision("rev:1"))
        assert receipt.decision_id == "rev:1" and len(receipt.entity_ids) == 2

        # Apply a RulePack + WorldAccessibility and run bounded point reasoning via KnowledgeBase.
        x, y = RuleVariable(variable="x"), RuleVariable(variable="y")
        pack = RulePack(
            version="v1",
            ontology_activation=published.activation_id,
            created_at=NOW,
            rules=(
                HornRule(
                    rule_id="affiliated",
                    head=RuleAtom(subject=x, predicate="inferred:affiliated", object=y),
                    body=(RuleAtom(subject=x, predicate="onto:works_for", object=y),),
                ),
            ),
        )
        pack_id = kb.publish_rule_pack(pack)
        access = WorldAccessibility(
            from_world="world", to_world="ada:belief", agent="ada", kind="belief"
        )
        assert kb.publish_world_accessibility(access, timing=TIMING)

        with kb.read_view(
            as_of=NOW, ontology_release=published.activation_id, rule_pack_id=pack_id
        ) as session:
            found = retrieve(
                "Ada", session.scope, reader=session.reader, ontology=GraphOntologyContextProvider()
            )
            assert found["status"] == "complete"
            assert any(pred == "onto:works_for" for _, pred, _ in found["traversed"])
            reasoning = kb.reasoning(session, frozen_reads={doc.revision.revision_id: doc.data})
            inferred_emp = reasoning.evaluate(predicate="onto:employs")
            assert inferred_emp.complete and len(inferred_emp.inferred) == 1
            inferred_aff = reasoning.evaluate(predicate="inferred:affiliated")
            assert inferred_aff.complete and len(inferred_aff.inferred) == 1

            # Support revision directly via KnowledgeBase.revise_support.
            graph_ctx = session.reader.read(ContextRequest(subject_id="all", scope=session.scope))
            edge = next(r for r in graph_ctx.relationships if r.predicate_id == "onto:works_for")
        change = ReviewedSupportChange(
            target=PublishedSupportRef.from_record(edge),
            review=ApprovedVersionReview(
                decision_id="rev:withdraw",
                actor_id="editor",
                rationale="superseded note",
                decided_at=NOW + timedelta(hours=1),
            ),
            valid=ValidInterval(start=NOW + timedelta(hours=1)),
        )
        kb.revise_support(
            change,
            ontology_release=published.activation_id,
            valid_time=NOW,
            info_horizon=NOW,
            frozen_reads={doc.revision.revision_id: doc.data},
        )
        with kb.read_view(
            as_of=NOW + timedelta(hours=2), ontology_release=published.activation_id
        ) as after_withdraw:
            after_ctx = after_withdraw.reader.read(
                ContextRequest(subject_id="after", scope=after_withdraw.scope)
            )
            assert not [r for r in after_ctx.relationships if r.predicate_id == "onto:works_for"]


def test_staged_ontology_induction_and_entity_merge_on_knowledge_base(tmp_path):
    """Stage and apply ontology induction + reversible entity merge directly on KnowledgeBase."""
    later = NOW + timedelta(days=1)
    with KnowledgeBase.open(tmp_path / "kb", run_id="induce") as kb:
        base = Ontology.from_dict(
            {
                "entities": {"Person": {"definition": "A person."}, "Organization": {}},
                "relations": {"works_for": {"domain": "Person", "range": "Organization"}},
            }
        )
        published = kb.publish_ontology(base, version="v1", at=NOW)
        doc = kb.ingest_document(
            "paper",
            "Paper",
            "Ada joined Harbor in 2024.",
            timing=TIMING,
            media_type="text/plain",
        )
        spec = ArtifactSpec(
            implementation="test:inducer",
            implementation_version="1",
            config_fingerprint=json_fingerprint("v1"),
        )

        def propose(_payload: str, _cap: int) -> bytes:
            return json.dumps(
                {
                    "proposals": [
                        {
                            "kind": "class",
                            "name": "Year",
                            "definition": "Calendar year.",
                            "citations": [{"passage": 0, "quote": "2024"}],
                        }
                    ]
                }
            ).encode("utf-8")

        sample = (CorpusPassage(doc.subject(), doc.data),)
        run, staged = kb.stage_ontology_induction(
            sample,
            at=NOW,
            ontology_release=published.activation_id,
            model=spec,
            prompt=spec,
            propose=propose,
        )
        assert run.abstention is None and staged is not None
        # Staged induction does not mutate the active ontology yet.
        assert "onto:year" not in {
            c.class_id for c in kb.select_ontology(as_of=NOW).release.classes
        }

        review = InductionReview(
            stage_fingerprint=staged.fingerprint,
            reviewer="curator",
            reviewed_at=later,
            decisions=(TermDecision(proposal=0, outcome="approve", rationale="Needed for dates"),),
        )
        reviewed = kb.apply_ontology_induction(
            staged,
            review,
            version="v2",
            at=later,
            audit_path=tmp_path / "induction-audit.json",
        )
        assert "onto:year" in {c.class_id for c in reviewed.release.classes}
        assert "onto:year" in {c.class_id for c in kb.select_ontology(as_of=later).release.classes}
        # Historical pin at NOW still sees v1 without onto:year.
        assert "onto:year" not in {
            c.class_id for c in kb.select_ontology(as_of=NOW).release.classes
        }

        # Stage two mentions and test reversible entity merge + unmerge on KnowledgeBase.
        staging = kb.staging(tmp_path / "kg-staging.jsonl", release=published)
        d1 = kb.ingest_document(
            "n1", "N1", "Ada works for Harbor.", timing=TIMING, media_type="text/plain"
        )
        d2 = kb.ingest_document(
            "n2", "N2", "Grace works for Harbor.", timing=TIMING, media_type="text/plain"
        )
        with kb.read_view(as_of=NOW, ontology_release=published.activation_id) as s:
            p1 = staging.propose(d1, CapitalizedMentionFake(staging.schema), scope=s.scope)
            p2 = staging.propose(d2, CapitalizedMentionFake(staging.schema), scope=s.scope)
        r1 = staging.apply(p1, decision=_decision("rev:a", at=NOW))
        r2 = staging.apply(p2, decision=_decision("rev:b", at=NOW))
        left_id, right_id = r1.entity_ids[0], r2.entity_ids[0]
        merge_at = NOW + timedelta(days=2)
        kb.merge_entities(
            ReviewedEqualityMerge(
                left_id=left_id,
                right_id=right_id,
                valid=ValidInterval(start=NOW),
                review=ApprovedVersionReview(
                    decision_id="merge:1",
                    actor_id="curator",
                    rationale="same person",
                    decided_at=merge_at,
                ),
            ),
            ontology_release=published.activation_id,
            valid_time=NOW,
            info_horizon=merge_at,
        )
        with kb.read_view(
            valid_time=NOW, info_horizon=merge_at, ontology_release=published.activation_id
        ) as merged_session:
            res = kb.reasoning(merged_session).evaluate(equality=EqualityPolicy())
            assert res.equality and res.equality.classes
            ctx = merged_session.reader.read(
                ContextRequest(subject_id="eq", scope=merged_session.scope)
            )
            eq_rec = next(e for e in ctx.entities if "ReviewedSameAs" in e.labels)
        unmerge_at = merge_at + timedelta(days=1)
        kb.unmerge_entities(
            ReviewedEqualityUnmerge(
                target=PublishedEqualityRef(
                    entity_id=eq_rec.entity_id, version_id=eq_rec.version_id
                ),
                valid=ValidInterval(start=NOW),
                review=ApprovedVersionReview(
                    decision_id="unmerge:1",
                    actor_id="curator",
                    rationale="distinct people",
                    decided_at=unmerge_at,
                ),
            ),
            ontology_release=published.activation_id,
            valid_time=NOW,
            info_horizon=unmerge_at,
        )
        with kb.read_view(
            valid_time=NOW, info_horizon=unmerge_at, ontology_release=published.activation_id
        ) as unmerged_session:
            res_after = kb.reasoning(unmerged_session).evaluate(equality=EqualityPolicy())
            assert not (res_after.equality and res_after.equality.classes)
            all_ctx = unmerged_session.reader.read(
                ContextRequest(subject_id="synth-prep", scope=unmerged_session.scope)
            )
            chunks_by_rev = {
                e.properties.to_dict().get("revision_id"): e
                for e in all_ctx.entities
                if "Chunk" in e.labels
            }
            ev_by_id = {ev.evidence_id: ev for ev in all_ctx.evidence}
            c1, c2 = chunks_by_rev[d1.revision.revision_id], chunks_by_rev[d2.revision.revision_id]
            ev1, ev2 = ev_by_id[c1.evidence_ids[0]], ev_by_id[c2.evidence_ids[0]]

        # Cross-passage synthesis & retraction directly on KnowledgeBase.
        synth_at = unmerge_at + timedelta(days=1)
        claim = SynthesisClaim(
            subject_id=left_id,
            predicate_id="onto:works_for",
            object_id=r1.entity_ids[1],
            valid=ValidInterval(start=NOW),
            rationale="two notes corroborate affiliation",
            spans=(
                SynthesisSpan(
                    chunk_occurrence_id=c1.entity_id,
                    evidence_id=ev1.evidence_id,
                    span=ev1.span,
                    quote=ev1.properties.to_dict()["quote"],
                ),
                SynthesisSpan(
                    chunk_occurrence_id=c2.entity_id,
                    evidence_id=ev2.evidence_id,
                    span=ev2.span,
                    quote=ev2.properties.to_dict()["quote"],
                ),
            ),
        )
        kb.record_synthesis(
            SynthesisDecision(
                claim=claim,
                review=ApprovedVersionReview(
                    decision_id="synth:1",
                    actor_id="curator",
                    rationale="corroborated across notes",
                    decided_at=synth_at,
                ),
            ),
            ontology_release=published.activation_id,
            revisions={d1.revision.revision_id: d1.data, d2.revision.revision_id: d2.data},
            valid_time=NOW,
            info_horizon=synth_at,
        )
        with kb.read_view(
            valid_time=NOW, info_horizon=synth_at, ontology_release=published.activation_id
        ) as synth_session:
            sctx = synth_session.reader.read(
                ContextRequest(subject_id="synth-check", scope=synth_session.scope)
            )
            synth_rec = next(e for e in sctx.entities if "ReviewedSynthesis" in e.labels)
        retract_at = synth_at + timedelta(days=1)
        kb.retract_synthesis(
            SynthesisRetraction(
                target=PublishedSynthesisRef(
                    entity_id=synth_rec.entity_id, version_id=synth_rec.version_id
                ),
                valid=ValidInterval(start=NOW),
                review=ApprovedVersionReview(
                    decision_id="synth:retract",
                    actor_id="curator",
                    rationale="superseded",
                    decided_at=retract_at,
                ),
            ),
            ontology_release=published.activation_id,
            valid_time=NOW,
            info_horizon=retract_at,
        )
        with kb.read_view(
            valid_time=NOW, info_horizon=retract_at, ontology_release=published.activation_id
        ) as after_retract:
            rctx = after_retract.reader.read(
                ContextRequest(subject_id="synth-retract", scope=after_retract.scope)
            )
            assert not [e for e in rctx.entities if "ReviewedSynthesis" in e.labels]
