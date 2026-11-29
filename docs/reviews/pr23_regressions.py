"""Manual PR #23 review probes: expected to fail at 772eea4, not a CI test suite.

Run from the repository root with PYTHONPATH=.:src uv run pytest this_file -q.
All stores/files are disposable. No source data or existing graph is modified.
"""

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from synirmos.context.providers import InMemoryContextProvider
from synirmos.core.context import ContextRequest, EvidenceRecord
from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import DocumentLimits, TextDocument
from synirmos.core.graph import (
    ApprovalStatus,
    GraphWriteBatch,
    VersionIntent,
    WriteContext,
    WriteOperation,
)
from synirmos.core.limits import ReadLimitError, ReadLimits, UnsupportedReadError
from synirmos.core.models import GraphSettings
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.document import document_profile
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy
from tests.test_context import (
    LATER,
    edge,
    edge_write_for,
    grant,
    record,
    visibility,
    write_for,
)


@contextmanager
def world(tmp_path):
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="review", node_indexes=("prov_run_id",)
    ) as store:
        profile = document_profile()
        policy = WritePolicy(
            principal_id="review",
            authorization_fingerprint=json_fingerprint("auth"),
            source_instances=("documents:test",),
            collection_ids=("documents:test:col",),
            approvals=(ApprovalStatus.APPROVED,),
        )
        writer = store.writer(profile=profile, policy=policy)
        sequence = 0

        def publish(*values):
            nonlocal sequence
            sequence += 1
            context = WriteContext(
                run_id="review",
                operation_id=f"op:{sequence}",
                profile_fingerprint=profile.fingerprint,
                mapping=profile.mapping,
            )
            writer.write(
                GraphWriteBatch(
                    context=context,
                    entities=tuple(v for v in values if hasattr(v, "entity_id")),
                    relationships=tuple(v for v in values if hasattr(v, "relationship_id")),
                )
            )
            store.prepare_reads()

        yield store, publish


def test_empty_session_does_not_see_first_concurrent_commit(tmp_path):
    with world(tmp_path) as (store, publish):
        scope = grant()
        request = ContextRequest(subject_id="q", scope=scope)
        with GestaltReadSessionFactory(store).open(scope) as session:
            assert session.reader.read(request).entities == ()
            publish(write_for(record("a", visibility())))
            assert session.reader.read(request).entities == ()


def test_explicit_commit_pin_is_honored(tmp_path):
    with world(tmp_path) as (store, publish):
        scope = grant()
        scope = scope.model_copy(
            update={"snapshot": scope.snapshot.model_copy(update={"commit_horizon": 0})}
        )
        publish(write_for(record("a", visibility())))
        with GestaltReadSessionFactory(store).open(scope) as session:
            assert session.reader.read(ContextRequest(subject_id="q", scope=scope)).entities == ()


def test_old_horizon_survives_later_node_retraction(tmp_path):
    with world(tmp_path) as (store, publish):
        original = write_for(record("a", visibility()))
        publish(original)
        publish(
            original.model_copy(
                update={
                    "visibility": visibility(valid=LATER, observed=LATER),
                    "intent": VersionIntent(
                        version_key="retract:a", operation=WriteOperation.RETRACT
                    ),
                }
            )
        )
        scope = grant()
        with GestaltReadSessionFactory(store).open(scope) as session:
            result = session.reader.read(ContextRequest(subject_id="q", scope=scope))
            assert [e.entity_id for e in result.entities] == ["a"]


def test_pinned_edge_survives_concurrent_retraction(tmp_path):
    with world(tmp_path) as (store, publish):
        relation = edge_write_for(edge("a", "b", visibility()))
        publish(
            write_for(record("a", visibility())), write_for(record("b", visibility())), relation
        )
        scope = grant()
        request = ContextRequest(subject_id="q", scope=scope)
        with GestaltReadSessionFactory(store).open(scope) as session:
            before = session.reader.read(request)
            assert len(before.relationships) == 1
            publish(
                relation.model_copy(
                    update={
                        "visibility": visibility(valid=LATER, observed=LATER),
                        "intent": VersionIntent(
                            version_key="retract:edge", operation=WriteOperation.RETRACT
                        ),
                    }
                )
            )
            assert session.reader.read(request).relationships == before.relationships


def test_zero_read_budget_cannot_deliver_nonempty_db_payload(tmp_path):
    with world(tmp_path) as (store, publish):
        publish(write_for(record("a", visibility())))
        scope = grant(limits=ReadLimits(max_read_bytes=0))
        with GestaltReadSessionFactory(store).open(scope) as session:
            with pytest.raises((ReadLimitError, UnsupportedReadError)):
                session.reader.read(ContextRequest(subject_id="q", scope=scope))


def test_zero_candidate_budget_stops_before_hydration(tmp_path, monkeypatch):
    with world(tmp_path) as (store, publish):
        publish(*(write_for(record(str(i), visibility())) for i in range(5)))
        scope = grant(limits=ReadLimits(max_candidates=0))
        with GestaltReadSessionFactory(store).open(scope) as session:
            hydrated = []
            original = session.reader._node_winner

            def counted(logical_id):
                hydrated.append(logical_id)
                return original(logical_id)

            monkeypatch.setattr(session.reader, "_node_winner", counted)
            with pytest.raises(ReadLimitError):
                session.reader.read(ContextRequest(subject_id="q", scope=scope))
            assert hydrated == []


def test_context_continuation_delivers_only_next_page():
    scope = grant(limits=ReadLimits(max_results=1))
    provider = InMemoryContextProvider(
        entities=(record("a", visibility()), record("b", visibility()))
    )
    request = ContextRequest(subject_id="q", scope=scope)
    first = provider.select(request)
    assert first.continuation
    second = provider.select(request.model_copy(update={"continuation": first.continuation}))
    assert [e.entity_id for e in second.entities] == ["b"]


def test_visible_evidence_can_be_delivered_with_its_entity():
    scope = grant()
    entity = record("a", visibility()).model_copy(update={"evidence_ids": ("ev",)})
    evidence = EvidenceRecord(evidence_id="ev", version_id="v1", visibility=visibility())
    result = InMemoryContextProvider(entities=(entity,), evidence=(evidence,)).select(
        ContextRequest(subject_id="q", scope=scope)
    )
    assert result.entities == (entity,) and result.evidence == (evidence,)


def test_standalone_does_not_discard_capture_continuation():
    from synirmos.runtime.documents import DocumentRunConfig, run_standalone
    from synirmos.sources.text_document import TextDocumentSource, capture_text

    captures = tuple(
        capture_text(
            "text",
            document=TextDocument(key=SourceKey(source_instance="documents:test", native_key=k)),
            timing=visibility().timing,
        )
        for k in ("a", "b")
    )
    source = TextDocumentSource("documents:test", captures)
    run = run_standalone(
        source,
        DocumentRunConfig(
            source_instance="documents:test",
            native_keys=("a", "b"),
            limits=DocumentLimits(max_revisions=1),
        ),
    )
    assert len(run.revisions) == 2 or run.gaps


def test_job_id_cannot_escape_job_directory(tmp_path):
    from synirmos.runtime.document_jobs import write_document_job

    payload = dict(
        envelope_version=1,
        job_id="../escaped",
        subject_id="s",
        parser_fingerprint="p",
        config_fingerprint="c",
    )
    try:
        write_document_job(tmp_path, payload)
    except ValueError:
        return
    assert not (tmp_path / "escaped.json").exists()


def test_journal_failed_write_does_not_lose_event_on_retry(tmp_path, monkeypatch):
    from synirmos.runtime.orchestration import EventJournal
    from tests.test_orchestration import event, manifest

    journal = EventJournal.create(tmp_path / "events.jsonl", manifest())
    original_open = Path.open

    class BrokenFile:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def write(self, value):
            raise OSError("simulated disk failure before first byte")

    def broken_open(self, *args, **kwargs):
        if self == journal.path and args and args[0] == "a":
            return BrokenFile()
        return original_open(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", broken_open)
        with pytest.raises(OSError):
            journal.append([event("a")])
    journal.append([event("a")])
    assert len(journal.read().events) == 1


def test_unmerge_restores_alias_added_during_merge():
    from synirmos.resolution import ResolutionMap

    resolver = ResolutionMap()
    a, _ = resolver.resolve("class", "Alice")
    b, _ = resolver.resolve("class", "Bob Smith")
    resolver.merge(a, b, reviewed=True)
    assert resolver.resolve("class", "Bob  Smith")[0] == a
    resolver.unmerge(a, b)
    assert resolver.resolve("class", "Bob  Smith")[0] == b


def test_ontology_loader_returns_exact_release_membership(tmp_path):
    from synirmos.storage.mappings.ontology import OntologyMapper, load_active_release
    from tests.test_ontology_persistence import T1, T2, registry_v1, scope_at, write_release

    mapper = OntologyMapper()
    policy = WritePolicy(
        principal_id="review",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=(mapper.source_instance,),
        collection_ids=(mapper.collection_id,),
        approvals=(ApprovalStatus.APPROVED,),
    )
    registry = registry_v1()
    v1 = registry.release("v1", at=T1, created_by="review")
    registry, _ = registry.deprecate_property("onto:works_for", at=T2)
    v2 = registry.release("v2", at=T2, created_by="review", supersedes="v1")
    assert v2.properties == ()
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        write_release(store, v1, mapper, policy)
        write_release(store, v2, mapper, policy)
        loaded = load_active_release(store, scope_at(store, T2, T2))
        assert loaded.version == "v2" and loaded.properties == ()


def test_retrieval_rejects_future_unapproved_release():
    from synirmos.processing.ontology.models import (
        OntologyProperty,
        OntologyRelease,
        OntologyStatus,
    )
    from synirmos.retrieval.retriever import retrieve

    scope = grant()
    provider = InMemoryContextProvider()
    reader = SimpleNamespace(read=provider.select, scope=scope)
    release = OntologyRelease(
        version="future",
        fingerprint="tampered",
        created_at=LATER,
        properties=(
            OntologyProperty(
                property_id="onto:secret",
                name="secret",
                contextualizing=True,
                status=OntologyStatus.PROPOSED,
            ),
        ),
    )
    with pytest.raises(ValueError):
        retrieve("q", scope, reader=reader, release=release)


def test_relation_evidence_uses_matched_offsets_not_substring_search():
    from synirmos.extraction.deterministic import DeterministicExtractor
    from tests.test_extraction import operation_for, schema

    operation, _ = operation_for(text="Annabel met Ann")
    got = DeterministicExtractor(schema()).propose(operation, run_id="r")
    assert got.relations[0].evidence[0].quote == "Annabel met Ann"
