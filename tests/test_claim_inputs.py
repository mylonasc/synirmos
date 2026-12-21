"""Typed and signed claim inputs from ontology through reviewed LMDB publication."""

import pytest

from synirmos.core.attributes import DatatypeProperty
from synirmos.core.context import ContextRequest
from synirmos.core.extraction import ClaimFrame, ClaimPolarity, ExtractionCandidates
from synirmos.core.graph import Properties
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.extraction.validation import validate_proposal
from synirmos.processing.ontology.document import OntologyDocument
from synirmos.processing.ontology.rdf import manifest_fingerprint
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.retrieval.retriever import retrieve
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.point_reasoning import GestaltPointReasoningSession
from synirmos.storage.readers import GestaltReadSessionFactory
from tests.test_publication import NOW, PRIORITY, WORKS, _scope, build, publish_corpus


def test_datatype_roundtrip_and_manifest_range_agreement():
    release, schema, *_ = build(with_attributes=True)
    registry = OntologyRegistry(
        classes=release.classes, properties=release.properties, updated_at=NOW
    )
    doc = OntologyDocument.from_registry(registry, version="v1")
    assert b"owl:DatatypeProperty" in doc.document and b"xsd:integer" in doc.document
    compiled = doc.compile(at=NOW, created_by="test")
    assert compiled.schema == schema and PRIORITY not in schema.allowed_predicates
    assert f"datatype:{PRIORITY}" in compiled.binding.extraction_only_constraints
    forged = doc.manifest
    forged["properties"][PRIORITY]["datatype"]["kind"] = "boolean"
    forged["manifest_fingerprint"] = manifest_fingerprint(forged)
    with pytest.raises(ValueError, match="datatype range differs"):
        OntologyDocument(doc.version, doc.base_iri, doc.document, forged)


@pytest.mark.parametrize(
    "properties",
    [
        Properties({PRIORITY: True}),
        Properties({PRIORITY: 1.5}),
        Properties({"review_decision_id": "spoof"}),
        Properties({"onto:undeclared": "value"}),
    ],
)
def test_typed_attributes_reject_wrong_types_and_provenance_keys(properties):
    _, schema, captured, _, _, operation = build(with_attributes=True)
    proposal = CapitalizedMentionFake(schema).propose(operation, run_id="test")
    (relation,) = proposal.relations
    proposal = proposal.model_copy(
        update={"relations": (relation.model_copy(update={"attributes": properties}),)}
    )
    valid, gaps = validate_proposal(proposal, schema, captured.data)
    assert not valid.relations and gaps[0].code == "extraction-schema-violation"


def test_literal_kinds_and_frame_identity():
    date = DatatypeProperty(kind="datetime")
    date.check_value("2026-11-28T00:00:00Z")
    with pytest.raises(ValueError):
        date.check_value("2026-11-28T00:00:00")
    enum = DatatypeProperty(kind="string", enum_values=("pending", "done"))
    enum.check_value("done")
    with pytest.raises(ValueError, match="enumeration"):
        enum.check_value("unknown")
    frame = ClaimFrame(epistemic_world="alice:belief", holder_agent_id="alice")
    with pytest.raises(ValueError, match="distinct epistemic world"):
        ClaimFrame(holder_agent_id="alice")
    assert frame.statement_id("a", WORKS, "b", ClaimPolarity.NEGATIVE) != ClaimFrame().statement_id(
        "a", WORKS, "b", ClaimPolarity.NEGATIVE
    )


def test_reviewed_typed_and_signed_fields_roundtrip_without_positive_traversal(tmp_path):
    for store, _, staging, staged_id, _, _, captured, _, mappers in publish_corpus(
        tmp_path, with_claim_fields=True
    ):
        stage = staging.get(staged_id)["candidates"]
        assert ExtractionCandidates.model_validate_json(stage.model_dump_json()) == stage
        assert stage.relations[0].holder_agent_id == "alice"
        scope = _scope(store, mappers, ontology_release=mappers[1].release_id("v1"))
        with GestaltReadSessionFactory(store).open(scope) as session:
            reader = session.reader
            context = reader.read(ContextRequest(subject_id="typed", scope=scope))
            edge = next(r for r in context.relationships if r.predicate_id == WORKS)
            assert (
                edge.properties.to_dict().items()
                >= {
                    "polarity": "negative",
                    "epistemic_world": "alice:belief",
                    "holder_agent_id": "alice",
                    "attributes": {PRIORITY: 7},
                }.items()
            )
            assert next(
                e for e in context.entities if e.entity_id == edge.source_id
            ).properties.to_dict()["attributes"] == {PRIORITY: 2}
            provider = GraphOntologyContextProvider()
            assert not retrieve("Ada", scope, reader=reader, ontology=provider)["traversed"]
            point = GestaltPointReasoningSession(
                reader, provider, frozen_reads={captured.revision.revision_id: captured.data}
            )
            assert point.evaluate(predicate=WORKS).observed == ()
