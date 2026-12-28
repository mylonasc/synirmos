"""Policy-free end-to-end lifecycle: publish ontology, ingest, stage/review/apply, reason, retrieve.

Offline demonstration of ``KnowledgeBase`` + ``kb.publish_ontology(...)`` +
``kb.staging(...)`` + ``kb.read_view(...)`` + ``kb.reasoning(...)``: no models,
no network, no write policies or authorization tokens.
"""

from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from synirmos import KnowledgeBase
from synirmos.core.documents import SourceSpan
from synirmos.core.extraction import (
    EntityCandidate,
    EvidenceSpan,
    ExtractionCandidates,
    ExtractionOperation,
    RelationCandidate,
    ReviewDecision,
)
from synirmos.core.graph import ApprovalStatus
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.processing.ontology.document import OntologyDocument
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty, PropertyEntailment
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.retrieval.retriever import retrieve
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider

AT = datetime(2026, 11, 30, tzinfo=UTC)
TEXT = "Ada holds the artifact."


class _DemoExtractor:
    """Offline deterministic Extractor grounding Ada -> holds -> artifact."""

    version = "1"

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
        subject = operation.subject

        def _ev(quote: str) -> EvidenceSpan:
            idx = subject.text.index(quote)
            start = subject.span.start + len(subject.text[:idx].encode("utf-8"))
            end = start + len(quote.encode("utf-8"))
            return EvidenceSpan(
                span=SourceSpan(
                    revision_id=subject.span.revision_id,
                    content=subject.span.content,
                    start=start,
                    end=end,
                ),
                quote=quote,
            )

        return ExtractionCandidates(
            operation=operation,
            run_id=run_id,
            entities=(
                EntityCandidate(
                    operation_id=operation.operation_id,
                    local_key="ada",
                    name="Ada",
                    class_id="onto:person",
                    evidence=(_ev("Ada"),),
                ),
                EntityCandidate(
                    operation_id=operation.operation_id,
                    local_key="artifact",
                    name="the artifact",
                    class_id="onto:artifact",
                    evidence=(_ev("the artifact"),),
                ),
            ),
            relations=(
                RelationCandidate(
                    operation_id=operation.operation_id,
                    local_key="holds",
                    subject_key="ada",
                    predicate_id="onto:holds",
                    object_key="artifact",
                    evidence=(_ev(TEXT),),
                ),
            ),
        )


def seed(path: str | Path):
    """Publish a small ontology and ingest one approved document into a KnowledgeBase."""
    point = ReadPoint(valid_time=AT, info_horizon=AT)
    with KnowledgeBase.open(path, run_id="demo") as kb:
        registry = OntologyRegistry(updated_at=AT)
        for cls in (
            OntologyClass(class_id="onto:person", name="Person"),
            OntologyClass(class_id="onto:artifact", name="Artifact"),
        ):
            registry, _ = registry.register_class(cls, at=AT)
        for prop in (
            OntologyProperty(
                property_id="onto:holds",
                name="holds",
                domains=("onto:person",),
                ranges=("onto:artifact",),
                contextualizing=True,
                entailment=PropertyEntailment(inverse_of="onto:held_by"),
            ),
            OntologyProperty(
                property_id="onto:held_by",
                name="held by",
                domains=("onto:artifact",),
                ranges=("onto:person",),
                contextualizing=True,
            ),
        ):
            registry, _ = registry.register_property(prop, at=AT)
        export_dir = Path(path) / "export"
        ttl_path, manifest_path = OntologyDocument.from_registry(registry, version="v1").write(
            export_dir, "demo"
        )
        assert ttl_path.exists() and manifest_path.exists()
        loaded = OntologyDocument.read(export_dir, "demo")
        published = kb.publish_ontology(loaded, at=AT, created_by="demo")
        ingested = kb.ingest_document(
            "guide",
            "Guide",
            TEXT,
            source_instance="documents:demo",
            timing=RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT),
            approval=ApprovalStatus.APPROVED,
        )
    return published, point, ingested


def main(path: str | Path) -> dict:
    """Run publish -> ingest -> stage/review/apply -> retrieve & reason; return cited outcome."""
    published, point, ingested = seed(path)
    staging_path = Path(path) / "staging.jsonl"
    with KnowledgeBase.open(path, run_id="demo") as kb:
        selected = kb.select_ontology(
            valid_time=point.valid_time,
            info_horizon=point.info_horizon,
            activation_id=published.activation_id,
        )
        assert selected == published

        staging = kb.staging(staging_path, release=selected)
        with kb.read_view(
            valid_time=point.valid_time,
            info_horizon=point.info_horizon,
            ontology_release=selected.activation_id,
        ) as session:
            proposal = staging.propose(ingested, _DemoExtractor(), scope=session.scope)
        staged_id = staging.stage(proposal)
        decision = ReviewDecision(
            decision_id="demo:approve-1",
            actor_id="demo:reviewer",
            decided_at=AT,
            status=ApprovalStatus.APPROVED,
            rationale="Verified verbatim quote in guide.",
        )
        staging.apply(
            staged_id,
            decision=decision,
            reads={ingested.revision.revision_id: ingested.data},
        )

        with kb.read_view(
            valid_time=point.valid_time,
            info_horizon=point.info_horizon,
            ontology_release=selected.activation_id,
        ) as session:
            result = retrieve(
                "Ada holds",
                session.scope,
                reader=session.reader,
                ontology=GraphOntologyContextProvider(),
                include_inferred=True,
            )
            reasoned = kb.reasoning(
                session, frozen_reads={ingested.revision.revision_id: ingested.data}
            ).evaluate()

    assert result["status"] == "complete" and not result["uncited_record_ids"]
    expected_ev_id = ingested.chunk_evidence_ids[ingested.chunks[0].occurrence_id][0]
    chunk_citation = next(c for c in result["citations"] if c["evidence_id"] == expected_ev_id)
    inferred_predicates = sorted({item.fact.predicate for item in reasoned.inferred})
    return {
        "release_fingerprint": published.release.fingerprint,
        "chunk_ids": result["chunk_ids"],
        "quote": chunk_citation["quote"],
        "evidence_id": chunk_citation["evidence_id"],
        "staged_entities": len(proposal.candidates.entities),
        "staged_relations": len(proposal.candidates.relations),
        "inferred_predicates": inferred_predicates,
    }


if __name__ == "__main__":
    with TemporaryDirectory(prefix="synirmos-simplified-lifecycle-") as tmp:
        outcome = main(tmp)
    for key, value in outcome.items():
        print(f"{key}: {value}")
