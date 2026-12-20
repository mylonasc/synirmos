"""D5 minimal run composition: standalone, indexed, combined and restart-safe."""

from datetime import UTC, datetime, timedelta

from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import TextDocument
from synirmos.core.graph import ApprovalStatus, GraphWriteBatch
from synirmos.core.models import GraphSettings
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.processing.repository.content import ContentExtractor
from synirmos.runtime.documents import DocumentRunConfig, mapping_items, run_standalone
from synirmos.sources.projections import docstrings_from_content
from synirmos.sources.text_document import TextDocumentSource, capture_text
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.batches import iter_write_batches
from synirmos.storage.mappings.document import DocumentMapper
from synirmos.storage.mappings.repository import RepositoryMapper
from synirmos.storage.write_policy import WritePolicy
from tests.repository_fixtures import commit, discovery, git_index, ids, selection, work_item

NOW = datetime(2026, 11, 28, tzinfo=UTC)
TIMING = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)
BODY = "# Guide\n\nFirst words here.\n\n## Detail\n\nSecond words here.\n"


def source_and_config(tmp_path, key="guide", body=BODY):
    from synirmos.parsing.chunking import ChunkingSettings

    captured = capture_text(
        body,
        document=TextDocument(
            key=SourceKey(source_instance="documents:test", native_key=key), title=key
        ),
        timing=TIMING,
        media_type="text/markdown",
    )
    source = TextDocumentSource("documents:test", (captured,))
    config = DocumentRunConfig(
        source_instance="documents:test",
        native_keys=(key,),
        chunking=ChunkingSettings(chunk_characters=40, overlap_characters=4),
    )
    return source, config, captured


def test_standalone_runs_without_database_and_replays_without_refetch(tmp_path):
    from synirmos.sources.text_document import capture_file

    root = tmp_path / "root"
    root.mkdir()
    (root / "one.md").write_bytes(BODY.encode())
    doc = TextDocument(
        key=SourceKey(source_instance="documents:test", native_key="one"), title="one"
    )
    frozen = capture_file(root, "one.md", document=doc, timing=TIMING, media_type="text/markdown")
    source = TextDocumentSource("documents:test", (frozen,))
    config = DocumentRunConfig(source_instance="documents:test", native_keys=("one",))
    run = run_standalone(source, config)
    assert len(run.revisions) == 1 and run.chunks[0] and not run.gaps
    assert run.parsed[0].text_span.extract(frozen.data) is not None
    (root / "one.md").write_text("changed after capture", encoding="utf-8")
    again = run_standalone(source, config)
    assert [c.occurrence_id for c in again.chunks[0]] == [c.occurrence_id for c in run.chunks[0]]
    assert again.parsed[0].text_span.extract(frozen.data) == run.parsed[0].text_span.extract(
        frozen.data
    )


def test_indexed_run_writes_and_reads_with_replay_idempotence(tmp_path):
    source, config, captured = source_and_config(tmp_path)
    run = run_standalone(source, config)
    mapper = DocumentMapper("documents:test", approval=ApprovalStatus.APPROVED)
    policy = WritePolicy(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=(mapper.source_instance,),
        collection_ids=(mapper.collection_id,),
        approvals=(ApprovalStatus.APPROVED,),
    )
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        writer = store.writer(profile=mapper.profile, policy=policy)
        items = mapping_items(run, mapper, {captured.revision.revision_id: captured.data})
        context = mapper.context(run_id="t", capture_id="run:1")
        for batch in iter_write_batches(
            items, context=context, payload_size=writer.encoded_payload_bytes
        ):
            assert isinstance(batch, GraphWriteBatch)
            writer.write(batch)
        assert store.label_counts(("Document", "Section", "Chunk"))["Chunk"] == len(run.chunks[0])
        before = len(tuple(store._db.temporal.iter_temporal_commits()))
        for batch in iter_write_batches(
            items, context=context, payload_size=writer.encoded_payload_bytes
        ):
            writer.write(batch)
        assert len(tuple(store._db.temporal.iter_temporal_commits())) == before


def test_combined_document_repository_run_preserves_identities_and_horizons(tmp_path):
    _, config, captured = source_and_config(tmp_path)
    mapper = DocumentMapper("documents:test", approval=ApprovalStatus.APPROVED)
    repo_mapper = RepositoryMapper(ids(), approval=ApprovalStatus.APPROVED)
    tip, boundary = commit("c" * 40), commit("b" * 40, committed_at=NOW)
    index, discovery_obj = (
        git_index(selection((tip,), (boundary,))),
        discovery(work_items=(work_item(10),)),
    )
    data = b'def f(): "Ada works at Acme"'
    parsed = ContentExtractor(lambda _: data, ids()).extract(index)
    snap = next(s for s in parsed.snapshots if s.commit_sha == tip.sha)
    observed = NOW + timedelta(hours=2)
    (docstring,) = docstrings_from_content(
        snap,
        parsed.content_for(snap.snapshot_id),
        data=data,
        source_instance=mapper.source_instance,
        timing=RevisionTiming(
            valid=ValidInterval(start=tip.committed_at), observed_at=observed, info_horizon=observed
        ),
    )
    captures = (captured, docstring)
    source = TextDocumentSource(mapper.source_instance, captures)
    run = run_standalone(
        source,
        DocumentRunConfig(
            source_instance=mapper.source_instance,
            native_keys=tuple(c.revision.document.key.native_key for c in captures),
            chunking=config.chunking,
        ),
    )
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")),
        run_id="t",
        node_indexes=("prov_run_id", "sha", "path", "number", "name"),
        edge_indexes=("confidence",),
    ) as store:
        doc_policy = WritePolicy(
            principal_id="t",
            authorization_fingerprint=json_fingerprint("p"),
            source_instances=(mapper.source_instance,),
            collection_ids=(mapper.collection_id,),
            approvals=(ApprovalStatus.APPROVED,),
        )
        repo_policy = WritePolicy(
            principal_id="t",
            authorization_fingerprint=json_fingerprint("p"),
            source_instances=tuple(repo_mapper.source_instance(s) for s in ("git", "github")),
            collection_ids=(repo_mapper.collection_id,),
            approvals=(ApprovalStatus.APPROVED,),
        )
        doc_writer = store.writer(profile=mapper.profile, policy=doc_policy)
        repo_writer = store.writer(profile=repo_mapper.profile, policy=repo_policy)
        doc_items = mapping_items(run, mapper, {c.revision.revision_id: c.data for c in captures})
        doc_context = mapper.context(run_id="t", capture_id="doc")
        for batch in iter_write_batches(
            doc_items, context=doc_context, payload_size=doc_writer.encoded_payload_bytes
        ):
            doc_writer.write(batch)
        known = repo_mapper.entity_ids(index, discovery_obj)
        repo_items = list(repo_mapper.git(index, captured_at=NOW)) + list(
            repo_mapper.github(discovery_obj, commit_ids=known)
        )
        repo_context = repo_mapper.context(run_id="t", capture_id="repo")
        for batch in iter_write_batches(
            repo_items, context=repo_context, payload_size=repo_writer.encoded_payload_bytes
        ):
            if isinstance(batch, GraphWriteBatch):
                repo_writer.write(batch)
        assert (
            store.current_node(captured.revision.document.document_id)["revision_id"]
            == captured.revision.revision_id
        )
        projected = store.current_node(docstring.revision.document.document_id)
        assert projected["revision_id"] == docstring.revision.revision_id
        assert projected["prov_info_horizon"] == observed.isoformat()
        git = store.current_node(ids().commit(tip.sha))
        assert git["sha"] == tip.sha and git["prov_info_horizon"] == NOW.isoformat()
        pr = store.current_node(ids().work_item("github", 10))
        assert pr["number"] == 10
        assert pr["prov_info_horizon"] == discovery_obj.work_items[0].observed_at.isoformat()
