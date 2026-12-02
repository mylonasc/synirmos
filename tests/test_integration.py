"""D6 synthetic integration: indexing, resolution, replay and scoped retrieval compose."""

from datetime import UTC, datetime, timedelta

import pytest

from synirmos.core.context import ContextRequest
from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import SourceSpan, TextDocument
from synirmos.core.graph import ApprovalStatus, ScopeGrant, ScopeRequest
from synirmos.core.models import GraphSettings
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.parsing.chunking import ChunkingSettings, LangChainChunker
from synirmos.parsing.text import TextParser
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.resolution import ResolutionMap
from synirmos.retrieval.retriever import retrieve
from synirmos.sources.text_document import TextDocumentSource, capture_text
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.batches import iter_write_batches
from synirmos.storage.composition import publish_items
from synirmos.storage.mappings.document import DocumentMapper
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider, OntologyMapper
from synirmos.storage.mappings.resolved import ResolvedMapper
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy
from tests.test_publication import WORKS, _merge_operation, _scope, publish_corpus

NOW = datetime(2026, 11, 28, tzinfo=UTC)


def build_corpus(tmp_path):
    timing = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)
    registry = OntologyRegistry(updated_at=NOW)
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:person", name="Person"), at=NOW
    )
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:organization", name="Organization"), at=NOW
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
    release = registry.release("v1", at=NOW, created_by="test")
    schema = compile_schema(release)
    texts = {"one": "Ada works at Acme", "two": "Acme funds Ada"}
    captures = tuple(
        capture_text(
            body,
            document=TextDocument(key=SourceKey(source_instance="docs:test", native_key=key)),
            timing=timing,
            media_type="text/plain",
        )
        for key, body in texts.items()
    )
    source = TextDocumentSource("docs:test", captures)
    parsed = {
        c.revision.document.key.native_key: TextParser().parse(c.revision, c.data) for c in captures
    }
    chunks = {
        key: tuple(
            LangChainChunker(ChunkingSettings(chunk_characters=40, overlap_characters=4)).chunk(
                next(c.revision for c in captures if c.revision.document.key.native_key == key),
                next(c.data for c in captures if c.revision.document.key.native_key == key),
            )
        )
        for key in texts
    }
    return {
        "release": release,
        "schema": schema,
        "captures": captures,
        "source": source,
        "parsed": parsed,
        "chunks": chunks,
        "timing": timing,
    }


@pytest.mark.parametrize("indexed", [False, True], ids=["lexical", "indexed"])
def test_synthetic_corpus_passes_indexing_resolution_replay_and_retrieval(tmp_path, indexed):
    if indexed:
        pytest.importorskip("lancedb")
    corpus = build_corpus(tmp_path)
    release = corpus["release"]
    captures = corpus["captures"]
    document_mapper = DocumentMapper("docs:test", approval=ApprovalStatus.APPROVED)
    ontology_mapper = OntologyMapper()
    resolved_mapper = ResolvedMapper()
    doc_policy = WritePolicy(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=(document_mapper.source_instance,),
        collection_ids=(document_mapper.collection_id,),
        approvals=(ApprovalStatus.APPROVED,),
    )
    onto_policy = WritePolicy(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=(ontology_mapper.source_instance,),
        collection_ids=(ontology_mapper.collection_id,),
        approvals=(ApprovalStatus.APPROVED,),
    )
    res_policy = WritePolicy(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=(resolved_mapper.source_instance, document_mapper.source_instance),
        collection_ids=(resolved_mapper.collection_id, document_mapper.collection_id),
        approvals=(ApprovalStatus.APPROVED,),
    )
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        o_writer = store.writer(profile=ontology_mapper.profile, policy=onto_policy)
        o_context = ontology_mapper.context(run_id="t", capture_id="v1")
        for batch in iter_write_batches(
            ontology_mapper.project(release),
            context=o_context,
            payload_size=o_writer.encoded_payload_bytes,
        ):
            o_writer.write(batch)
        d_writer = store.writer(profile=document_mapper.profile, policy=doc_policy)
        data_by_revision = {c.revision.revision_id: c.data for c in captures}
        for key in ("one", "two"):
            revision = next(
                c.revision for c in captures if c.revision.document.key.native_key == key
            )
            d_context = document_mapper.context(run_id="t", capture_id=key)
            items = list(
                document_mapper.project(
                    revision,
                    corpus["parsed"][key],
                    corpus["chunks"][key],
                    data_by_revision[revision.revision_id],
                )
            )
            for batch in iter_write_batches(
                items, context=d_context, payload_size=d_writer.encoded_payload_bytes
            ):
                d_writer.write(batch)
        store.prepare_reads()
        # Resolution + replay: same qualified mention twice → one node, two mentions; replay adds nothing.
        mapping = ResolutionMap()
        ada, _ = mapping.resolve("docs:test:ada:1", "onto:person", "Ada")
        assert mapping.resolve("docs:test:ada:1", "onto:person", "Ada")[0] == ada
        r_writer = store.writer(profile=resolved_mapper.profile, policy=res_policy)
        vis = corpus["captures"][0].revision.timing
        from synirmos.core.graph import Visibility

        r_vis = Visibility(
            source_instance=resolved_mapper.source_instance,
            collection_ids=(resolved_mapper.collection_id,),
            approval=ApprovalStatus.APPROVED,
            timing=vis,
        )
        r_context = resolved_mapper.context(run_id="t", capture_id="op:1")
        entity = resolved_mapper.entity(
            ada,
            "onto:person",
            "Ada",
            ontology_version="v1",
            operation_id="op:1",
            visibility=r_vis,
            assertion_id="assert:synthetic:ada:op1",
        )
        mentions = [
            resolved_mapper.mention(
                chunk.occurrence_id,
                ada,
                ontology_version="v1",
                operation_id="op:1",
                visibility=r_vis,
                assertion_id=f"assert:synthetic:mention:{chunk.occurrence_id}",
            )
            for chunks in corpus["chunks"].values()
            for chunk in chunks[:1]
        ]
        for batch in iter_write_batches(
            [entity, *mentions],
            context=r_context,
            payload_size=r_writer.encoded_payload_bytes,
        ):
            r_writer.write(batch)
        before = len(tuple(store._db.temporal.iter_temporal_commits()))
        for batch in iter_write_batches(
            [entity, *mentions],
            context=r_context,
            payload_size=r_writer.encoded_payload_bytes,
        ):
            r_writer.write(batch)
        assert len(tuple(store._db.temporal.iter_temporal_commits())) == before
        # Scoped retrieval cites chunk evidence; no staged or future leakage.
        point = ReadPoint(valid_time=NOW, info_horizon=NOW)
        pin = GestaltReadSessionFactory(store).pin(
            graph_profile_fingerprint=resolved_mapper.profile.fingerprint,
            point=point,
            ontology_release=ontology_mapper.release_id(release.version),
        )
        grant = ScopeGrant(
            principal_id="u",
            authorization_fingerprint=json_fingerprint("a"),
            snapshot=pin,
            collection_ids=(
                resolved_mapper.collection_id,
                document_mapper.collection_id,
                ontology_mapper.collection_id,
            ),
            source_instances=(
                resolved_mapper.source_instance,
                document_mapper.source_instance,
                ontology_mapper.source_instance,
            ),
            approvals=(ApprovalStatus.APPROVED,),
        )
        scope = grant.restrict(ScopeRequest(point=point))
        if indexed:
            got = _indexed_result(store, tmp_path, scope)
        else:
            with GestaltReadSessionFactory(store).open(scope) as session:
                got = retrieve(
                    "Ada", scope, reader=session.reader, ontology=GraphOntologyContextProvider()
                )
        assert got["chunk_ids"] and got["entity_ids"] == [ada]
        assert got["citations"] == [] and got["status"] == "partial"
        assert ada in got["uncited_record_ids"]


def _indexed_result(store, tmp_path, scope):
    from synirmos.core.budgets import BudgetLedger
    from synirmos.core.models import Budgets
    from synirmos.retrieval.indexed import retrieve_indexed
    from synirmos.storage.hybrid import HybridVectorGraphStore
    from tests.test_graph_hybrid import HashModel, _indexer

    ledger = BudgetLedger(Budgets())
    owner = HybridVectorGraphStore(store, tmp_path / "index", _indexer(HashModel()))
    generation = owner.build(scope, ledger)
    with owner.open_candidates(scope, generation.generation_id, ledger=ledger) as candidates:
        result = retrieve_indexed(
            "Ada", candidates=candidates, ontology=GraphOntologyContextProvider(), mode="lexical"
        )
    assert result["snapshot_id"] == scope.snapshot.snapshot_id
    return result


def _publish_isolation_passages(store, mapper, timing):
    """Use a shared search term so an accidental leak can actually rank."""
    policy = WritePolicy(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("isolation control"),
        source_instances=(mapper.source_instance,),
        collection_ids=(mapper.collection_id,),
        approvals=(ApprovalStatus.APPROVED, ApprovalStatus.PROPOSED),
    )
    later = timing.info_horizon + timedelta(days=1)
    future_timing = RevisionTiming(valid=timing.valid, observed_at=later, info_horizon=later)
    ids = {}
    for key, approval, clock in (
        ("Proposed", ApprovalStatus.PROPOSED, timing),
        ("Future", ApprovalStatus.APPROVED, future_timing),
    ):
        decoy = capture_text(
            f"Ada works at {key}",
            document=TextDocument(
                key=SourceKey(source_instance=mapper.source_instance, native_key=key)
            ),
            timing=clock,
            media_type="text/plain",
        )
        chunks = tuple(
            LangChainChunker(ChunkingSettings(chunk_characters=80, overlap_characters=0)).chunk(
                decoy.revision, decoy.data
            )
        )
        scoped_mapper = DocumentMapper(mapper.source_instance, approval=approval)
        publish_items(
            store,
            scoped_mapper.project(
                decoy.revision, TextParser().parse(decoy.revision, decoy.data), chunks, decoy.data
            ),
            mapper=scoped_mapper,
            policy=policy,
            run_id="t",
            capture_id=decoy.revision.revision_id,
        )
        (chunk,) = chunks
        ids[key] = chunk.occurrence_id
    store.prepare_reads()
    return ids, later


def _isolation_scope(store, mappers, *, at=None, include_proposed=False):
    scope = _scope(store, mappers)
    point = scope.snapshot.point if at is None else ReadPoint(valid_time=at, info_horizon=at)
    pin = GestaltReadSessionFactory(store).pin(
        point=point,
        graph_profile_fingerprint=scope.snapshot.graph_profile_fingerprint,
        ontology_release=mappers[1].release_id("v1"),
    )
    return scope.model_copy(
        update={
            "snapshot": pin,
            "approvals": (ApprovalStatus.APPROVED, ApprovalStatus.PROPOSED)
            if include_proposed
            else scope.approvals,
        }
    )


@pytest.mark.parametrize("indexed", [False, True], ids=["lexical", "indexed"])
def test_synthetic_corpus_cites_approved_claim_without_leaking_other_records(tmp_path, indexed):
    from synirmos.extraction.fakes import CapitalizedMentionFake
    from synirmos.extraction.validation import validate_proposal

    if indexed:
        pytest.importorskip("lancedb")
    for store, _, staging, _, _, schema, captured, _, mappers in publish_corpus(tmp_path):
        pending, operation = _merge_operation("Ada works at Pending", "pending", schema)
        proposed = CapitalizedMentionFake(schema).propose(operation, run_id="run:pending")
        valid, gaps = validate_proposal(proposed, schema, pending.data)
        assert not gaps and valid.relations
        pending_id = staging.stage(valid)
        assert not staging.get(pending_id)["reviews"]
        assert any(entity.name == "Pending" for entity in valid.entities)

        decoys, later = _publish_isolation_passages(store, mappers[0], captured.revision.timing)
        scope = _isolation_scope(store, mappers)
        # Both decoys exist in this commit prefix, and a deliberately relaxed
        # control sees them. The real queries below keep the original grant.
        control = _isolation_scope(store, mappers, at=later, include_proposed=True)
        assert control.snapshot.commit_horizon == scope.snapshot.commit_horizon
        with GestaltReadSessionFactory(store).open(control) as session:
            records = session.reader.read(
                ContextRequest(subject_id="isolation-control", scope=control)
            )
            assert set(decoys.values()) <= {record.entity_id for record in records.entities}
            assert all("Pending" not in record.model_dump_json() for record in records.entities)

        if indexed:
            result = _indexed_result(store, tmp_path, scope)
        else:
            with GestaltReadSessionFactory(store).open(scope) as session:
                result = retrieve(
                    "Ada", scope, reader=session.reader, ontology=GraphOntologyContextProvider()
                )
        assert len(result["chunk_ids"]) == 1
        assert not set(decoys.values()).intersection(result["chunk_ids"])
        assert len(result["traversed"]) == 1 and result["traversed"][0][1] == WORKS
        assert "Ada works at Acme" in {item["quote"] for item in result["citations"]}
        for citation in result["citations"]:
            span = SourceSpan.model_validate(citation["span"])
            assert span.revision_id == captured.revision.revision_id
            assert span.extract(captured.data).decode() == citation["quote"]
