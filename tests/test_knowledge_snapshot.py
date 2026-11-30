"""Stage 5 acceptance: portable snapshots preserve identity and trust.

The curated graph exports to a checked-in N-Quads + manifest pair; import
rebuilds the exact in-memory records (rewritten to PROPOSED) and the pair
re-verifies. Fresh-store reconstruction proves nothing is silently promoted
and no provenance is lost.
"""

import json
from pathlib import Path

import pytest

from synirmos.core.context import ContextRequest, ResultStatus
from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import ApprovalStatus, ScopeGrant, ScopeRequest
from synirmos.core.models import GraphSettings
from synirmos.core.temporal import ReadPoint
from synirmos.retrieval.snapshots import (
    SNAPSHOT_FORMAT,
    SnapshotLimits,
    export_snapshot,
    import_snapshot,
    snapshot_manifest_fingerprint,
)
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.composition import open_graph_store, publish_items
from synirmos.storage.mappings.knowledge_import import KnowledgeImportMapper
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy
from tests.test_context import NOW
from tests.test_retrieval_policy import BODY, curated_graph

FIXTURES = Path(__file__).parent / "fixtures" / "knowledge"


@pytest.fixture
def store(tmp_path):
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        yield store


def read_full_selection(store, scope):
    with GestaltReadSessionFactory(store).open(scope) as session:
        result = session.reader.read(ContextRequest(subject_id="snapshot", scope=session.scope))
        policy = GraphOntologyContextProvider().select(reader=session.reader)
    return result, policy


def open_scope(fresh, mapper, point, approvals, *, sources, collections):
    factory = GestaltReadSessionFactory(fresh)
    pin = factory.pin(point=point, graph_profile_fingerprint=mapper.profile.fingerprint)
    grant = ScopeGrant(
        principal_id="test",
        authorization_fingerprint=json_fingerprint("p"),
        snapshot=pin,
        source_instances=tuple(sources),
        collection_ids=tuple(collections),
        approvals=approvals,
    )
    return factory.open(grant.restrict(ScopeRequest(point=point, approvals=tuple(approvals))))


def test_export_matches_checked_in_fixture_and_is_deterministic(store):
    _, _, scope = curated_graph(store)
    result, policy = read_full_selection(store, scope)
    exported = export_snapshot(result, scope=scope, policy=policy)
    assert exported.document == (FIXTURES / "snapshot.nq").read_bytes()
    stored = json.loads((FIXTURES / "snapshot.json").read_text())
    assert exported.manifest == stored
    assert exported.manifest["format"] == SNAPSHOT_FORMAT
    assert exported.manifest["snapshot_fingerprint"] == snapshot_manifest_fingerprint(
        {k: v for k, v in exported.manifest.items() if k != "snapshot_fingerprint"}
    )
    again = export_snapshot(result, scope=scope, policy=policy)
    assert again.document == exported.document and again.manifest == exported.manifest


def test_checked_in_pair_imports_and_roundtrips_exactly():
    document = (FIXTURES / "snapshot.nq").read_bytes()
    manifest = json.loads((FIXTURES / "snapshot.json").read_text())
    imported = import_snapshot(document, manifest=manifest)
    assert imported.report.original_approvals == ("approved",)
    assert imported.report.graphs
    assert {record_id for record_id, _ in imported.report.skipped_rdf_keys} <= {
        record_id
        for record_id, entry in manifest["records"].items()
        if any(label.startswith("Ontology") for label in entry["record"].get("labels", []))
        or record_id.startswith("ontology-")
    }
    assert {e.entity_id for e in imported.entities} | {
        r.relationship_id for r in imported.relationships
    } == set(manifest["records"])
    assert {e.evidence_id for e in imported.evidence} == set(manifest["evidence"])
    assert all(
        e.visibility.approval is ApprovalStatus.PROPOSED
        for e in (*imported.entities, *imported.relationships, *imported.evidence)
    )
    span = next(e.span for e in imported.evidence if e.evidence_id == "ev")
    assert span.extract(BODY) == BODY
    assert span.content.digest == manifest["evidence"]["ev"]["span"]["content"]["digest"]


def test_export_refuses_unapproved_or_incomplete_selections(store):
    _, _, scope = curated_graph(store)
    result, policy = read_full_selection(store, scope)
    denied = scope.model_copy(update={"approvals": (ApprovalStatus.PROPOSED,)})
    with pytest.raises(ValueError, match="approved-only"):
        export_snapshot(result, scope=denied, policy=policy)
    partial = result.model_copy(update={"status": ResultStatus.TRUNCATED, "continuation": "more"})
    with pytest.raises(ValueError, match="complete selection"):
        export_snapshot(partial, scope=scope, policy=policy)


def test_tampered_dataset_and_manifest_fail_closed():
    document = (FIXTURES / "snapshot.nq").read_bytes()
    manifest = json.loads((FIXTURES / "snapshot.json").read_text())
    with pytest.raises(ValueError, match="does not match"):
        import_snapshot(
            document.replace(b"record:acme>", b"record:acme-tampered>"), manifest=manifest
        )
    tampered = json.loads(json.dumps(manifest))
    tampered["ontology"]["release_fingerprint"] = "0" * 64
    with pytest.raises(ValueError, match="fingerprint"):
        import_snapshot(document, manifest=tampered)
    dropped = json.loads(json.dumps(manifest))
    dropped["records"].pop(next(iter(dropped["records"])))
    dropped["snapshot_fingerprint"] = snapshot_manifest_fingerprint(
        {k: v for k, v in dropped.items() if k != "snapshot_fingerprint"}
    )
    with pytest.raises(ValueError, match="disagrees"):
        import_snapshot(document, manifest=dropped)


def test_trig_documents_import_identically():
    import rdflib

    document = (FIXTURES / "snapshot.nq").read_bytes()
    manifest = json.loads((FIXTURES / "snapshot.json").read_text())
    graph = rdflib.Dataset()
    graph.parse(data=document, format="nquads")
    trig = graph.serialize(format="trig").encode("utf-8")
    back = import_snapshot(trig, manifest=manifest, document_format="trig")
    first = import_snapshot(document, manifest=manifest)
    assert back.entities == first.entities
    assert back.relationships == first.relationships
    assert back.evidence == first.evidence


def test_bounds_and_format_failures_are_explicit():
    document = (FIXTURES / "snapshot.nq").read_bytes()
    manifest = json.loads((FIXTURES / "snapshot.json").read_text())
    with pytest.raises(ValueError, match="unsupported snapshot format"):
        import_snapshot(document, manifest=manifest, document_format="turtle")
    with pytest.raises(ValueError, match="invalid snapshot document"):
        import_snapshot(b"not nquads at all {{{", manifest=manifest)
    with pytest.raises(ValueError, match="max_bytes"):
        import_snapshot(document, manifest=manifest, limits=SnapshotLimits(max_bytes=10))


def test_fresh_store_reconstruction_keeps_provenance_without_promotion(tmp_path):
    document = (FIXTURES / "snapshot.nq").read_bytes()
    manifest = json.loads((FIXTURES / "snapshot.json").read_text())
    imported = import_snapshot(document, manifest=manifest)
    mapper = KnowledgeImportMapper.for_records(
        manifest["snapshot_fingerprint"],
        entities=imported.entities,
        relationships=imported.relationships,
        evidence=imported.evidence,
    )
    policy = WritePolicy(
        principal_id="test",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=tuple(manifest["scope"]["source_instances"]),
        collection_ids=tuple(manifest["scope"]["collection_ids"]),
        approvals=(ApprovalStatus.PROPOSED,),
    )
    with open_graph_store(tmp_path / "fresh", profile=mapper.profile, run_id="t") as fresh:
        publish_items(
            fresh,
            mapper.project([*imported.entities, *imported.relationships, *imported.evidence]),
            mapper=mapper,
            policy=policy,
            run_id="t",
            capture_id="snapshot",
        )
        point = ReadPoint(valid_time=NOW, info_horizon=NOW)
        sources = manifest["scope"]["source_instances"]
        collections = manifest["scope"]["collection_ids"]
        with open_scope(
            fresh,
            mapper,
            point,
            (ApprovalStatus.PROPOSED,),
            sources=sources,
            collections=collections,
        ) as session:
            reread = session.reader.read(ContextRequest(subject_id="snapshot", scope=session.scope))
        assert {e.entity_id for e in reread.entities} == {e.entity_id for e in imported.entities}
        assert {e.evidence_id for e in reread.evidence} == {"ev"}
        assert all(e.visibility.approval is ApprovalStatus.PROPOSED for e in reread.entities)
        with open_scope(
            fresh,
            mapper,
            point,
            (ApprovalStatus.APPROVED,),
            sources=sources,
            collections=collections,
        ) as approved:
            empty = approved.reader.read(
                ContextRequest(subject_id="snapshot", scope=approved.scope)
            )
        assert empty.entities == () and empty.relationships == ()
