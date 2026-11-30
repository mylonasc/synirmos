"""Stage 6 facade tests: one entry point, same guarantees, host authority."""

from dataclasses import replace
from datetime import timedelta

import pytest

from synirmos.core.context import ContextRequest
from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import ApprovalStatus
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.facade import PublishedRelease, Synirmos, TrustedAccess, demo
from synirmos.processing.ontology.document import OntologyDocument
from synirmos.processing.ontology.models import OntologyClass
from synirmos.processing.ontology.seed import seed_document_ontology
from synirmos.storage.errors import ReadIntegrityError
from synirmos.storage.mappings.document import DocumentMapper
from synirmos.storage.mappings.ontology_bundle import OntologyBundleMapper
from synirmos.storage.write_policy import WritePolicy, WritePolicyError
from tests.test_context import NOW


def policy_for(*, collections, approvals=(ApprovalStatus.APPROVED,)):
    return WritePolicy(
        principal_id="test",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=("ontology:releases", "documents:test"),
        collection_ids=tuple(collections),
        approvals=tuple(approvals),
    )


def collections():
    return (
        OntologyBundleMapper().collection_id,
        DocumentMapper("documents:test").collection_id,
    )


def access_for(*, approvals=(ApprovalStatus.APPROVED,)):
    return TrustedAccess(
        principal_id="test",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=("ontology:releases", "documents:test"),
        collection_ids=collections(),
        approvals=tuple(approvals),
    )


def point():
    return ReadPoint(valid_time=NOW, info_horizon=NOW)


def timing(*, valid=NOW, observed=NOW):
    return RevisionTiming(
        valid=ValidInterval(start=valid), observed_at=observed, info_horizon=observed
    )


def test_demo_flow_is_deterministic():
    assert demo() == demo()


def author_v1(kg, *, name="Artifact", **options):
    registry = kg.ontologies.blank(at=NOW)
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:artifact", name=name), at=NOW
    )
    return OntologyDocument.from_registry(registry, version="v1", **options)


def test_publish_ingest_retrieve_through_the_facade(tmp_path):
    with Synirmos.open(tmp_path / "kg", run_id="t") as kg:
        policy = policy_for(collections=collections())
        published = kg.ontologies.publish(author_v1(kg), at=NOW, policy=policy, run_id="t")
        assert published.activation_id == OntologyBundleMapper().release_id("v1")
        doc_id = kg.ingest_text(
            "guide",
            "Guide",
            "Ada holds the artifact.",
            source_instance="documents:test",
            policy=policy,
            run_id="t",
            timing=timing(),
            approval=ApprovalStatus.APPROVED,
        )
        assert doc_id
        with kg.session(ontology=published, access=access_for(), known_at=point()) as session:
            result = session.retrieve("Ada holds")
        assert result["status"] == "complete" and result["chunk_ids"]
        assert result["citations"]
        assert result["citations"][0]["quote"] == "Ada holds the artifact."


def test_ingest_defaults_to_proposed_and_stays_out_of_approved_reads(tmp_path):
    with Synirmos.open(tmp_path / "kg", run_id="t") as kg:
        policy = policy_for(collections=collections())
        published = kg.ontologies.publish(author_v1(kg), at=NOW, policy=policy, run_id="t")
        proposed = policy_for(
            collections=(DocumentMapper("documents:test").collection_id,),
            approvals=(ApprovalStatus.PROPOSED,),
        )
        kg.ingest_text(
            "draft",
            "Draft",
            "Unreviewed words here.",
            source_instance="documents:test",
            policy=proposed,
            run_id="t",
            timing=timing(),
        )
        with kg.session(
            ontology=published,
            access=access_for(approvals=(ApprovalStatus.PROPOSED,)),
            known_at=point(),
        ) as session:
            assert session.scope.approvals == (ApprovalStatus.PROPOSED,)
            found = session.reader.read(ContextRequest(subject_id="draft", scope=session.scope))
            assert [e.entity_id for e in found.entities if "Chunk" in e.labels]
        with kg.session(ontology=published, access=access_for(), known_at=point()) as approved:
            missing = approved.reader.read(ContextRequest(subject_id="draft", scope=approved.scope))
            assert [e.entity_id for e in missing.entities if "Chunk" in e.labels] == []


def test_gateway_roundtrips_pairs(tmp_path):
    with Synirmos.open(tmp_path / "kg", run_id="t") as kg:
        registry = kg.ontologies.blank(at=NOW)
        registry, _ = registry.register_class(
            OntologyClass(class_id="onto:artifact", name="Artifact"), at=NOW
        )
        document = OntologyDocument.from_registry(
            registry, version="v1", base_iri="urn:example:ontology:"
        )
        kg.ontologies.export(document, tmp_path / "pair", "v1")
        back = kg.ontologies.load(tmp_path / "pair", "v1")
        assert back == document
        assert back.fingerprint == document.fingerprint
        assert back.author() == registry
        assert kg.ontologies.import_document(back.document, manifest=back.manifest) == registry
        published = kg.ontologies.publish(
            back, at=NOW, policy=policy_for(collections=collections())
        )
        assert kg.select_release(access=access_for(), known_at=point()) == published


def test_seed_registry_still_loads_through_the_facade(tmp_path):
    with Synirmos.open(tmp_path / "kg", run_id="t") as kg:
        registry = seed_document_ontology(at=NOW)
        document = OntologyDocument.from_registry(registry, version="v1")
        published = kg.ontologies.publish(
            document, at=NOW, policy=policy_for(collections=collections()), run_id="t"
        )
        assert isinstance(published, PublishedRelease)
        assert (
            published.release.fingerprint
            == registry.release("v1", at=NOW, created_by="test").fingerprint
        )


def test_revisions_and_equal_native_keys_keep_exact_citations(tmp_path):
    other = "documents:another"
    later = NOW + timedelta(days=1)
    access = replace(
        access_for(),
        source_instances=(*access_for().source_instances, other),
        collection_ids=(*collections(), DocumentMapper(other).collection_id),
    )
    policy = policy_for(collections=access.collection_ids).model_copy(
        update={"source_instances": access.source_instances}
    )
    with Synirmos.open(tmp_path / "kg") as kg:
        published = kg.ontologies.publish(author_v1(kg), at=NOW, policy=policy)

        def ingest(body, source="documents:test", when=NOW):
            return kg.ingest_text(
                "guide",
                "Guide",
                body,
                source_instance=source,
                policy=policy,
                timing=timing(valid=when, observed=when),
                approval=ApprovalStatus.APPROVED,
            )

        first = ingest("Original artifact.")
        with kg.session(ontology=published, access=access, known_at=point()) as old:
            assert ingest("Original artifact.") == first
            assert ingest("Other artifact.", other) != first
            assert ingest("Revised artifact.", when=later) == first
            assert not old.retrieve("Other artifact")["chunk_ids"]
            [original] = old.retrieve("Original artifact")["citations"]
            assert original["quote"] == "Original artifact."
        new_point = ReadPoint(valid_time=later, info_horizon=later)
        with kg.session(ontology=published, access=access, known_at=new_point) as current:
            [revised] = current.retrieve("Revised artifact")["citations"]
            [independent] = current.retrieve("Other artifact")["citations"]
        assert revised["quote"] == "Revised artifact."
        assert independent["quote"] == "Other artifact."
        assert len({r["evidence_id"] for r in (original, revised, independent)}) == 3


def test_ingest_visibility_uses_one_target_collection_and_denial_commits_nothing(tmp_path):
    unrelated = replace(access_for(), collection_ids=(collections()[0],))
    with Synirmos.open(tmp_path / "kg") as kg:
        policy = policy_for(collections=collections())
        published = kg.ontologies.publish(author_v1(kg), at=NOW, policy=policy)

        def ingest(key, policy):
            return kg.ingest_text(
                key,
                "Guide",
                "Artifact evidence.",
                source_instance="documents:test",
                policy=policy,
                timing=timing(),
                approval=ApprovalStatus.APPROVED,
            )

        with kg.session(ontology=published, access=access_for(), known_at=point()) as before:
            commit = before.scope.snapshot
        with pytest.raises(WritePolicyError):
            ingest("denied", policy_for(collections=unrelated.collection_ids))
        with kg.session(ontology=published, access=access_for(), known_at=point()) as after:
            assert after.scope.snapshot == commit
        ingest("allowed", policy)
        with kg.session(ontology=published, access=access_for(), known_at=point()) as session:
            found = session.reader.read(ContextRequest(subject_id="guide", scope=session.scope))
            [evidence] = found.evidence
            assert evidence.visibility.collection_ids == (collections()[1],)
        with kg.session(ontology=published, access=unrelated, known_at=point()) as session:
            found = session.reader.read(ContextRequest(subject_id="guide", scope=session.scope))
            assert not found.evidence
            assert not session.retrieve("Artifact evidence")["citations"]


def test_source_observation_and_release_publication_do_not_backdate_knowledge(tmp_path):
    later = NOW + timedelta(days=1)
    latest = ReadPoint(valid_time=later, info_horizon=later)
    old_horizon = ReadPoint(valid_time=later, info_horizon=NOW)
    with Synirmos.open(tmp_path / "kg") as kg:
        policy = policy_for(collections=collections())
        old_pair = author_v1(kg)
        release = kg.ontologies.publish(old_pair, at=NOW, policy=policy)
        new_pair = OntologyDocument.from_registry(old_pair.author(), version="v2", supersedes="v1")
        published = kg.ontologies.publish(new_pair, at=later, policy=policy)
        assert published.release.created_at == later
        assert kg.select_release(access=access_for(), known_at=old_horizon) == release
        assert kg.select_release(access=access_for(), known_at=latest) == published
        kg.ingest_text(
            "guide",
            "Guide",
            "Later observation.",
            source_instance="documents:test",
            policy=policy,
            timing=timing(valid=NOW, observed=later),
            approval=ApprovalStatus.APPROVED,
        )
        with kg.session(ontology=release, access=access_for(), known_at=old_horizon) as session:
            assert not session.retrieve("Later observation")["citations"]
        with kg.session(ontology=release, access=access_for(), known_at=latest) as session:
            [citation] = session.retrieve("Later observation")["citations"]
            assert citation["quote"] == "Later observation."


def test_session_rejects_a_different_release_with_the_same_activation_id(tmp_path):
    policy = policy_for(collections=collections())
    with Synirmos.open(tmp_path / "one") as kg:
        first = kg.ontologies.publish(author_v1(kg), at=NOW, policy=policy)
    with Synirmos.open(tmp_path / "two") as kg:
        second = kg.ontologies.publish(author_v1(kg, name="Other"), at=NOW, policy=policy)
        assert first.activation_id == second.activation_id and first.release != second.release
        with kg.session(ontology=first, access=access_for(), known_at=point()) as session:
            with pytest.raises(ReadIntegrityError, match="expected exact release"):
                session.retrieve("Artifact")


def test_open_does_not_replace_an_unrecognized_directory(tmp_path):
    marker = tmp_path / "keep.txt"
    marker.write_text("unrelated", encoding="utf-8")
    with pytest.raises(ValueError, match="missing GestaltDB manifest"), Synirmos.open(tmp_path):
        pytest.fail("opened an unrelated directory")
    assert marker.read_text(encoding="utf-8") == "unrelated"
