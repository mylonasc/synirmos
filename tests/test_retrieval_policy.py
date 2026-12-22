"""Same-pin approved compilation policy and one-context cited reference retrieval."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from synirmos.core.context import EvidenceRecord
from synirmos.core.contracts import json_fingerprint
from synirmos.core.documents import ContentReference, SourceSpan
from synirmos.core.graph import (
    ApprovalStatus,
    EntityWrite,
    GraphWriteBatch,
    Properties,
    RelationshipWrite,
    VersionIntent,
    WriteContext,
)
from synirmos.core.limits import ReadLimitError, ReadLimits
from synirmos.processing.ontology.artifacts import _expected_fingerprint
from synirmos.processing.ontology.models import OntologyStatus
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.retrieval.retriever import contextual_predicates, retrieve
from synirmos.storage.document import document_profile
from synirmos.storage.errors import ReadIntegrityError
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider, OntologyMapper
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy
from tests.test_context import NOW, visibility
from tests.test_context_paging import publish_evidence
from tests.test_ontology_persistence import T1, T2, scope_at
from tests.test_ontology_releases import store as store_fixture
from tests.test_ontology_releases import versions, write

store = store_fixture
BODY = b"Ada works Acme"


def curated_graph(store, mapper=None, *, with_denials=False):
    release, _ = versions()
    mapper = mapper or OntologyMapper()
    write(store, release, mapper)
    span = SourceSpan(
        revision_id="revision:curated",
        content=ContentReference.from_bytes(BODY),
        start=0,
        end=len(BODY),
    )
    ev = EvidenceRecord(
        evidence_id="ev",
        version_id="v1",
        visibility=visibility(),
        span=span,
        properties=Properties({"quote": BODY.decode()}),
    )
    publish_evidence(store, ev)
    profile = document_profile().model_copy(
        update={"labels": ("Chunk", "Entity"), "predicates": ("MENTIONS", "onto:works_for")}
    )
    writer = store.writer(
        profile=profile,
        policy=WritePolicy(
            principal_id="test",
            authorization_fingerprint=json_fingerprint("p"),
            source_instances=("documents:test",),
            collection_ids=("documents:test:col",),
            approvals=(ApprovalStatus.APPROVED,),
        ),
    )
    entities = tuple(
        EntityWrite(
            entity_id=key,
            labels=("Chunk" if key == "chunk" else "Entity",),
            properties=Properties({"text": BODY.decode(), "name": key}),
            visibility=visibility(),
            evidence_ids=("ev",),
            intent=VersionIntent(version_key=key),
        )
        for key in (
            ("chunk", "ada", "acme", "hidden") if with_denials else ("chunk", "ada", "acme")
        )
    )
    links = (
        ("mention", "MENTIONS", "chunk", "ada", "positive"),
        ("works", "onto:works_for", "ada", "acme", "positive"),
    )
    if with_denials:
        links += (
            ("a:denied:mention", "MENTIONS", "chunk", "hidden", "negative"),
            ("a:denied:works", "onto:works_for", "ada", "hidden", "negative"),
        )
    relationships = tuple(
        RelationshipWrite(
            relationship_id=key,
            predicate_id=predicate,
            source_id=source,
            target_id=target,
            properties=Properties({"polarity": polarity})
            if polarity == "negative"
            else Properties({}),
            visibility=visibility(),
            evidence_ids=("ev",),
            intent=VersionIntent(version_key=key),
        )
        for key, predicate, source, target, polarity in links
    )
    writer.write(
        GraphWriteBatch(
            context=WriteContext(
                run_id="t",
                operation_id="curated",
                mapping=profile.mapping,
                profile_fingerprint=profile.fingerprint,
            ),
            entities=entities,
            relationships=relationships,
        )
    )
    store.prepare_reads()
    scope = scope_at(store, NOW, NOW).model_copy(
        update={
            "source_instances": (mapper.source_instance, "documents:test"),
            "collection_ids": (mapper.collection_id, "documents:test:col"),
        }
    )
    return release, mapper, scope


def test_reference_retrieval_uses_one_complete_context_and_actual_source_citations(
    store, monkeypatch
):
    release, mapper, scope = curated_graph(store)
    with GestaltReadSessionFactory(store).open(scope) as session:
        calls = []
        original = session.reader.read

        def counted(request):
            calls.append(request)
            return original(request)

        monkeypatch.setattr(session.reader, "read", counted)
        result = retrieve(
            "Ada",
            scope,
            reader=session.reader,
            ontology=GraphOntologyContextProvider(),
            expected_release_id=mapper.release_id(release.version),
            max_hops=5,
        )
        assert len(calls) == 1
        assert result["chunk_ids"] == ["chunk"] and result["entity_ids"] == ["ada"]
        assert result["traversed"] == [("ada", "onto:works_for", "acme")]
        assert result["status"] == "complete" and not result["uncited_record_ids"]
        assert result["metrics"]["candidates"] is result["metrics"]["read_bytes"] is None
        citation = result["citations"][0]
        span = SourceSpan.model_validate(citation["span"])
        assert span.extract(BODY) == citation["quote"].encode()
        assert span.content.digest == ContentReference.from_bytes(BODY).digest


def test_exact_native_binding_is_persisted_and_checked_on_same_borrowed_pin(store):
    release, mapper, scope = curated_graph(store)
    with GestaltReadSessionFactory(store).open(scope) as session:
        policy = GraphOntologyContextProvider().select(reader=session.reader)
        root = next(r for r in policy.context.entities if r.labels == ("OntologyArtifact",))
        assert root.properties.to_dict()["compilation"] == policy.compilation.model_dump(
            mode="json"
        )
        assert policy.compilation.release_artifact_fingerprint == json_fingerprint(
            release.model_dump(mode="json")
        )
        assert policy.context.request.scope.snapshot == scope.snapshot
        assert policy.activation_id == mapper.release_id(release.version)


def test_pinned_reference_loads_exact_policy_and_excludes_denials(store, monkeypatch):
    release, mapper, initial = curated_graph(store, with_denials=True)
    factory = GestaltReadSessionFactory(store)
    scope = initial.model_copy(
        update={
            "snapshot": factory.pin(
                point=initial.snapshot.point,
                graph_profile_fingerprint=initial.snapshot.graph_profile_fingerprint,
                ontology_release=mapper.release_id(release.version),
            )
        }
    )
    with factory.open(scope) as session:
        calls = []
        original = session.reader.read

        def counted(request):
            calls.append(request)
            return original(request)

        monkeypatch.setattr(session.reader, "read", counted)
        result = retrieve(
            "Ada",
            scope,
            reader=session.reader,
            ontology=GraphOntologyContextProvider(),
            max_fanout=1,
        )
    assert result["entity_ids"] == ["ada"]
    assert result["traversed"] == [("ada", "onto:works_for", "acme")]
    assert calls[:-1] and all(call.query.entity_ids is not None for call in calls[:-1])
    assert calls[-1].subject_id == "retrieval:reference" and calls[-1].query.entity_ids is None


def test_arbitrary_release_objects_are_no_longer_a_policy_input(store):
    release, _, scope = curated_graph(store)
    with GestaltReadSessionFactory(store).open(scope) as session:
        with pytest.raises(TypeError, match="release"):
            retrieve("Ada", scope, reader=session.reader, release=release)
        with pytest.raises(ValueError, match="expected activation"):
            retrieve(
                "Ada",
                scope,
                reader=session.reader,
                ontology=GraphOntologyContextProvider(),
                expected_release_id="future",
            )


def test_truncated_context_cannot_be_ranked_as_a_complete_top_k(store):
    _, _, scope = curated_graph(store)
    scope = scope.model_copy(update={"limits": ReadLimits(max_results=3)})
    with GestaltReadSessionFactory(store).open(scope) as session:
        with pytest.raises(ReadLimitError, match="complete scoped selection"):
            retrieve("Ada", scope, reader=session.reader, ontology=GraphOntologyContextProvider())


def test_missing_ontology_grant_does_not_fall_back_to_caller_or_current_policy(store):
    _, _, scope = curated_graph(store)
    scope = scope.model_copy(update={"source_instances": ("documents:test",)})
    with GestaltReadSessionFactory(store).open(scope) as session:
        with pytest.raises(ValueError, match="no approved"):
            retrieve("Ada", scope, reader=session.reader, ontology=GraphOntologyContextProvider())


@pytest.mark.parametrize("proposed", [False, True])
def test_future_and_unapproved_policies_cannot_be_selected(store, proposed):
    v1, v2 = versions()
    mapper = OntologyMapper(
        approval=ApprovalStatus.PROPOSED if proposed else ApprovalStatus.APPROVED
    )
    write(store, v1 if proposed else v2, mapper)
    scope = scope_at(store, T1, T1)
    if proposed:
        scope = scope.model_copy(update={"approvals": (ApprovalStatus.PROPOSED,)})
    with GestaltReadSessionFactory(store).open(scope) as session:
        with pytest.raises(ValueError, match="approved-only|no approved"):
            retrieve("Ada", scope, reader=session.reader, ontology=GraphOntologyContextProvider())


def test_changed_native_binding_cannot_be_hidden_by_a_matching_activation_hash(store):
    release, mapper, scope = curated_graph(store)
    values = list(mapper.project(release))
    root, marker = values[0], values[-1]
    properties = root.properties.to_dict()
    properties["compilation"]["native_revision"] = json_fingerprint("wrong:native")
    root = root.model_copy(
        update={
            "properties": Properties(properties),
            "intent": VersionIntent(version_key="changed:root"),
        }
    )
    marker = marker.model_copy(
        update={
            "properties": Properties(
                marker.properties.to_dict()
                | {
                    "artifact_fingerprint": json_fingerprint(
                        root.model_dump(mode="json", exclude={"intent"})
                    )
                }
            ),
            "intent": VersionIntent(version_key="changed:activation"),
        }
    )
    write(store, release, mapper, items=[root, marker])
    scope = scope_at(store, NOW, NOW)
    with GestaltReadSessionFactory(store).open(scope) as session:
        with pytest.raises(ReadIntegrityError, match="member/manifest"):
            retrieve("Ada", scope, reader=session.reader, ontology=GraphOntologyContextProvider())


def test_release_pinning_and_native_binding_survive_a_later_policy_flip(store):
    release, mapper, scope = curated_graph(store)
    old = scope
    registry = OntologyRegistry(
        classes=release.classes,
        properties=tuple(
            p.model_copy(update={"contextualizing": False}) for p in release.properties
        ),
        updated_at=T2,
    )
    updated = registry.release("v2", at=T2, created_by="test", supersedes="v1")
    write(store, updated, mapper)
    new_scope = scope.model_copy(
        update={
            "snapshot": GestaltReadSessionFactory(store).pin(
                point=scope.snapshot.point,
                graph_profile_fingerprint=scope.snapshot.graph_profile_fingerprint,
            )
        }
    )
    for selected, expected in ((old, True), (new_scope, False)):
        with GestaltReadSessionFactory(store).open(selected) as session:
            result = retrieve(
                "Ada", selected, reader=session.reader, ontology=GraphOntologyContextProvider()
            )
            assert bool(result["traversed"]) == expected


def test_inactive_properties_never_become_contextualizing_policy():
    release, _ = versions()
    properties = tuple(
        p.model_copy(update={"status": OntologyStatus.PROPOSED}) for p in release.properties
    )
    proposed = release.model_copy(update={"properties": properties})
    proposed = proposed.model_copy(update={"fingerprint": _expected_fingerprint(proposed)})
    assert contextual_predicates(proposed) == ()


def test_neutral_policy_port_and_retriever_import_no_storage_or_native_framework():
    code = "import sys\nfrom synirmos.processing.ontology.context import OntologyContextProvider\nfrom synirmos.retrieval.retriever import retrieve\nassert not any(n.startswith(('synirmos.storage', 'gestaltdb', 'pygit2')) for n in sys.modules)\n"
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(root / "src")),
        check=True,
    )


def test_no_match_is_complete_empty_not_an_invented_citation(store):
    _, _, scope = curated_graph(store)
    with GestaltReadSessionFactory(store).open(scope) as session:
        result = retrieve(
            "not-in-the-document",
            scope,
            reader=session.reader,
            ontology=GraphOntologyContextProvider(),
        )
        assert (
            result["chunk_ids"]
            == result["entity_ids"]
            == result["traversed"]
            == result["citations"]
            == []
        )
        assert result["status"] == "complete"


@pytest.mark.parametrize(
    "updates", [{"top_k": 0}, {"max_hops": -1}, {"max_fanout": False}, {"expected_release_id": 42}]
)
def test_invalid_bounds_or_expected_release_fail_before_policy_selection(store, updates):
    _, _, scope = curated_graph(store)

    class NeverSelect:
        def select(self, *, reader):
            pytest.fail("selected policy before validating arguments")

    with GestaltReadSessionFactory(store).open(scope) as session:
        with pytest.raises(ValueError):
            retrieve("Ada", scope, reader=session.reader, ontology=NeverSelect(), **updates)


def test_scope_mismatch_fails_without_broadening_the_borrowed_reader(store):
    _, _, scope = curated_graph(store)
    with GestaltReadSessionFactory(store).open(scope) as session:
        other = scope.model_copy(update={"collection_ids": ("other",)})
        with pytest.raises(ValueError, match="differs from the borrowed"):
            retrieve("Ada", other, reader=session.reader, ontology=GraphOntologyContextProvider())


def test_mixed_approval_scope_cannot_admit_proposed_retrieval_data(store):
    _, _, scope = curated_graph(store)
    scope = scope.model_copy(
        update={"approvals": (ApprovalStatus.APPROVED, ApprovalStatus.PROPOSED)}
    )
    with GestaltReadSessionFactory(store).open(scope) as session:
        with pytest.raises(ValueError, match="approved-only"):
            retrieve("Ada", scope, reader=session.reader, ontology=GraphOntologyContextProvider())


@pytest.mark.parametrize("missing_quote", [True, False])
def test_uncitable_evidence_is_explicitly_partial_not_replaced_by_entity_ids(store, missing_quote):
    _, _, scope = curated_graph(store)
    ev = EvidenceRecord(
        evidence_id="ev",
        version_id="v2",
        visibility=visibility(),
        span=SourceSpan(
            revision_id="revision:curated",
            content=ContentReference.from_bytes(BODY),
            start=0,
            end=len(BODY) - 1,
        ),
        properties=Properties({} if missing_quote else {"quote": BODY.decode()}),
    )
    publish_evidence(store, ev)
    scope = scope.model_copy(
        update={
            "snapshot": GestaltReadSessionFactory(store).pin(
                point=scope.snapshot.point,
                graph_profile_fingerprint=scope.snapshot.graph_profile_fingerprint,
            )
        }
    )
    with GestaltReadSessionFactory(store).open(scope) as session:
        result = retrieve(
            "Ada", scope, reader=session.reader, ontology=GraphOntologyContextProvider()
        )
        assert result["status"] == "partial" and result["uncited_record_ids"] and result["gaps"]
        assert result["citations"] == []
