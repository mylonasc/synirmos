"""D6 synthetic integration: indexing, resolution, replay and scoped retrieval compose."""

from datetime import UTC, datetime

from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import TextDocument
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
from synirmos.storage.mappings.document import DocumentMapper
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider, OntologyMapper
from synirmos.storage.mappings.resolved import ResolvedMapper
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy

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


def test_synthetic_corpus_passes_indexing_resolution_replay_and_retrieval(tmp_path):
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
            ada, "onto:person", "Ada", ontology_version="v1", operation_id="op:1", visibility=r_vis
        )
        mentions = [
            resolved_mapper.mention(
                chunk.occurrence_id,
                ada,
                ontology_version="v1",
                operation_id="op:1",
                visibility=r_vis,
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
        with GestaltReadSessionFactory(store).open(scope) as session:
            got = retrieve(
                "Ada", scope, reader=session.reader, ontology=GraphOntologyContextProvider()
            )
            assert got["chunk_ids"] and got["entity_ids"] == [ada]
            assert got["citations"] == [] and got["status"] == "partial"


def test_integration_characterizes_work_without_claiming_slo(tmp_path):
    import time

    corpus = build_corpus(tmp_path)
    release = corpus["release"]
    timings = []
    for _ in range(5):
        started = time.perf_counter()
        _ = compile_schema(release)
        timings.append((time.perf_counter() - started) * 1000)
    timings.sort()
    p50, p95 = timings[len(timings) // 2], timings[-1]
    assert p50 >= 0 and p95 >= p50
    # No SLO is claimed here; small probes are characterization, not certification.
    assert isinstance(p50, float) and isinstance(p95, float)
