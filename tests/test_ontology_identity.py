"""Ontology identity declarations: round-trips, guards and compilation neutrality."""

from datetime import UTC, datetime

import pytest

from synirmos.core.attributes import DatatypeProperty
from synirmos.processing.ontology.artifacts import (
    read_release_artifact,
    validate_release,
    write_release_artifact,
)
from synirmos.processing.ontology.models import (
    ClassKey,
    OntologyClass,
    OntologyProperty,
    PropertyIdentity,
)
from synirmos.processing.ontology.native import NATIVE_MAPPING, NativeOntologyCompiler
from synirmos.processing.ontology.rdf import (
    DEFAULT_BASE_IRI,
    document_manifest_pair,
    import_ontology_document,
    manifest_fingerprint,
)
from synirmos.processing.ontology.registry import OntologyRegistry

NOW = datetime(2026, 12, 1, tzinfo=UTC)
PERSON = "onto:person"
ORG = "onto:organization"
BADGE_CLASS = "onto:badge_tag"
REPRESENTS = "onto:represents"
BADGE = "onto:badge"


def _registry(*, declared: bool) -> OntologyRegistry:
    registry = OntologyRegistry(updated_at=NOW)
    for class_id, name in ((PERSON, "Person"), (ORG, "Organization"), (BADGE_CLASS, "Badge Tag")):
        registry, _ = registry.register_class(OntologyClass(class_id=class_id, name=name), at=NOW)
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id=REPRESENTS,
            name="represents",
            domains=(PERSON,),
            ranges=(ORG,),
            identity=PropertyIdentity(inverse_functional=True) if declared else None,
        ),
        at=NOW,
    )
    registry, _ = registry.register_property(
        OntologyProperty(property_id=BADGE, name="badge", domains=(PERSON,), ranges=(BADGE_CLASS,)),
        at=NOW,
    )
    if declared:
        registry = registry.model_copy(
            update={
                "version": registry.version + 1,
                "classes": tuple(
                    item.model_copy(update={"keys": (ClassKey(properties=(BADGE,)),)})
                    if item.class_id == PERSON
                    else item
                    for item in registry.classes
                ),
            }
        )
    return registry


def test_identity_declarations_round_trip_through_the_canonical_pair():
    registry = _registry(declared=True)
    declared = registry.release("v1", at=NOW, created_by="test")
    document, manifest = document_manifest_pair(registry, version="v1")

    # Typing is document-visible; key groups never serialize as RDF lists.
    assert b"InverseFunctionalProperty" in document
    assert b"hasKey" not in document
    assert manifest["classes"][PERSON]["keys"] == [[BADGE]]
    assert manifest["properties"][REPRESENTS]["identity"] == {
        "functional": False,
        "inverse_functional": True,
    }

    imported = import_ontology_document(document, manifest=manifest)
    rebuilt = imported.registry.release("v1", at=NOW, created_by="rdf-import")
    assert rebuilt.fingerprint == declared.fingerprint
    person = next(item for item in rebuilt.classes if item.class_id == PERSON)
    assert person.keys == (ClassKey(properties=(BADGE,)),)
    represents = next(item for item in rebuilt.properties if item.property_id == REPRESENTS)
    assert represents.identity == PropertyIdentity(inverse_functional=True)


def test_manifest_identity_claims_must_match_the_document():
    registry = _registry(declared=False)
    document, manifest = document_manifest_pair(registry, version="v1")
    manifest["properties"][REPRESENTS]["identity"] = {"functional": True}
    manifest["manifest_fingerprint"] = manifest_fingerprint(manifest)
    with pytest.raises(ValueError, match="manifest identity differs from document"):
        import_ontology_document(document, manifest=manifest)


def test_key_lists_in_documents_are_rejected_not_dropped():
    document = (
        b"@prefix onto: <urn:synirmos:ontology:> .\n"
        b"@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
        b"onto:person a owl:Class ; owl:hasKey (onto:badge) .\n"
    )
    with pytest.raises(ValueError, match="not an exchange form"):
        import_ontology_document(document, base_iri=DEFAULT_BASE_IRI)


def test_key_groups_must_reference_declared_object_properties():
    registry = _registry(declared=True)
    document, manifest = document_manifest_pair(registry, version="v1")
    manifest["classes"][PERSON]["keys"] = [["onto:nope"]]
    manifest["manifest_fingerprint"] = manifest_fingerprint(manifest)
    with pytest.raises(ValueError, match="unknown key property"):
        import_ontology_document(document, manifest=manifest)


def test_identity_declarations_are_guarded_models():
    with pytest.raises(ValueError, match="empty property identity declaration"):
        PropertyIdentity()
    with pytest.raises(ValueError, match="identity signals"):
        OntologyProperty(
            property_id="onto:label",
            name="label",
            datatype=DatatypeProperty(kind="string", relation_predicates=()),
            identity=PropertyIdentity(functional=True),
        )
    with pytest.raises(ValueError, match="key properties must be distinct"):
        ClassKey(properties=(BADGE, BADGE))
    with pytest.raises(ValueError, match="key properties must be ontology property IDs"):
        ClassKey(properties=("Badge",))


def test_undeclared_members_keep_the_pre_identity_fingerprint_layout(tmp_path):
    release = _registry(declared=False).release("v1", at=NOW, created_by="test")
    assert all("keys" not in item.model_dump(mode="json") for item in release.classes)
    assert all("identity" not in item.model_dump(mode="json") for item in release.properties)
    validate_release(release)
    path = write_release_artifact(release, tmp_path / "release.json")
    assert b"identity" not in path.read_bytes() and b'"keys"' not in path.read_bytes()
    assert read_release_artifact(path) == release


def test_identity_declarations_record_without_changing_the_native_program():
    declared = NativeOntologyCompiler().compile(
        _registry(declared=True).release("v1", at=NOW, created_by="test")
    )
    plain = NativeOntologyCompiler().compile(
        _registry(declared=False).release("v1", at=NOW, created_by="test")
    )
    assert declared.native.revision_id == plain.native.revision_id
    assert (
        declared.binding.extraction_schema_fingerprint
        == plain.binding.extraction_schema_fingerprint
    )
    assert declared.binding.mapping == plain.binding.mapping == NATIVE_MAPPING
    assert (
        f"identity:inverse-functional:{REPRESENTS}" in declared.binding.extraction_only_constraints
    )
    assert f"key:{PERSON}:{BADGE}" in declared.binding.extraction_only_constraints
    assert not any(
        item.startswith(("identity:", "key:")) for item in plain.binding.extraction_only_constraints
    )
