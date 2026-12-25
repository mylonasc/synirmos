"""Reviewed support-preserving publication: staged approval to cited graph writes."""

from datetime import UTC, datetime, timedelta

import pytest

from synirmos.core.attributes import DatatypeProperty
from synirmos.core.contracts import SourceKey, contract_id, json_fingerprint
from synirmos.core.documents import TextDocument
from synirmos.core.extraction import (
    ClaimPolarity,
    ExtractionOperation,
    ExtractionProfile,
    ReviewDecision,
)
from synirmos.core.graph import (
    ApprovalStatus,
    Properties,
    ScopeGrant,
    ScopeRequest,
    SnapshotPin,
    Visibility,
)
from synirmos.core.models import GraphSettings
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.extraction.subjects import subject_for_span
from synirmos.extraction.validation import validate_proposal
from synirmos.parsing.chunking import ChunkingSettings, LangChainChunker
from synirmos.parsing.text import TextParser
from synirmos.processing.ontology.models import (
    ClassKey,
    OntologyClass,
    OntologyProperty,
    PropertyEntailment,
    PropertyIdentity,
)
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.resolution import ResolutionMap
from synirmos.runtime.publication import PublicationError, publish_approved
from synirmos.sources.text_document import capture_text
from synirmos.staging.store import StagingStore
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.backends.gestaltdb_writes import WriteConflictError
from synirmos.storage.batches import iter_write_batches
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
PRIORITY = "onto:priority"
REPRESENTS = "onto:represents"
BADGE = "onto:badge"
BADGE_CLASS = "onto:badge_tag"


def _spec(name):
    from synirmos.core.contracts import ArtifactSpec

    return ArtifactSpec(
        implementation=f"test:{name}",
        implementation_version="1",
        config_fingerprint=json_fingerprint({}),
    )


def build(captured=None, *, with_inverse=False, with_attributes=False, with_identity=False):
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
            entailment=PropertyEntailment(inverse_of="onto:employs") if with_inverse else None,
        ),
        at=NOW,
    )
    if with_inverse:
        registry, _ = registry.register_property(
            OntologyProperty(property_id="onto:employs", name="Employs"), at=NOW
        )
    if with_attributes:
        registry, _ = registry.register_property(
            OntologyProperty(
                property_id=PRIORITY,
                name="Priority",
                domains=(PERSON,),
                datatype=DatatypeProperty(kind="integer", relation_predicates=(WORKS,)),
            ),
            at=NOW,
        )
    if with_identity:
        registry, _ = registry.register_class(
            OntologyClass(class_id=BADGE_CLASS, name="Badge Tag"), at=NOW
        )
        registry, _ = registry.register_property(
            OntologyProperty(
                property_id=REPRESENTS,
                name="represents",
                domains=(PERSON,),
                ranges=(ORG,),
                identity=PropertyIdentity(inverse_functional=True),
            ),
            at=NOW,
        )
        registry, _ = registry.register_property(
            OntologyProperty(
                property_id=BADGE, name="badge", domains=(PERSON,), ranges=(BADGE_CLASS,)
            ),
            at=NOW,
        )
        registry = registry.model_copy(
            update={
                "version": registry.version + 1,
                "classes": tuple(
                    item.model_copy(update={"keys": (ClassKey(properties=(BADGE,)),)})
                    if item.class_id == PERSON
                    else item
                    for item in registry.classes
                ),
            }
        )
    release = registry.release("v1", at=NOW, created_by="test")
    schema = compile_schema(release)
    captured = captured or capture_text(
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


def publish_corpus(
    tmp_path,
    *,
    run_id="t",
    captured=None,
    valid_interval=None,
    review_at=NOW,
    with_inverse=False,
    with_claim_fields=False,
    with_identity=False,
):
    release, schema, captured, parsed, chunks, operation = build(
        captured,
        with_inverse=with_inverse,
        with_attributes=with_claim_fields,
        with_identity=with_identity,
    )
    got = CapitalizedMentionFake(schema).propose(operation, run_id="run:1")
    if with_claim_fields:
        got = got.model_copy(
            update={
                "entities": tuple(
                    e.model_copy(update={"attributes": Properties({PRIORITY: 2})})
                    if e.class_id == PERSON
                    else e
                    for e in got.entities
                ),
                "relations": tuple(
                    r.model_copy(
                        update={
                            "attributes": Properties({PRIORITY: 7}),
                            "epistemic_world": "alice:belief",
                            "holder_agent_id": "alice",
                            "polarity": ClaimPolarity.NEGATIVE,
                        }
                    )
                    for r in got.relations
                ),
            }
        )
    if valid_interval is not None:
        got = got.model_copy(
            update={
                "entities": tuple(
                    e.model_copy(update={"valid_interval": valid_interval}) for e in got.entities
                ),
                "relations": tuple(
                    r.model_copy(update={"valid_interval": valid_interval}) for r in got.relations
                ),
            }
        )
    valid, gaps = validate_proposal(got, schema, captured.data)
    assert gaps == ()
    staging = StagingStore(tmp_path / "staging.jsonl")
    staged_id = staging.stage(valid)
    staging.review(staged_id, _review("d1").model_copy(update={"decided_at": review_at}))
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


def test_docstring_publication_quotes_address_original_python_bytes(tmp_path):
    from synirmos.core.context import ContextRequest
    from synirmos.core.contracts import SourceKey
    from synirmos.core.documents import TextDocument
    from synirmos.enrichment import parse_enriched
    from synirmos.parsing.python import enrich_python
    from synirmos.sources.text_document import capture_bytes

    blob = 'def π(): "Ada works at Acme"'.encode()
    captured_py = capture_bytes(
        blob,
        document=TextDocument(key=SourceKey(source_instance="pub:test", native_key="src/mod.py")),
        timing=TIMING,
    )
    enriched = parse_enriched(captured_py, enrich_python)
    (passage,) = enriched.passages
    doc = capture_bytes(
        passage.span.extract(blob),
        document=TextDocument(key=SourceKey(source_instance="pub:test", native_key="src/mod.py")),
        timing=TIMING,
    )
    start = passage.span.start
    for store, receipt, *_, mappers in publish_corpus(tmp_path, captured=doc):
        scope = _scope(store, mappers)
        with GestaltReadSessionFactory(store).open(scope) as session:
            result = session.reader.read(ContextRequest(subject_id="q", scope=scope))
        assert any(r.predicate_id == WORKS for r in result.relationships)
        assert {e.evidence_id for e in result.evidence} == set(receipt.evidence_ids)
        for record in result.evidence:
            span = record.span
            assert span.revision_id == doc.revision.revision_id
            assert (
                blob[start + span.start : start + span.end]
                == record.properties.to_dict()["quote"].encode()
            )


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


def test_flashback_claim_uses_event_source_review_and_commit_clocks(tmp_path):
    from synirmos.core.context import ContextRequest

    story_time = NOW - timedelta(days=20)
    interval = ValidInterval(start=story_time, end=story_time + timedelta(days=1))
    reviewed = NOW + timedelta(days=1)
    for store, _, staging, staged, _, _, captured, _, mappers in publish_corpus(
        tmp_path, valid_interval=interval, review_at=reviewed
    ):
        assert staging.get(staged)["candidates"].relations[0].valid_interval == interval

        def read(valid, known, *, through=None, skip_source=False, store=store, mappers=mappers):
            point = ReadPoint(valid_time=valid, info_horizon=known)
            scope = _scope(store, mappers, point=point, through_commit=through)
            if skip_source:
                scope = scope.model_copy(
                    update={"source_instances": (mappers[-1].source_instance,)}
                )
            with GestaltReadSessionFactory(store).open(scope) as session:
                return session.reader.read(ContextRequest(subject_id="flashback", scope=scope))

        assert not read(story_time, NOW - timedelta(seconds=1)).relationships
        assert not read(story_time, NOW).relationships  # source captured; review not yet issued
        assert not read(interval.end, reviewed).relationships  # half-open event interval
        assert not read(story_time, reviewed, through=0).relationships
        denied = read(story_time, reviewed, skip_source=True)
        assert not denied.relationships and not denied.evidence and denied.gaps
        first = read(story_time, reviewed)
        (fact,) = first.relationships
        assert fact.predicate_id == WORKS and fact.visibility.timing.valid == interval
        assert fact.visibility.timing.info_horizon == NOW
        assert fact.visibility.reviewed_at == reviewed
        evidence = next(item for item in first.evidence if item.evidence_id in fact.evidence_ids)
        assert evidence.visibility.timing.valid.start == NOW
        assert (
            evidence.span.extract(captured.data).decode() == evidence.properties.to_dict()["quote"]
        )
        assert (
            read(story_time, reviewed, through=first.request.scope.snapshot.commit_horizon) == first
        )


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


def _scope(store, mappers, *, point=None, through_commit=None, ontology_release=None):
    from synirmos.core.graph import ScopeGrant, ScopeRequest
    from synirmos.core.temporal import ReadPoint

    document_mapper, ontology_mapper, resolved_mapper = mappers
    point = point or ReadPoint(valid_time=NOW, info_horizon=NOW)
    pin = GestaltReadSessionFactory(store).pin(
        graph_profile_fingerprint=resolved_mapper.profile.fingerprint,
        point=point,
        through_commit=through_commit,
        ontology_release=ontology_release,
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


def _merge_operation(text, native_key, schema):
    """Single-chunk operation over its own capture; distinct qualified mentions."""
    from synirmos.core.context import ExposureSet

    captured = capture_text(
        text,
        document=TextDocument(key=SourceKey(source_instance="mrg:test", native_key=native_key)),
        timing=TIMING,
        media_type="text/plain",
    )
    chunks = tuple(
        LangChainChunker(ChunkingSettings(chunk_characters=80, overlap_characters=4)).chunk(
            captured.revision, captured.data
        )
    )
    assert len(chunks) == 1
    vis = Visibility(
        source_instance="mrg:test",
        collection_ids=("mrg:test:col",),
        approval=ApprovalStatus.APPROVED,
        timing=TIMING,
    )
    subject = subject_for_span(
        captured.revision,
        chunks[0].span,
        captured.data[chunks[0].span.start : chunks[0].span.end].decode(),
        vis,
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
        collection_ids=("mrg:test:col",),
        source_instances=("mrg:test",),
    ).restrict(ScopeRequest(point=point))
    operation = ExtractionOperation(
        subject=subject,
        profile=ExtractionProfile(
            task=_spec("task"),
            model=_spec("model"),
            prompt=_spec("prompt"),
            tools=_spec("tools"),
            schema_fingerprint=schema.fingerprint,
            ontology_release="v1",
        ),
        exposure=ExposureSet(scope=scope, contexts=()),
    )
    return captured, operation


def test_reviewed_merge_republishes_both_facts_onto_one_survivor(tmp_path):
    """Same-spelled mentions stay distinct until an approved merge redirects
    subsequent publication onto one survivor, with supports preserved."""
    from synirmos.core.context import ContextRequest

    release, schema, *_ = build()
    staging = StagingStore(tmp_path / "staging.jsonl")
    staged, reads = [], {}
    for text, native_key, decision in (
        ("Ada works at Acme.", "one", "d1"),
        ("Ada joins Beta.", "two", "d2"),
    ):
        captured, operation = _merge_operation(text, native_key, schema)
        valid, gaps = validate_proposal(
            CapitalizedMentionFake(schema).propose(operation, run_id="run:m"), schema, captured.data
        )
        assert gaps == ()
        staged_id = staging.stage(valid)
        staging.review(staged_id, _review(decision))
        staged.append(staged_id)
        reads[captured.revision.revision_id] = captured.data

    resolved_mapper = ResolvedMapper(domain_predicates=(WORKS,))
    evidence_mapper = EvidenceMapper()
    policy = WritePolicy(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=(resolved_mapper.source_instance,),
        collection_ids=(resolved_mapper.collection_id,),
        approvals=(ApprovalStatus.APPROVED,),
    )
    evidence_policy = WritePolicy(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=("mrg:test",),
        collection_ids=("mrg:test:col",),
        approvals=(ApprovalStatus.APPROVED,),
    )

    def publish_all(store, resolution_map):
        resolved_writer = store.writer(profile=resolved_mapper.profile, policy=policy)
        evidence_writer = store.writer(profile=evidence_mapper.profile, policy=evidence_policy)
        receipts = []
        for staged_id in staged:
            receipts.append(
                publish_approved(
                    staging=staging,
                    staged_id=staged_id,
                    resolution=resolution_map,
                    mapper=resolved_mapper,
                    evidence_mapper=evidence_mapper,
                    resolved_writer=resolved_writer,
                    evidence_writer=evidence_writer,
                    schema=schema,
                    reads=reads,
                    run_id="t",
                )
            )
        store.prepare_reads()
        return receipts

    def scoped_read(store):
        point = ReadPoint(valid_time=NOW, info_horizon=NOW)
        factory = GestaltReadSessionFactory(store)
        grant = ScopeGrant(
            principal_id="u",
            authorization_fingerprint=json_fingerprint("a"),
            snapshot=factory.pin(
                graph_profile_fingerprint=resolved_mapper.profile.fingerprint, point=point
            ),
            collection_ids=(resolved_mapper.collection_id, "mrg:test:col"),
            source_instances=(resolved_mapper.source_instance, "mrg:test"),
            approvals=(ApprovalStatus.APPROVED,),
        )
        scope = grant.restrict(ScopeRequest(point=point))
        with factory.open(scope) as session:
            return session.reader.read(ContextRequest(subject_id="q", scope=scope))

    store_a = GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "ga")), run_id="t", node_indexes=("prov_run_id",)
    )
    try:
        resolution = ResolutionMap()
        original = publish_all(store_a, resolution)
        assert store_a.label_counts(("Entity", "Evidence")) == {"Entity": 4, "Evidence": 6}
        collision = resolution.candidates(PERSON, "Ada")
        assert len(collision) == 2  # surfaced, never auto-merged

        with pytest.raises(ValueError, match="approved review"):
            resolution.merge(
                collision[0],
                collision[1],
                review=_review("d-no", ApprovalStatus.REJECTED),
            )
        survivor = resolution.merge(collision[0], collision[1], review=_review("d-merge"))
        merged_map = ResolutionMap.from_state(resolution.to_state())
        assert merged_map.candidates(PERSON, "Ada") == (survivor,)

        # No document layer or MENTIONS edges to catch a changed endpoint (#43).
        before = scoped_read(store_a).relationships
        assert [r.predicate_id for r in before] == [WORKS, WORKS]
        assert len({r.source_id for r in before}) == 2
        with pytest.raises(WriteConflictError, match="Retry key"):
            publish_all(store_a, merged_map)
        store_a.prepare_reads()
        assert set(scoped_read(store_a).relationships) == set(before)

        store_b = GestaltGraphStore.create(
            GraphSettings(path=str(tmp_path / "gb")), run_id="t", node_indexes=("prov_run_id",)
        )
        try:
            merged = publish_all(store_b, merged_map)
            assert [r.assertion_ids for r in merged] == [r.assertion_ids for r in original]
            assert store_b.label_counts(("Entity", "Evidence")) == {"Entity": 3, "Evidence": 6}
            publish_all(store_b, merged_map)  # idempotent replay of the same decisions
            assert store_b.label_counts(("Entity", "Evidence")) == {"Entity": 3, "Evidence": 6}

            result = scoped_read(store_b)
            names = {
                e.entity_id: e.properties.to_dict().get("name")
                for e in result.entities
                if e.labels == ("Entity",)
            }
            assert sorted(names.values()) == ["Acme", "Ada", "Beta"]
            facts = [r for r in result.relationships if r.predicate_id == WORKS]
            ada = next(entity_id for entity_id, name in names.items() if name == "Ada")
            assert len(facts) == 2 and all(r.source_id == ada for r in facts)
            assert {r.target_id for r in facts} == {
                entity_id for entity_id, name in names.items() if name in ("Acme", "Beta")
            }
            assert {evidence for r in facts for evidence in r.evidence_ids}  # supports kept
        finally:
            store_b.close()

        # the merge redirected *subsequent* publication only; store A history is intact
        result_a = scoped_read(store_a)
        adas_a = [
            entity.entity_id
            for entity in result_a.entities
            if entity.labels == ("Entity",) and entity.properties.to_dict().get("name") == "Ada"
        ]
        assert len(adas_a) == 2 and store_a.label_counts(("Entity",)) == {"Entity": 4}

        resolution.unmerge(collision[0], collision[1], review=_review("d-unmerge"))
        assert len(resolution.candidates(PERSON, "Ada")) == 2
        resolution.merge(collision[0], collision[1], review=_review("d-merge"))
        assert len(resolution.candidates(PERSON, "Ada")) == 1
    finally:
        store_a.close()


def _layered_operation(text, native_key, schema):
    """Single-chunk capture whose subject names its chunk, so publication mints
    MENTIONS edges as well as facts."""
    from synirmos.core.context import ExposureSet

    captured = capture_text(
        text,
        document=TextDocument(key=SourceKey(source_instance="mrg:test", native_key=native_key)),
        timing=TIMING,
        media_type="text/plain",
    )
    parsed = TextParser().parse(captured.revision, captured.data)
    chunks = tuple(
        LangChainChunker(ChunkingSettings(chunk_characters=80, overlap_characters=4)).chunk(
            captured.revision, captured.data
        )
    )
    assert len(chunks) == 1
    vis = Visibility(
        source_instance="mrg:test",
        collection_ids=("mrg:test:col",),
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
        collection_ids=("mrg:test:col",),
        source_instances=("mrg:test",),
    ).restrict(ScopeRequest(point=point))
    operation = ExtractionOperation(
        subject=subject,
        profile=ExtractionProfile(
            task=_spec("task"),
            model=_spec("model"),
            prompt=_spec("prompt"),
            tools=_spec("tools"),
            schema_fingerprint=schema.fingerprint,
            ontology_release="v1",
        ),
        exposure=ExposureSet(scope=scope, contexts=()),
    )
    return captured, parsed, chunks, operation


def _write(writer, items, context):
    for batch in iter_write_batches(
        list(items), context=context, payload_size=writer.encoded_payload_bytes
    ):
        writer.write(batch)


def test_merged_map_replay_into_same_store_is_refused_history_intact(tmp_path):
    """Once a store holds the unmerged endpoints, publication under a merged map
    is refused as a write conflict instead of silently rewriting committed
    history; the reviewed merge applies to a fresh publication pass."""
    from synirmos.core.context import ContextRequest, EvidenceRecord
    from synirmos.core.graph import Properties

    release, schema, *_ = build()
    staging = StagingStore(tmp_path / "staging.jsonl")
    staged, reads, layers_data = [], {}, []
    for text, native_key, decision in (
        ("Ada works at Acme.", "one", "d1"),
        ("Ada joins Beta.", "two", "d2"),
    ):
        captured, parsed, chunks, operation = _layered_operation(text, native_key, schema)
        valid, gaps = validate_proposal(
            CapitalizedMentionFake(schema).propose(operation, run_id="run:m"), schema, captured.data
        )
        assert gaps == ()
        staged_id = staging.stage(valid)
        staging.review(staged_id, _review(decision))
        staged.append(staged_id)
        reads[captured.revision.revision_id] = captured.data
        layers_data.append((captured, parsed, chunks))

    document_mapper = DocumentMapper("mrg:test", approval=ApprovalStatus.APPROVED)
    ontology_mapper = OntologyMapper()
    resolved_mapper = ResolvedMapper(domain_predicates=(WORKS,))
    evidence_mapper = EvidenceMapper()
    layered = (document_mapper, ontology_mapper, resolved_mapper)
    policy = WritePolicy(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=tuple(m.source_instance for m in layered),
        collection_ids=tuple(m.collection_id for m in layered),
        approvals=(ApprovalStatus.APPROVED,),
    )
    evidence_policy = WritePolicy(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=("mrg:test",),
        collection_ids=("mrg:test:col",),
        approvals=(ApprovalStatus.APPROVED,),
    )

    def publish(staged_id, resolution_map, resolved_writer, evidence_writer):
        publish_approved(
            staging=staging,
            staged_id=staged_id,
            resolution=resolution_map,
            mapper=resolved_mapper,
            evidence_mapper=evidence_mapper,
            resolved_writer=resolved_writer,
            evidence_writer=evidence_writer,
            schema=schema,
            reads=reads,
            run_id="t",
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
        chunk_citations, citations = {}, []
        for captured, _parsed, chunks in layers_data:
            for chunk in chunks:
                evidence_id = contract_id("evidence", "chunk-citation", chunk.occurrence_id)
                chunk_citations[chunk.occurrence_id] = (evidence_id,)
                citations.append(
                    evidence_mapper.project(
                        EvidenceRecord(
                            evidence_id=evidence_id,
                            version_id=contract_id("evidence-version", evidence_id),
                            visibility=Visibility(
                                source_instance="mrg:test",
                                collection_ids=("mrg:test:col",),
                                approval=ApprovalStatus.APPROVED,
                                timing=TIMING,
                            ),
                            properties=Properties(
                                {"quote": captured.data[chunk.span.start : chunk.span.end].decode()}
                            ),
                            span=chunk.span,
                        )
                    )
                )
        _write(
            writers["evidence"],
            citations,
            evidence_mapper.context(run_id="t", operation_id="chunks"),
        )
        for captured, parsed, chunks in layers_data:
            native_key = captured.revision.document.key.native_key
            _write(
                writers["document"],
                document_mapper.project(
                    captured.revision,
                    parsed,
                    chunks,
                    captured.data,
                    chunk_evidence_ids=chunk_citations,
                ),
                document_mapper.context(run_id="t", capture_id=native_key),
            )
        _write(
            writers["ontology"],
            ontology_mapper.project(release),
            ontology_mapper.context(run_id="t", capture_id="v1"),
        )
        store.prepare_reads()

        resolution = ResolutionMap()
        for staged_id in staged:
            publish(staged_id, resolution, writers["resolved"], writers["evidence"])
        store.prepare_reads()
        collision = resolution.candidates(PERSON, "Ada")
        assert len(collision) == 2
        resolution.merge(collision[0], collision[1], review=_review("d-merge"))
        merged_map = ResolutionMap.from_state(resolution.to_state())

        before = store.label_counts(("Entity", "Evidence"))
        refused = False
        for staged_id in staged:
            try:
                publish(staged_id, merged_map, writers["resolved"], writers["evidence"])
            except WriteConflictError as exc:
                assert "Retry key" in str(exc)
                refused = True
                break
        assert refused
        store.prepare_reads()
        assert store.label_counts(("Entity", "Evidence")) == before

        point = ReadPoint(valid_time=NOW, info_horizon=NOW)
        factory = GestaltReadSessionFactory(store)
        grant = ScopeGrant(
            principal_id="u",
            authorization_fingerprint=json_fingerprint("a"),
            snapshot=factory.pin(
                graph_profile_fingerprint=resolved_mapper.profile.fingerprint, point=point
            ),
            collection_ids=(*tuple(m.collection_id for m in layered), "mrg:test:col"),
            source_instances=(*tuple(m.source_instance for m in layered), "mrg:test"),
            approvals=(ApprovalStatus.APPROVED,),
        )
        scope = grant.restrict(ScopeRequest(point=point))
        with factory.open(scope) as session:
            result = session.reader.read(ContextRequest(subject_id="q", scope=scope))
        names = {
            entity.entity_id: entity.properties.to_dict().get("name")
            for entity in result.entities
            if entity.labels == ("Entity",)
        }
        assert sorted(name for name in names.values() if name == "Ada") == ["Ada", "Ada"]
        facts = sorted(
            (names[r.source_id], names[r.target_id])
            for r in result.relationships
            if r.predicate_id == WORKS
        )
        assert facts == [("Ada", "Acme"), ("Ada", "Beta")]
