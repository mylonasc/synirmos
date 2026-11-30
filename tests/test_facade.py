"""Stage 6 facade tests: one entry point, same guarantees, host authority."""

from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import ApprovalStatus
from synirmos.core.temporal import ReadPoint
from synirmos.facade import PublishedRelease, Synirmos, TrustedAccess, demo
from synirmos.processing.ontology.document import OntologyDocument
from synirmos.processing.ontology.models import OntologyClass
from synirmos.processing.ontology.seed import seed_document_ontology
from synirmos.storage.mappings.document import DocumentMapper
from synirmos.storage.mappings.ontology_bundle import OntologyBundleMapper
from synirmos.storage.write_policy import WritePolicy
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


def test_demo_flow_is_deterministic():
    assert demo() == demo()


def author_v1(kg):
    registry = kg.ontologies.blank(at=NOW)
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:artifact", name="Artifact"), at=NOW
    )
    return OntologyDocument.from_registry(registry, version="v1")


def test_publish_ingest_retrieve_through_the_facade(tmp_path):
    with Synirmos.open(tmp_path / "kg", run_id="t") as kg:
        policy = policy_for(collections=collections())
        published = kg.ontologies.publish(author_v1(kg), policy=policy, run_id="t")
        assert published.activation_id == OntologyBundleMapper().release_id("v1")
        doc_id = kg.ingest_text(
            "guide",
            "Guide",
            "Ada holds the artifact.",
            source_instance="documents:test",
            policy=policy,
            run_id="t",
            at=point(),
            approval=ApprovalStatus.APPROVED,
        )
        assert doc_id
        with kg.session(ontology=published, access=access_for(), known_at=point()) as session:
            result = session.retrieve("Ada holds")
        assert result["status"] == "complete" and result["chunk_ids"]
        assert result["citations"]
        assert result["citations"][0]["evidence_id"].startswith("ev:guide:")


def test_ingest_defaults_to_proposed_and_stays_out_of_approved_reads(tmp_path):
    with Synirmos.open(tmp_path / "kg", run_id="t") as kg:
        policy = policy_for(collections=collections())
        published = kg.ontologies.publish(author_v1(kg), policy=policy, run_id="t")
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
            at=point(),
        )
        with kg.session(
            ontology=published,
            access=access_for(approvals=(ApprovalStatus.PROPOSED,)),
            known_at=point(),
        ) as session:
            from synirmos.core.context import ContextRequest

            assert session.scope.approvals == (ApprovalStatus.PROPOSED,)
            found = session.reader.read(ContextRequest(subject_id="draft", scope=session.scope))
            assert [e.entity_id for e in found.entities if "Chunk" in e.labels]
        with kg.session(ontology=published, access=access_for(), known_at=point()) as approved:
            from synirmos.core.context import ContextRequest as ReadRequest

            missing = approved.reader.read(ReadRequest(subject_id="draft", scope=approved.scope))
            assert [e.entity_id for e in missing.entities if "Chunk" in e.labels] == []


def test_gateway_roundtrips_pairs(tmp_path):
    with Synirmos.open(tmp_path / "kg", run_id="t") as kg:
        registry = kg.ontologies.blank(at=NOW)
        registry, _ = registry.register_class(
            OntologyClass(class_id="onto:artifact", name="Artifact"), at=NOW
        )
        document = OntologyDocument.from_registry(registry, version="v1")
        kg.ontologies.export(document, tmp_path / "pair", "v1")
        back = kg.ontologies.load(tmp_path / "pair", "v1")
        assert back == document
        assert back.fingerprint == document.fingerprint
        assert kg.ontologies.import_document(back.document, manifest=back.manifest) == registry


def test_seed_registry_still_loads_through_the_facade(tmp_path):
    with Synirmos.open(tmp_path / "kg", run_id="t") as kg:
        registry = seed_document_ontology(at=NOW)
        document = OntologyDocument.from_registry(registry, version="v1")
        published = kg.ontologies.publish(
            document, policy=policy_for(collections=collections()), run_id="t"
        )
        assert isinstance(published, PublishedRelease)
        assert (
            published.release.fingerprint
            == registry.release("v1", at=NOW, created_by="test").fingerprint
        )
