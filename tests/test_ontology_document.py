"""Stage 2 consolidation tests: canonical document, declarative seed, projections.

S2-03 equivalence is pinned to the programmatic seed's recorded fingerprints:
release `586112d2…`, registry version 15, schema `sha256:a095…`. Any drift in
the declarative resources fails here before it can reach a release.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.document import OntologyDocument, load_seed_document
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty, PropertyEntailment
from synirmos.processing.ontology.rdf import (
    DEFAULT_BASE_IRI,
    document_canonical_hash,
    manifest_fingerprint,
)
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.processing.ontology.seed import seed_document_ontology

AT = datetime(2026, 11, 30, tzinfo=UTC)
RELEASE_FINGERPRINT = "586112d2ab8310adb094c361834a20177975c5ee8b7eb08e8a405f185e0262e9"
SCHEMA_FINGERPRINT = "sha256:a0954dca3b081c5322724495545cdbf62a4d798be145a699c0006b10406bd498"
PACKAGE_RESOURCES = (
    Path(__file__).parent.parent / "src" / "synirmos" / "processing" / "ontology" / "resources"
)
TEST_FIXTURES = Path(__file__).parent / "fixtures" / "ontology"


def test_seed_resources_match_the_interchange_fixtures():
    assert (PACKAGE_RESOURCES / "seed_ontology.ttl").read_bytes() == (
        TEST_FIXTURES / "document_ontology.ttl"
    ).read_bytes()
    assert json.loads((PACKAGE_RESOURCES / "seed_ontology.policy.json").read_text()) == (
        json.loads((TEST_FIXTURES / "document_ontology.policy.json").read_text())
    )


def test_declarative_seed_reproduces_the_pinned_programmatic_seed():
    registry = seed_document_ontology(at=AT)
    assert isinstance(registry, OntologyRegistry)
    assert registry.version == 15
    release = registry.release("v1", at=AT, created_by="seed")
    assert release.fingerprint == RELEASE_FINGERPRINT
    assert compile_schema(release).fingerprint == SCHEMA_FINGERPRINT
    assert seed_document_ontology(at=AT).release("v1", at=AT, created_by="seed") == release


def test_seed_loader_honors_the_caller_clock():
    later = datetime(2027, 1, 1, tzinfo=UTC)
    assert seed_document_ontology(at=later).updated_at == later


def test_read_rejects_a_tampered_pair(tmp_path):
    document = load_seed_document()
    document.write(tmp_path, "seed")
    ttl = tmp_path / "seed.ttl"
    ttl.write_text(
        ttl.read_text(encoding="utf-8").replace('owl:versionInfo "v1"', 'owl:versionInfo "v2"')
    )
    with pytest.raises(ValueError, match="does not match"):
        OntologyDocument.read(tmp_path, "seed")


def test_document_pair_identity_is_deterministic_and_covers_both_artifacts():
    first, second = load_seed_document(), load_seed_document()
    assert first.fingerprint == second.fingerprint
    assert first.document == second.document and first.manifest == second.manifest
    assert first.version == "v1" and first.base_iri == DEFAULT_BASE_IRI


def test_document_write_read_roundtrip(tmp_path):
    document = load_seed_document()
    ttl_path, manifest_path = document.write(tmp_path, "seed")
    assert ttl_path.exists() and manifest_path.exists()
    back = OntologyDocument.read(tmp_path, "seed")
    assert back == document
    assert back.fingerprint == document.fingerprint


def test_public_manifest_and_constructor_input_are_detached(tmp_path):
    seed = load_seed_document()
    source = seed.manifest
    document = OntologyDocument(seed.version, seed.base_iri, seed.document, source)
    source["classes"].clear()
    result = document.manifest
    result["class_order"].clear()
    result["classes"].clear()
    assert document.manifest == seed.manifest
    assert document.fingerprint == seed.fingerprint
    document.write(tmp_path, "pair")
    assert OntologyDocument.read(tmp_path, "pair") == seed


def test_document_constructor_verifies_metadata_and_rdf_agreement():
    seed = load_seed_document()
    with pytest.raises(ValueError, match="metadata does not match"):
        OntologyDocument("v2", seed.base_iri, seed.document, seed.manifest)
    manifest = seed.manifest
    changed = seed.document.replace(b'owl:versionInfo "v1"', b'owl:versionInfo "v2"')
    manifest["document_sha256"] = document_canonical_hash(changed)
    manifest["manifest_fingerprint"] = manifest_fingerprint(manifest)
    with pytest.raises(ValueError, match="version does not match"):
        OntologyDocument(seed.version, seed.base_iri, changed, manifest)


def test_release_projection_is_deterministic():
    document = load_seed_document()
    one = document.release(at=AT, created_by="doc-test")
    two = document.release(at=AT, created_by="doc-test")
    assert one == two
    assert one.fingerprint == RELEASE_FINGERPRINT


def test_author_mutate_freeze_lifecycle():
    document = load_seed_document()
    builder = document.author()
    builder, _ = builder.register_class(
        OntologyClass(class_id="onto:instrument", name="Instrument"), at=AT
    )
    child = OntologyDocument.from_registry(builder, version="v2", supersedes="v1")
    assert child.supersedes == "v1"
    assert child.fingerprint != document.fingerprint
    parent_release = document.release(at=AT, created_by="doc-test")
    child_release = child.release(at=AT, created_by="doc-test")
    assert "onto:instrument" in {c.class_id for c in child_release.classes}
    assert "onto:instrument" not in {c.class_id for c in parent_release.classes}
    assert child_release.version == "v2" and child_release.supersedes == "v1"


def test_compile_from_document_matches_the_direct_path():
    from tests.test_ontology_rdf import _normalized_schema

    document = load_seed_document()
    direct = seed_document_ontology(at=AT).release("v1", at=AT, created_by="doc-test")
    compiled = document.compile(at=AT, created_by="doc-test")
    assert compiled.schema.fingerprint == compile_schema(direct).fingerprint
    assert _normalized_schema(compiled.schema) == _normalized_schema(
        compile_schema(document.release(at=AT, created_by="doc-test"))
    )
    assert compiled.binding.release_fingerprint == RELEASE_FINGERPRINT
    assert compiled.binding.extraction_schema_fingerprint == SCHEMA_FINGERPRINT


def test_property_entailment_round_trips_and_executes(tmp_path):
    from gestaltdb.reasoning.engine import DatalogEngine
    from gestaltdb.reasoning.model import Fact, ReasoningLimits

    registry = OntologyRegistry(updated_at=AT)
    follows = OntologyProperty(property_id="onto:follows", name="Follows")
    precedes = OntologyProperty(
        property_id="onto:precedes",
        name="Precedes",
        entailment=PropertyEntailment(transitive=True, inverse_of=follows.property_id),
    )
    conflicts = OntologyProperty(
        property_id="onto:conflicts",
        name="Conflicts",
        entailment=PropertyEntailment(symmetric=True),
    )
    for prop in (follows, precedes, conflicts):
        registry, _ = registry.register_property(prop, at=AT)
    document = OntologyDocument.from_registry(registry, version="v1")
    document.write(tmp_path, "plot")
    loaded = OntologyDocument.read(tmp_path, "plot")
    assert loaded == document and loaded.author() == registry
    assert all(
        token in document.document
        for token in (b"owl:TransitiveProperty", b"owl:SymmetricProperty", b"owl:inverseOf")
    )
    compiled = loaded.compile(at=AT, created_by="test")
    result = DatalogEngine().evaluate(
        compiled.native.program,
        [
            Fact("a", precedes.property_id, "b"),
            Fact("b", precedes.property_id, "c"),
            Fact("a", conflicts.property_id, "b"),
        ],
        limits=ReasoningLimits(),
    )
    assert Fact("a", precedes.property_id, "c") in result
    assert Fact("c", follows.property_id, "a") in result
    assert Fact("b", conflicts.property_id, "a") in result
    assert compiled.binding.mapping.implementation_version == "2"

    contradicted = document.manifest
    contradicted["properties"][precedes.property_id]["entailment"]["transitive"] = False
    contradicted["manifest_fingerprint"] = manifest_fingerprint(contradicted)
    with pytest.raises(ValueError, match="entailment differs from document"):
        OntologyDocument(document.version, document.base_iri, document.document, contradicted)


def test_property_entailment_rejects_unknown_inverse_and_empty_declarations():
    with pytest.raises(ValueError, match="empty property entailment"):
        PropertyEntailment()
    with pytest.raises(ValueError, match="must be an ontology property ID"):
        PropertyEntailment(inverse_of="external")
    with pytest.raises(ValueError, match="Extra inputs"):
        PropertyEntailment.model_validate({"symmetric": True, "unknown": True})
    registry = OntologyRegistry(
        updated_at=AT,
        properties=(
            OntologyProperty(
                property_id="onto:precedes",
                name="Precedes",
                entailment=PropertyEntailment(inverse_of="onto:missing"),
            ),
        ),
    )
    with pytest.raises(ValueError, match="unknown inverse property"):
        registry.release("v1", at=AT, created_by="test")
