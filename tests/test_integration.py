"""D6 synthetic integration: indexing, resolution, replay and scoped retrieval compose."""

from datetime import UTC, datetime

import pytest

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


def test_synthetic_corpus_excludes_staged_proposed_and_future_knowledge(tmp_path):
    """Staged, unapproved and future-horizon records must not leak into scoped retrieval."""
    from datetime import timedelta

    from synirmos.core.context import ExposureSet
    from synirmos.core.extraction import ExtractionOperation, ExtractionProfile
    from synirmos.core.graph import ScopeGrant, ScopeRequest, SnapshotPin, Visibility
    from synirmos.core.temporal import ReadPoint
    from synirmos.extraction.fakes import CapitalizedMentionFake
    from synirmos.extraction.subjects import subject_for_span
    from synirmos.extraction.validation import validate_proposal
    from synirmos.staging.store import StagingStore

    corpus = build_corpus(tmp_path)
    LATER = NOW + timedelta(days=1)
    timing = corpus["timing"]
    vis = Visibility(
        source_instance="docs:test",
        collection_ids=("docs:test:col",),
        approval=ApprovalStatus.APPROVED,
        timing=timing,
    )
    capture = next(c for c in corpus["captures"] if c.revision.document.key.native_key == "one")
    parsed = corpus["parsed"]["one"]
    subject = subject_for_span(capture.revision, parsed.text_span, parsed.text, vis)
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
        collection_ids=("docs:test:col",),
        source_instances=("docs:test",),
    ).restrict(ScopeRequest(point=point))
    profile = ExtractionProfile(
        task=_spec("task"),
        model=_spec("model"),
        prompt=_spec("prompt"),
        tools=_spec("tools"),
        schema_fingerprint=corpus["schema"].fingerprint,
        ontology_release="v1",
    )
    operation = ExtractionOperation(
        subject=subject, profile=profile, exposure=ExposureSet(scope=scope, contexts=())
    )
    proposed = CapitalizedMentionFake(corpus["schema"]).propose(operation, run_id="run:leak")
    valid, gaps = validate_proposal(proposed, corpus["schema"], capture.data)
    assert gaps == ()
    store = StagingStore(tmp_path / "staging.jsonl")
    assert store.stage(valid)
    assert store.list()[0][0]["reviews"] == ()

    document_mapper = DocumentMapper("docs:test", approval=ApprovalStatus.APPROVED)
    ontology_mapper = OntologyMapper()
    resolved_mapper = ResolvedMapper()
    policy = WritePolicy(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=(
            document_mapper.source_instance,
            ontology_mapper.source_instance,
            resolved_mapper.source_instance,
        ),
        collection_ids=(
            document_mapper.collection_id,
            ontology_mapper.collection_id,
            resolved_mapper.collection_id,
        ),
        approvals=(ApprovalStatus.APPROVED,),
    )
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as db:
        writer = db.writer(profile=ontology_mapper.profile, policy=policy)
        context = ontology_mapper.context(run_id="t", capture_id="v1")
        for batch in iter_write_batches(
            ontology_mapper.project(corpus["release"]),
            context=context,
            payload_size=writer.encoded_payload_bytes,
        ):
            writer.write(batch)
        leak_policy = WritePolicy(
            principal_id="t",
            authorization_fingerprint=json_fingerprint("p"),
            source_instances=policy.source_instances,
            collection_ids=policy.collection_ids,
            approvals=(ApprovalStatus.APPROVED, ApprovalStatus.PROPOSED),
        )
        future_vis = Visibility(
            source_instance=resolved_mapper.source_instance,
            collection_ids=(resolved_mapper.collection_id,),
            approval=ApprovalStatus.APPROVED,
            timing=timing.model_copy(
                update={
                    "valid": timing.valid.model_copy(update={"start": LATER}),
                    "observed_at": LATER,
                    "info_horizon": LATER,
                }
            ),
        )
        assert "Mallory" not in {e.name for e in valid.entities}
        db.prepare_reads()
        ready = db.writer(profile=resolved_mapper.profile, policy=policy)
        leak_writer = db.writer(profile=resolved_mapper.profile, policy=leak_policy)
        leak_context = resolved_mapper.context(run_id="t", capture_id="op:future")
        for batch in iter_write_batches(
            [
                resolved_mapper.entity(
                    "entity:mallory",
                    "onto:person",
                    "Mallory",
                    ontology_version="v1",
                    operation_id="op:future",
                    visibility=future_vis,
                    assertion_id="assert:synthetic:mallory:future",
                ),
            ],
            context=leak_context,
            payload_size=ready.encoded_payload_bytes,
        ):
            ready.write(batch)
        for batch in iter_write_batches(
            [
                resolved_mapper.entity(
                    "entity:zed",
                    "onto:person",
                    "Zed",
                    ontology_version="v1",
                    operation_id="op:proposed",
                    visibility=r_vis_proposed(resolved_mapper),
                    assertion_id="assert:synthetic:zed:proposed",
                ),
            ],
            context=leak_context,
            payload_size=leak_writer.encoded_payload_bytes,
        ):
            leak_writer.write(batch)
        db.prepare_reads()
        point_now = ReadPoint(valid_time=NOW, info_horizon=NOW)
        pin_now = GestaltReadSessionFactory(db).pin(
            graph_profile_fingerprint=resolved_mapper.profile.fingerprint,
            point=point_now,
        )
        grant_now = ScopeGrant(
            principal_id="u",
            authorization_fingerprint=json_fingerprint("a"),
            snapshot=pin_now,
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
        scope_now = grant_now.restrict(ScopeRequest(point=point_now))
        with GestaltReadSessionFactory(db).open(scope_now) as session:
            got = retrieve(
                "Mallory Zed Ada",
                scope_now,
                reader=session.reader,
                ontology=GraphOntologyContextProvider(),
            )
            assert "entity:mallory" not in got["entity_ids"]
            assert "entity:zed" not in got["entity_ids"]
            assert all("Mallory" not in c["quote"] for c in got["citations"])
            assert all("Zed" not in c["quote"] for c in got["citations"])


def r_vis_proposed(resolved_mapper):
    from synirmos.core.graph import Visibility
    from synirmos.core.temporal import RevisionTiming, ValidInterval

    timing = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)
    return Visibility(
        source_instance=resolved_mapper.source_instance,
        collection_ids=(resolved_mapper.collection_id,),
        approval=ApprovalStatus.PROPOSED,
        timing=timing,
    )


def _spec(name):
    from synirmos.core.contracts import ArtifactSpec

    return ArtifactSpec(
        implementation=f"test:{name}",
        implementation_version="1",
        config_fingerprint=json_fingerprint({}),
    )
