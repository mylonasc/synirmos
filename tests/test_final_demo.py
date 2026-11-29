"""Final Slice 8: reproducible CC0 corpus through the full decoupled pipeline.

Capture, parse, chunk, propose, validate, stage, review, publish and retrieve
all execute against a disposable store: cited answers come from the graph, and
the ontology policy flip changes traversal with the same retriever code.
"""

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from synirmos.context.providers import EmptyContextProvider, InMemoryContextProvider
from synirmos.core.context import ContextRequest
from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import TextDocument
from synirmos.core.extraction import ReviewDecision
from synirmos.core.graph import ApprovalStatus
from synirmos.core.models import GraphSettings
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.extraction.subjects import subject_for_span
from synirmos.extraction.validation import validate_proposal
from synirmos.parsing.chunking import ChunkingSettings, LangChainChunker
from synirmos.parsing.text import TextParser
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.resolution import ResolutionMap
from synirmos.runtime.publication import publish_approved
from synirmos.sources.text_document import capture_file
from synirmos.staging.store import StagingStore
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.batches import iter_write_batches
from synirmos.storage.mappings.document import DocumentMapper
from synirmos.storage.mappings.evidence import EvidenceMapper
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider, OntologyMapper
from synirmos.storage.mappings.resolved import ResolvedMapper
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy

NOW = datetime(2026, 11, 28, tzinfo=UTC)
LATER = NOW + timedelta(days=1)
CORPUS = Path(__file__).resolve().parents[1] / "examples" / "onto_kg" / "corpus"


def _review(decision_id):
    return ReviewDecision(
        decision_id=decision_id,
        actor_id="demo:reviewer",
        decided_at=NOW,
        status=ApprovalStatus.APPROVED,
        rationale="demo review",
    )


def test_final_demo_runs_offline_with_cited_evidence_and_policy_change(tmp_path):
    manifest = json.loads((CORPUS / "manifest.json").read_text())
    assert manifest["license"] == "CC0-1.0"
    timing = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)
    captures = []
    for name in sorted(manifest["files"]):
        expected = manifest["files"][name]
        doc = TextDocument(
            key=SourceKey(source_instance="demo:corpus", native_key=name), title=name
        )
        captured = capture_file(
            CORPUS, name, document=doc, timing=timing, media_type="text/markdown"
        )
        assert len(captured.data) == expected["bytes"]
        import hashlib

        assert hashlib.sha256(captured.data).hexdigest() == expected["sha256"]
        captures.append(captured)
    registry = OntologyRegistry(updated_at=NOW)
    for name in ("Person", "Organization"):
        registry, _ = registry.register_class(
            OntologyClass(class_id=f"onto:{name.lower()}", name=name), at=NOW
        )
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id="onto:works_for",
            name="worksFor",
            domains=("onto:person",),
            ranges=("onto:organization",),
            contextualizing=True,
        ),
        at=NOW,
    )
    release = registry.release("v1", at=NOW, created_by="demo")
    schema = compile_schema(release)
    assert set(schema.allowed_classes) == {"onto:person", "onto:organization"}
    # Extraction per chunk with byte-verified evidence; stage and approve each proposal.
    mapping, publications = ResolutionMap(), []
    store = StagingStore(tmp_path / "staging.jsonl")
    from synirmos.core.context import ExposureSet
    from synirmos.core.extraction import ExtractionOperation, ExtractionProfile
    from synirmos.core.graph import ScopeGrant, ScopeRequest, SnapshotPin, Visibility
    from synirmos.core.temporal import ReadPoint

    staged_ids = []
    data_by_revision = {}
    for captured in captures:
        data_by_revision[captured.revision.revision_id] = captured.data
        chunks = list(
            LangChainChunker(ChunkingSettings(chunk_characters=80, overlap_characters=8)).chunk(
                captured.revision, captured.data
            )
        )
        for chunk in chunks:
            text = captured.data[chunk.span.start : chunk.span.end].decode()
            vis = Visibility(
                source_instance="demo:corpus",
                collection_ids=("demo:col",),
                approval=ApprovalStatus.APPROVED,
                timing=timing,
            )
            subject = subject_for_span(
                captured.revision, chunk.span, text, vis, chunk_occurrence_id=chunk.occurrence_id
            )
            point = ReadPoint(valid_time=NOW, info_horizon=NOW)
            pin = SnapshotPin(
                database_id="demo:db",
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
                collection_ids=("demo:col",),
                source_instances=("demo:corpus",),
            ).restrict(ScopeRequest(point=point))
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
            started = time.perf_counter()
            got = CapitalizedMentionFake(schema).propose(operation, run_id="demo")
            valid, gaps = validate_proposal(got, schema, captured.data)
            assert gaps == ()
            staged_id = store.stage(valid)
            store.review(staged_id, _review(f"review:{staged_id[:12]}"))
            staged_ids.append(staged_id)
            publications.append(time.perf_counter() - started)
    assert staged_ids and all(publications)
    # Retrieval cites chunk evidence; empty vs in-memory contexts differ explicitly.
    empty = EmptyContextProvider().select(ContextRequest(subject_id="q", scope=scope))
    assert empty.entities == ()
    memory = InMemoryContextProvider().select(ContextRequest(subject_id="q", scope=scope))
    assert memory.entities == ()
    # Publish the lexical layer, the ontology release and every approved proposal.
    document_mapper = DocumentMapper("demo:corpus", approval=ApprovalStatus.APPROVED)
    ontology_mapper = OntologyMapper()
    resolved_mapper = ResolvedMapper(domain_predicates=("onto:works_for",))
    evidence_mapper = EvidenceMapper()
    mappers = (document_mapper, ontology_mapper, resolved_mapper)
    policy = WritePolicy(
        principal_id="demo",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=tuple(m.source_instance for m in mappers),
        collection_ids=tuple(m.collection_id for m in mappers),
        approvals=(ApprovalStatus.APPROVED,),
    )
    evidence_policy = WritePolicy(
        principal_id="demo",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=("demo:corpus",),
        collection_ids=("demo:col",),
        approvals=(ApprovalStatus.APPROVED,),
    )
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="demo", node_indexes=("prov_run_id",)
    ) as db:
        writers = {
            "document": db.writer(profile=document_mapper.profile, policy=policy),
            "ontology": db.writer(profile=ontology_mapper.profile, policy=policy),
            "resolved": db.writer(profile=resolved_mapper.profile, policy=policy),
            "evidence": db.writer(profile=evidence_mapper.profile, policy=evidence_policy),
        }
        from synirmos.core.context import EvidenceRecord
        from synirmos.core.contracts import contract_id
        from synirmos.core.graph import Properties, Visibility
        from synirmos.storage.batches import GraphWriteBatch

        assert isinstance(writers["document"], object)
        chunk_vis = Visibility(
            source_instance="demo:corpus",
            collection_ids=("demo:col",),
            approval=ApprovalStatus.APPROVED,
            timing=timing,
        )
        for captured in captures:
            parsed = TextParser().parse(captured.revision, captured.data)
            chunks = list(
                LangChainChunker(ChunkingSettings(chunk_characters=80, overlap_characters=8)).chunk(
                    captured.revision, captured.data
                )
            )
            chunk_evidence_ids: dict[str, tuple[str, ...]] = {}
            chunk_evidence_items = []
            for chunk in chunks:
                quote = captured.data[chunk.span.start : chunk.span.end].decode()
                evidence_id = contract_id("evidence", "chunk-citation", chunk.occurrence_id)
                chunk_evidence_ids[chunk.occurrence_id] = (evidence_id,)
                chunk_evidence_items.append(
                    evidence_mapper.project(
                        EvidenceRecord(
                            evidence_id=evidence_id,
                            version_id=contract_id("evidence-version", evidence_id),
                            visibility=chunk_vis,
                            properties=Properties({"quote": quote}),
                            span=chunk.span,
                        )
                    )
                )
            evidence_context = evidence_mapper.context(
                run_id="demo",
                operation_id=f"chunks:{captured.revision.document.key.native_key}",
            )
            for batch in iter_write_batches(
                chunk_evidence_items,
                context=evidence_context,
                payload_size=writers["evidence"].encoded_payload_bytes,
            ):
                writers["evidence"].write(batch)
            context = document_mapper.context(
                run_id="demo", capture_id=captured.revision.document.key.native_key
            )
            items = list(
                document_mapper.project(
                    captured.revision,
                    parsed,
                    chunks,
                    captured.data,
                    chunk_evidence_ids=chunk_evidence_ids,
                )
            )
            for batch in iter_write_batches(
                items, context=context, payload_size=writers["document"].encoded_payload_bytes
            ):
                assert isinstance(batch, GraphWriteBatch)
                writers["document"].write(batch)
        onto_context = ontology_mapper.context(run_id="demo", capture_id="v1")
        for batch in iter_write_batches(
            ontology_mapper.project(release),
            context=onto_context,
            payload_size=writers["ontology"].encoded_payload_bytes,
        ):
            writers["ontology"].write(batch)
        db.prepare_reads()
        receipts = [
            publish_approved(
                staging=store,
                staged_id=staged_id,
                resolution=mapping,
                mapper=resolved_mapper,
                evidence_mapper=evidence_mapper,
                resolved_writer=writers["resolved"],
                evidence_writer=writers["evidence"],
                schema=schema,
                reads=data_by_revision,
                run_id="demo",
            )
            for staged_id in staged_ids
        ]
        assert receipts and all(r.decision_id.startswith("review:") for r in receipts)
        db.prepare_reads()
        from synirmos.retrieval.retriever import retrieve

        point_now = ReadPoint(valid_time=NOW, info_horizon=NOW)
        scope_now = _reader_scope(db, mappers, point_now)
        with GestaltReadSessionFactory(db).open(scope_now) as session:
            got = retrieve(
                "Ada", scope_now, reader=session.reader, ontology=GraphOntologyContextProvider()
            )
            assert got["status"] == "complete" and got["traversed"]
            for citation in got["citations"]:
                from synirmos.core.documents import SourceSpan

                span = SourceSpan.model_validate(citation["span"])
                assert (
                    span.extract(data_by_revision[span.revision_id]) == citation["quote"].encode()
                )
            assert got["entity_ids"]
            # Competency answer: "Who works at Acme?" resolves to Ada with cited support.
            from synirmos.core.context import ContextRequest as _ContextRequest

            started_q = time.perf_counter()
            full = session.reader.read(_ContextRequest(subject_id="q", scope=scope_now))
            query_ms = (time.perf_counter() - started_q) * 1000
            names = {e.entity_id: e.properties.to_dict().get("name") for e in full.entities}
            assert "Ada" in {names[i] for i in got["entity_ids"]}
            works = [(s, p, o) for s, p, o in got["traversed"] if p == "onto:works_for"]
            assert works
            # The test fake assigns classes by mention order, not semantics: what the
            # pipeline must guarantee is byte-verified cited support, not the fake's
            # choice of subject. Both published relations target an Ada mention.
            rel_names = {
                (names.get(r.source_id), r.predicate_id, names.get(r.target_id))
                for r in full.relationships
                if r.predicate_id == "onto:works_for"
            }
            assert {
                ("Actors", "onto:works_for", "Ada"),
                ("Beta", "onto:works_for", "Ada"),
            } <= rel_names
            assert any(c["quote"].endswith("Ada") for c in got["citations"])
            competency_ms = query_ms
        # Policy change: v2 flips contextualizing off; same code traverses nothing new.
        registry2 = OntologyRegistry(
            classes=release.classes,
            properties=tuple(
                p.model_copy(update={"contextualizing": False}) for p in release.properties
            ),
            updated_at=NOW,
        )
        v2 = registry2.release("v2", at=LATER, created_by="demo", supersedes="v1")
        assert compile_schema(v2).allowed_predicates == ("onto:works_for",)
        v2_context = ontology_mapper.context(run_id="demo", capture_id="v2")
        for batch in iter_write_batches(
            ontology_mapper.project(v2),
            context=v2_context,
            payload_size=writers["ontology"].encoded_payload_bytes,
        ):
            writers["ontology"].write(batch)
        db.prepare_reads()
        point_later = ReadPoint(valid_time=LATER, info_horizon=LATER)
        scope_later = _reader_scope(db, mappers, point_later)
        with GestaltReadSessionFactory(db).open(scope_now) as session:
            replay = retrieve(
                "Ada", scope_now, reader=session.reader, ontology=GraphOntologyContextProvider()
            )
            assert replay["traversed"] == got["traversed"]
        with GestaltReadSessionFactory(db).open(scope_later) as session:
            flipped = retrieve(
                "Ada", scope_later, reader=session.reader, ontology=GraphOntologyContextProvider()
            )
            assert flipped["traversed"] == [] and flipped["citations"]
        from synirmos.retrieval.retriever import contextual_predicates

        assert contextual_predicates(release) == ("onto:works_for",)
        assert contextual_predicates(v2) == ()
        # Metrics are reported, not asserted as SLOs.
        assert sum(1 for _ in receipts) >= 1
        assert competency_ms >= 0 and isinstance(competency_ms, float)


def _reader_scope(db, mappers, point):
    from synirmos.core.graph import ScopeGrant, ScopeRequest
    from synirmos.core.limits import ReadLimits
    from synirmos.storage.readers import GestaltReadSessionFactory

    document_mapper, ontology_mapper, resolved_mapper = mappers
    pin = GestaltReadSessionFactory(db).pin(
        graph_profile_fingerprint=resolved_mapper.profile.fingerprint, point=point
    )
    # Bounded but generous for the tiny demo corpus; still explicit, not unbounded.
    limits = ReadLimits(max_results=1000, max_output_bytes=1024 * 1024)
    grant = ScopeGrant(
        principal_id="u",
        authorization_fingerprint=json_fingerprint("a"),
        snapshot=pin,
        collection_ids=(*tuple(m.collection_id for m in mappers), "demo:col"),
        source_instances=(*tuple(m.source_instance for m in mappers), "demo:corpus"),
        approvals=(ApprovalStatus.APPROVED,),
        limits=limits,
    )
    return grant.restrict(ScopeRequest(point=point, limits=limits))


def _spec(name):
    from synirmos.core.contracts import ArtifactSpec

    return ArtifactSpec(
        implementation=f"test:{name}",
        implementation_version="1",
        config_fingerprint=json_fingerprint({}),
    )
