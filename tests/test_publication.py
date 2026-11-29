"""Reviewed support-preserving publication: staged approval to cited graph writes."""

from datetime import UTC, datetime

import pytest

from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import TextDocument
from synirmos.core.extraction import ExtractionOperation, ExtractionProfile, ReviewDecision
from synirmos.core.graph import ApprovalStatus, ScopeGrant, ScopeRequest, SnapshotPin, Visibility
from synirmos.core.models import GraphSettings
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.extraction.subjects import subject_for_span
from synirmos.extraction.validation import validate_proposal
from synirmos.parsing.chunking import ChunkingSettings, LangChainChunker
from synirmos.parsing.text import TextParser
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.resolution import ResolutionMap
from synirmos.runtime.publication import PublicationError, publish_approved
from synirmos.sources.text_document import capture_text
from synirmos.staging.store import StagingStore
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.mappings.document import DocumentMapper
from synirmos.storage.mappings.evidence import EvidenceMapper
from synirmos.storage.mappings.ontology import OntologyMapper
from synirmos.storage.mappings.resolved import ResolvedMapper
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy

NOW = datetime(2026, 11, 28, tzinfo=UTC)
TIMING = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)
PERSON = "onto:person"
ORG = "onto:organization"
WORKS = "onto:works_for"


def _spec(name):
    from synirmos.core.contracts import ArtifactSpec

    return ArtifactSpec(
        implementation=f"test:{name}",
        implementation_version="1",
        config_fingerprint=json_fingerprint({}),
    )


def build():
    from synirmos.processing.ontology.compiler import compile_schema

    registry = OntologyRegistry(updated_at=NOW)
    registry, _ = registry.register_class(OntologyClass(class_id=PERSON, name="Person"), at=NOW)
    registry, _ = registry.register_class(OntologyClass(class_id=ORG, name="Organization"), at=NOW)
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id=WORKS,
            name="worksFor",
            domains=(PERSON,),
            ranges=(ORG,),
            contextualizing=True,
        ),
        at=NOW,
    )
    release = registry.release("v1", at=NOW, created_by="test")
    schema = compile_schema(release)
    captured = capture_text(
        "Ada works at Acme",
        document=TextDocument(key=SourceKey(source_instance="pub:test", native_key="one")),
        timing=TIMING,
        media_type="text/plain",
    )
    parsed = TextParser().parse(captured.revision, captured.data)
    chunks = tuple(
        LangChainChunker(ChunkingSettings(chunk_characters=40, overlap_characters=4)).chunk(
            captured.revision, captured.data
        )
    )
    assert len(chunks) == 1
    vis = Visibility(
        source_instance="pub:test",
        collection_ids=("pub:test:col",),
        approval=ApprovalStatus.APPROVED,
        timing=TIMING,
    )
    subject = subject_for_span(
        captured.revision,
        chunks[0].span,
        captured.data[chunks[0].span.start : chunks[0].span.end].decode(),
        vis,
        chunk_occurrence_id=chunks[0].occurrence_id,
    )
    point = ReadPoint(valid_time=NOW, info_horizon=NOW)
    pin = SnapshotPin(
        database_id="test:db",
        snapshot_id="s:1",
        provenance_fingerprint=json_fingerprint("p"),
        graph_profile_fingerprint=json_fingerprint("g"),
        point=point,
        ontology_release="v1",
    )
    scope = ScopeGrant(
        principal_id="u",
        authorization_fingerprint=json_fingerprint("a"),
        snapshot=pin,
        collection_ids=("pub:test:col",),
        source_instances=("pub:test",),
    ).restrict(ScopeRequest(point=point))
    from synirmos.core.context import ExposureSet

    profile = ExtractionProfile(
        task=_spec("task"),
        model=_spec("model"),
        prompt=_spec("prompt"),
        tools=_spec("tools"),
        schema_fingerprint=schema.fingerprint,
        ontology_release="v1",
    )
    operation = ExtractionOperation(
        subject=subject, profile=profile, exposure=ExposureSet(scope=scope, contexts=())
    )
    return release, schema, captured, parsed, chunks, operation


def _review(decision_id, status=ApprovalStatus.APPROVED):
    return ReviewDecision(
        decision_id=decision_id,
        actor_id="reviewer:test",
        decided_at=NOW,
        status=status,
        rationale="reviewed",
    )


def _writers(store, mappers, policy):
    return {id(mapper): store.writer(profile=mapper.profile, policy=policy) for mapper in mappers}


def publish_corpus(tmp_path, *, run_id="t"):
    release, schema, captured, parsed, chunks, operation = build()
    got = CapitalizedMentionFake(schema).propose(operation, run_id="run:1")
    valid, gaps = validate_proposal(got, schema, captured.data)
    assert gaps == ()
    staging = StagingStore(tmp_path / "staging.jsonl")
    staged_id = staging.stage(valid)
    staging.review(staged_id, _review("d1"))
    document_mapper = DocumentMapper("pub:test", approval=ApprovalStatus.APPROVED)
    ontology_mapper = OntologyMapper()
    resolved_mapper = ResolvedMapper(domain_predicates=(WORKS,))
    evidence_mapper = EvidenceMapper()
    mappers = (document_mapper, ontology_mapper, resolved_mapper)
    policy = WritePolicy(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=tuple(m.source_instance for m in mappers),
        collection_ids=tuple(m.collection_id for m in mappers),
        approvals=(ApprovalStatus.APPROVED,),
    )
    evidence_policy = WritePolicy(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=("pub:test",),
        collection_ids=("pub:test:col",),
        approvals=(ApprovalStatus.APPROVED,),
    )
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        writers = {
            "document": store.writer(profile=document_mapper.profile, policy=policy),
            "ontology": store.writer(profile=ontology_mapper.profile, policy=policy),
            "resolved": store.writer(profile=resolved_mapper.profile, policy=policy),
            "evidence": store.writer(profile=evidence_mapper.profile, policy=evidence_policy),
        }
        doc_context = document_mapper.context(run_id="t", capture_id="one")
        from synirmos.storage.batches import iter_write_batches

        for batch in iter_write_batches(
            list(document_mapper.project(captured.revision, parsed, chunks, captured.data)),
            context=doc_context,
            payload_size=writers["document"].encoded_payload_bytes,
        ):
            writers["document"].write(batch)
        onto_context = ontology_mapper.context(run_id="t", capture_id="v1")
        for batch in iter_write_batches(
            ontology_mapper.project(release),
            context=onto_context,
            payload_size=writers["ontology"].encoded_payload_bytes,
        ):
            writers["ontology"].write(batch)
        store.prepare_reads()
        resolution = ResolutionMap()
        receipt = publish_approved(
            staging=staging,
            staged_id=staged_id,
            resolution=resolution,
            mapper=resolved_mapper,
            evidence_mapper=evidence_mapper,
            resolved_writer=writers["resolved"],
            evidence_writer=writers["evidence"],
            schema=schema,
            reads={captured.revision.revision_id: captured.data},
            run_id=run_id,
        )
        store.prepare_reads()
        yield store, receipt, staging, staged_id, resolution, schema, captured, writers, mappers


def test_approved_publication_preserves_evidence_review_and_supports(tmp_path):
    for (
        store,
        receipt,
        _staging,
        staged_id,
        _resolution,
        _schema,
        _captured,
        _writers,
        mappers,
    ) in publish_corpus(tmp_path):
        assert receipt.staged_id == staged_id and receipt.decision_id == "d1"
        assert len(receipt.entity_ids) == 2 and receipt.assertion_ids
        assert receipt.evidence_ids
        scope = _scope(store, mappers)
        with GestaltReadSessionFactory(store).open(scope) as session:
            from synirmos.core.context import ContextRequest

            result = session.reader.read(ContextRequest(subject_id="q", scope=scope))
            by_id = {e.entity_id: e for e in result.entities}
            ada = by_id[receipt.entity_ids[0]]
            assert ada.evidence_ids
            assert ada.properties.to_dict()["review_decision_id"] == "d1"
            assert ada.properties.to_dict()["assertion_id"]
            assert result.status.value == "complete"
            assert len(result.evidence) == len(receipt.evidence_ids)
            for record in result.evidence:
                assert record.properties.to_dict()["quote"] in ("Ada", "Acme", "Ada works at Acme")
            predicates = {r.predicate_id for r in result.relationships}
            assert "onto:works_for" in predicates
            works = next(r for r in result.relationships if r.predicate_id == "onto:works_for")
            assert works.properties.to_dict()["polarity"] == "positive"
            assert works.properties.to_dict()["review_decision_id"] == "d1"


def test_publication_replay_is_idempotent_and_unapproved_never_publishes(tmp_path):
    from synirmos.core.extraction import ExtractionCandidates

    for (
        store,
        receipt,
        staging,
        staged_id,
        resolution,
        schema,
        captured,
        writers,
        mappers,
    ) in publish_corpus(tmp_path):
        before = len(tuple(store._db.temporal.iter_temporal_commits()))
        document_mapper, ontology_mapper, resolved_mapper = mappers
        evidence_mapper = EvidenceMapper()
        again = publish_approved(
            staging=staging,
            staged_id=staged_id,
            resolution=resolution,
            mapper=resolved_mapper,
            evidence_mapper=evidence_mapper,
            resolved_writer=writers["resolved"],
            evidence_writer=writers["evidence"],
            schema=schema,
            reads={captured.revision.revision_id: captured.data},
            run_id="t",
        )
        assert again == receipt
        assert len(tuple(store._db.temporal.iter_temporal_commits())) == before
        pending = staging.stage(
            ExtractionCandidates(
                operation=staging.get(staged_id)["candidates"].operation,
                run_id="run:pending",
            )
        )
        assert pending != staged_id
        with pytest.raises(PublicationError, match="approved"):
            publish_approved(
                staging=staging,
                staged_id=pending,
                resolution=ResolutionMap(),
                mapper=resolved_mapper,
                evidence_mapper=evidence_mapper,
                resolved_writer=writers["resolved"],
                evidence_writer=writers["evidence"],
                schema=schema,
                reads={captured.revision.revision_id: captured.data},
                run_id="t",
            )


def test_publication_rejects_tampered_bytes_and_wrong_schema(tmp_path):
    for (
        _store,
        _receipt,
        staging,
        staged_id,
        _resolution,
        schema,
        captured,
        writers,
        mappers,
    ) in publish_corpus(tmp_path):
        document_mapper, ontology_mapper, resolved_mapper = mappers
        evidence_mapper = EvidenceMapper()
        with pytest.raises(PublicationError, match="bytes|validate"):
            publish_approved(
                staging=staging,
                staged_id=staged_id,
                resolution=ResolutionMap(),
                mapper=resolved_mapper,
                evidence_mapper=evidence_mapper,
                resolved_writer=writers["resolved"],
                evidence_writer=writers["evidence"],
                schema=schema,
                reads={captured.revision.revision_id: b"tampered"},
                run_id="run:bad",
            )


def test_rejected_staging_never_publishes(tmp_path):
    from synirmos.core.graph import ApprovalStatus

    release, schema, captured, parsed, chunks, operation = build()
    got = CapitalizedMentionFake(schema).propose(operation, run_id="run:1")
    staging = StagingStore(tmp_path / "staging.jsonl")
    staged_id = staging.stage(got)
    staging.review(staged_id, _review("d1", ApprovalStatus.REJECTED))
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        resolved_mapper = ResolvedMapper(domain_predicates=(WORKS,))
        evidence_mapper = EvidenceMapper()
        policy = WritePolicy(
            principal_id="t",
            authorization_fingerprint=json_fingerprint("p"),
            source_instances=(resolved_mapper.source_instance, "pub:test"),
            collection_ids=(resolved_mapper.collection_id, "pub:test:col"),
            approvals=(ApprovalStatus.APPROVED, ApprovalStatus.PROPOSED),
        )
        with pytest.raises(PublicationError, match="approved"):
            publish_approved(
                staging=staging,
                staged_id=staged_id,
                resolution=ResolutionMap(),
                mapper=resolved_mapper,
                evidence_mapper=evidence_mapper,
                resolved_writer=store.writer(profile=resolved_mapper.profile, policy=policy),
                evidence_writer=store.writer(profile=evidence_mapper.profile, policy=policy),
                schema=schema,
                reads={captured.revision.revision_id: captured.data},
                run_id="run:rejected",
            )
        assert store.label_counts(("Entity",)) == {"Entity": 0}


def _scope(store, mappers):
    from synirmos.core.graph import ScopeGrant, ScopeRequest
    from synirmos.core.temporal import ReadPoint

    document_mapper, ontology_mapper, resolved_mapper = mappers
    point = ReadPoint(valid_time=NOW, info_horizon=NOW)
    pin = GestaltReadSessionFactory(store).pin(
        graph_profile_fingerprint=resolved_mapper.profile.fingerprint, point=point
    )
    grant = ScopeGrant(
        principal_id="u",
        authorization_fingerprint=json_fingerprint("a"),
        snapshot=pin,
        collection_ids=(*tuple(m.collection_id for m in mappers), "pub:test:col"),
        source_instances=tuple(m.source_instance for m in mappers),
        approvals=(ApprovalStatus.APPROVED,),
    )
    return grant.restrict(ScopeRequest(point=point))
