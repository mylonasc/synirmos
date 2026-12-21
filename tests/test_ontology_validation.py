"""Offline example: closed-world checks on a finite, explicitly selected fact set."""

import pytest
from gestaltdb.ontology import TYPE_PREDICATE
from gestaltdb.reasoning.structural import validate_structural
from gestaltdb.reasoning.typed import TypedFact
from gestaltdb.reasoning.validation import validate

from synirmos.core.attributes import DatatypeProperty
from synirmos.core.models import GraphSettings
from synirmos.processing.ontology import (
    ClassValidation,
    CountBound,
    ExclusiveProperties,
    OntologyClass,
    OntologyDocument,
    OntologyProperty,
    OntologyRegistry,
    PropertyValidation,
)
from synirmos.processing.ontology.native import NativeOntologyCompiler
from synirmos.processing.ontology.rdf import import_ontology_document, manifest_fingerprint
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.mappings.ontology import load_active_release
from synirmos.storage.mappings.ontology_bundle import OntologyBundleMapper
from tests.test_ontology_bundle import bundle_scope_at, publish
from tests.test_ontology_persistence import T1, scope_at
from tests.test_ontology_releases import write

PERSON, PLACE, BOTH = "onto:person", "onto:place", "onto:both"
PARENT, CHILD, NAME = "onto:parent", "onto:child", "onto:name"


def registry(enabled=True):
    person = ClassValidation(
        disjoint_with=(PLACE,),
        required=(NAME,),
        cardinalities=(CountBound(property_id=PARENT, maximum=1),),
        exclusive=(ExclusiveProperties(properties=(PARENT, CHILD)),),
    )
    parent = PropertyValidation(disjoint_with=(CHILD,), irreflexive=True, functional_conflict=True)
    return OntologyRegistry(
        updated_at=T1,
        classes=(
            OntologyClass(class_id=PERSON, name="Person", validation=person if enabled else None),
            OntologyClass(class_id=PLACE, name="Place"),
            OntologyClass(class_id=BOTH, name="Both", parent_ids=(PERSON, PLACE)),
        ),
        properties=(
            OntologyProperty(
                property_id=PARENT, name="Parent", validation=parent if enabled else None
            ),
            OntologyProperty(property_id=CHILD, name="Child"),
            OntologyProperty(
                property_id=NAME,
                name="Name",
                datatype=DatatypeProperty(kind="string"),
                domains=(PERSON,),
            ),
        ),
    )


def test_validate_finite_facts_without_entailment_or_identity():
    document = OntologyDocument.from_registry(registry(), version="v1")
    assert document.author() == registry()
    compiled = document.compile(at=T1, created_by="test")
    plain = NativeOntologyCompiler().compile(
        registry(False).release("v1", at=T1, created_by="test")
    )
    assert compiled.native.revision_id == plain.native.revision_id
    assert compiled.binding.extraction_only_constraints == plain.binding.extraction_only_constraints
    assert compiled.binding.mapping.implementation_version == "4"
    assert plain.validation is None
    plan = compiled.validation
    assert plan.unsatisfiable() == (BOTH,)
    assert plan.structural.closed_classes == (PERSON,)
    facts = [
        TypedFact(TYPE_PREDICATE, ("ada", PERSON)),
        TypedFact(TYPE_PREDICATE, ("ada", PLACE)),
        TypedFact(PARENT, ("ada", "ada")),
        TypedFact(PARENT, ("ada", "bob")),
        TypedFact(CHILD, ("ada", "bob")),
    ]
    assert {v.kind for v in validate(facts, plan.consistency).violations} == {
        "disjoint-members",
        "reflexive-loop",
        "functional-conflict",
        "disjoint-properties",
    }
    assert {v.kind for v in validate_structural(facts, plan.structural).violations} == {
        "missing-required",
        "cardinality-violation",
        "exclusive-violation",
    }
    assert validate(facts, plan.consistency, max_violations=1).truncated
    assert validate_structural([facts[1]], plan.structural).clean


def test_turtle_only_restores_exactly_the_owl_subset():
    document = OntologyDocument.from_registry(registry(), version="v1")
    imported = import_ontology_document(document.document, at=T1).registry
    assert imported.lookup_class(PERSON).validation == ClassValidation(disjoint_with=(PLACE,))
    assert imported.lookup_property(PARENT).validation == PropertyValidation(
        disjoint_with=(CHILD,), irreflexive=True
    )
    assert imported.lookup_property(PARENT).identity is None


@pytest.mark.parametrize(
    "group,owner,key,value",
    [
        ("classes", PERSON, "disjoint_with", []),
        ("properties", PARENT, "irreflexive", False),
        ("properties", PARENT, "disjoint_with", []),
    ],
)
def test_manifest_cannot_contradict_owl(group, owner, key, value):
    doc = OntologyDocument.from_registry(registry(), version="v1")
    manifest = doc.manifest
    manifest[group][owner]["validation"][key] = value
    manifest["manifest_fingerprint"] = manifest_fingerprint(manifest)
    with pytest.raises(ValueError, match="validation differs"):
        OntologyDocument(doc.version, doc.base_iri, doc.document, manifest)


@pytest.mark.parametrize("bundle", [True, False])
def test_persist_validation_binding(tmp_path, bundle):
    release = registry().release("v1", at=T1, created_by="test")
    settings = GraphSettings(path=str(tmp_path / "graph"))
    with GestaltGraphStore.create(settings, run_id="t", node_indexes=("prov_run_id",)) as store:
        if bundle:
            mapper = OntologyBundleMapper()
            publish(store, release, mapper)
            scope = bundle_scope_at(store, mapper, T1, T1)
        else:
            write(store, release)
            scope = scope_at(store, T1, T1)
    with GestaltGraphStore.open(settings, run_id="read") as store:
        restored = load_active_release(store, scope)
        assert restored == release
        assert NativeOntologyCompiler().compile(restored).validation.unsatisfiable() == (BOTH,)


def test_reject_invalid_validation_declarations():
    with pytest.raises(ValueError, match="minimum exceeds"):
        CountBound(property_id=PARENT, minimum=2, maximum=1)
    with pytest.raises(ValueError, match="distinct"):
        ExclusiveProperties(properties=(PARENT, PARENT))
    with pytest.raises(ValueError, match="empty"):
        PropertyValidation()
    with pytest.raises(ValueError, match="Extra inputs"):
        ClassValidation.model_validate({"unknown": True})
    with pytest.raises(ValueError, match="review affected"):
        registry().merge_classes((PERSON, PLACE), name="Merged", at=T1)
    with pytest.raises(ValueError, match="active properties"):
        registry().deprecate_property(NAME, at=T1)[0].release("v1", at=T1, created_by="test")
