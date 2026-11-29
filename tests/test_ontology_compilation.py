"""Merge consistency, inherited extraction constraints and real native compilation."""

from itertools import product

import pytest
from pydantic import ValidationError

from synirmos.extraction.schema import ExtractionSchema
from synirmos.processing.ontology.artifacts import validate_release
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.processing.ontology.native import NativeOntologyCompiler
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.processing.ontology.seed import seed_document_ontology
from tests.test_context import NOW
from tests.test_ontology_persistence import registry_v1


def inherited_registry():
    registry = registry_v1()
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:employee", name="Employee", parent_ids=("onto:person",)),
        at=NOW,
    )
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id="onto:manages", name="Manages", parent_ids=("onto:works_for",)
        ),
        at=NOW,
    )
    return registry


def test_seed_merge_rewrites_domains_ranges_and_dependent_hierarchy():
    registry = seed_document_ontology(at=NOW)
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:employee", name="Employee", parent_ids=("onto:person",)),
        at=NOW,
    )
    original = registry.release("before", at=NOW, created_by="test")
    updated, survivor = registry.merge_classes(
        ("onto:person", "onto:organization"), "Actor", at=NOW
    )
    release = updated.release("after", at=NOW, created_by="test")
    validate_release(release)
    assert updated.lookup_class("onto:employee").parent_ids == (survivor.class_id,)
    assert {"onto:person", "onto:organization"} <= set(survivor.aliases)
    assert all(
        not {"onto:person", "onto:organization"}.intersection((*p.domains, *p.ranges))
        for p in release.properties
    )
    assert original == registry.release("before", at=NOW, created_by="test")
    assert "onto:person" in {c.class_id for c in original.classes}


def test_merging_parent_and_child_does_not_create_self_parent():
    registry = inherited_registry()
    updated, survivor = registry.merge_classes(("onto:person", "onto:employee"), "Human", at=NOW)
    assert survivor.parent_ids == ()
    validate_release(updated.release("v2", at=NOW, created_by="test"))


def test_slug_identity_collision_is_rejected_before_merge():
    registry = registry_v1()
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:new_name", name="Existing"), at=NOW
    )
    with pytest.raises(ValueError, match="ID.*already exists"):
        registry.merge_classes(("onto:person", "onto:organization"), "New Name", at=NOW)


def test_release_refuses_dangling_deprecations():
    registry, _ = seed_document_ontology(at=NOW).deprecate_class("onto:person", at=NOW)
    with pytest.raises(ValueError, match="unknown domain/range"):
        registry.release("invalid", at=NOW, created_by="test")


def test_new_properties_cannot_reference_inactive_classes_or_parents():
    registry, _ = registry_v1().deprecate_class("onto:person", at=NOW)
    with pytest.raises(ValueError, match="not active"):
        registry.register_property(
            OntologyProperty(property_id="onto:new", name="New", domains=("onto:person",)), at=NOW
        )
    registry, _ = registry_v1().deprecate_property("onto:works_for", at=NOW)
    with pytest.raises(ValueError, match="not active"):
        registry.register_property(
            OntologyProperty(property_id="onto:new", name="New", parent_ids=("onto:works_for",)),
            at=NOW,
        )


def test_property_own_id_name_and_alias_are_not_self_collisions():
    registry = OntologyRegistry(updated_at=NOW)
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id="onto:related", name="onto:related", aliases=("onto:related",)
        ),
        at=NOW,
    )
    validate_release(registry.release("v1", at=NOW, created_by="test"))
    registry, _ = registry.register_property(
        OntologyProperty(property_id="onto:other", name="Other", aliases=("onto:related",)), at=NOW
    )
    with pytest.raises(ValueError, match="alias collision"):
        registry.release("invalid", at=NOW, created_by="test")


def test_same_text_id_is_not_the_same_owner_across_class_and_property_roles():
    registry = OntologyRegistry(updated_at=NOW)
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:shared", name="Class"), at=NOW
    )
    registry, _ = registry.register_property(
        OntologyProperty(property_id="onto:shared", name="Predicate"), at=NOW
    )
    with pytest.raises(ValueError, match="alias collision"):
        registry.release("invalid", at=NOW, created_by="test")


def test_compiled_extraction_and_registry_agree_for_every_fixture_triple():
    registry = inherited_registry()
    schema = compile_schema(registry.release("v1", at=NOW, created_by="test"))
    for subject, predicate, obj in product(
        schema.allowed_classes, schema.allowed_predicates, schema.allowed_classes
    ):
        try:
            schema.check_predicate(predicate, subject, obj)
            accepted = True
        except ValueError:
            accepted = False
        assert accepted == registry.validate_triple(subject, predicate, obj)
    schema.check_predicate("onto:manages", "onto:employee", "onto:organization")
    assert registry.allowed_classes_for("missing", "domains") == ()
    with pytest.raises(ValueError, match="constraint side"):
        registry.allowed_classes_for("onto:works_for", "invalid")


def test_disjoint_inherited_constraints_forbid_all_classes_not_unconstrained():
    registry = inherited_registry()
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id="onto:org_role", name="OrganizationRole", domains=("onto:organization",)
        ),
        at=NOW,
    )
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id="onto:impossible",
            name="Impossible",
            parent_ids=("onto:works_for", "onto:org_role"),
        ),
        at=NOW,
    )
    schema = compile_schema(registry.release("v1", at=NOW, created_by="test"))
    assert "onto:impossible" in schema.domains and schema.domains.get("onto:impossible") == ()
    for cls in schema.allowed_classes:
        with pytest.raises(ValueError, match="domain excludes"):
            schema.check_predicate("onto:impossible", cls, "onto:organization")


def test_schema_maps_are_deeply_immutable_and_json_serializable():
    domains = {"p": ["Person"]}
    schema = ExtractionSchema(
        allowed_classes=("Person",), allowed_predicates=("p",), domains=domains
    )
    before = schema.fingerprint
    domains["p"].append("Injected")
    payload = schema.model_dump(mode="json")
    payload["domains"]["p"].append("Injected")
    assert schema.domains.get("p") == ("Person",) and schema.fingerprint == before
    assert ExtractionSchema.model_validate_json(schema.model_dump_json()) == schema
    with pytest.raises(ValidationError):
        schema.domains.root = "{}"
    with pytest.raises(ValidationError):
        ExtractionSchema(schema_version=1)


@pytest.mark.parametrize(
    "domains", [[], {" ": ("Person",)}, {"p": "Person"}, {"p": [None]}, {"p": [" "]}]
)
def test_invalid_schema_alternatives_fail_closed(domains):
    with pytest.raises(ValueError):
        ExtractionSchema(domains=domains)


def test_unconstrained_predicates_still_reject_unknown_classes():
    schema = ExtractionSchema(allowed_classes=("Person",), allowed_predicates=("p",))
    schema.check_predicate("p", "Person", "Person")
    with pytest.raises(ValueError, match="not in extraction schema"):
        schema.check_predicate("p", "Unknown", "Person")


def test_native_compiler_executes_hierarchy_and_singleton_axioms_with_origins():
    from gestaltdb.ontology import TYPE_PREDICATE
    from gestaltdb.reasoning.engine import DatalogEngine
    from gestaltdb.reasoning.model import Fact, ReasoningLimits

    release = inherited_registry().release("v1", at=NOW, created_by="test")
    compiled = NativeOntologyCompiler().compile(release)
    result = DatalogEngine().evaluate(
        compiled.native.program,
        [Fact("ada", TYPE_PREDICATE, "onto:employee"), Fact("ada", "onto:manages", "acme")],
        limits=ReasoningLimits(),
        collect_proofs=True,
    )
    assert Fact("ada", TYPE_PREDICATE, "onto:person") in result
    assert Fact("acme", TYPE_PREDICATE, "onto:organization") in result
    assert Fact("ada", "onto:works_for", "acme") in result
    assert compiled.native.origins
    assert compiled.binding.native_revision == compiled.native.revision_id
    assert compiled.binding.extraction_schema_fingerprint == compiled.schema.fingerprint
    assert compiled.binding.release_artifact_fingerprint.startswith("sha256:")


def test_native_domain_range_alternatives_are_explicitly_extraction_only():
    from gestaltdb.ontology import Range

    release = seed_document_ontology(at=NOW).release("v1", at=NOW, created_by="test")
    compiled = NativeOntologyCompiler().compile(release)
    assert "ranges:onto:mentions" in compiled.binding.extraction_only_constraints
    assert not any(
        isinstance(a, Range) and a.property == "onto:mentions"
        for a in compiled.native.ontology.axioms
    )
    for cls in ("onto:person", "onto:organization"):
        compiled.schema.check_predicate("onto:mentions", "onto:chunk", cls)


def test_native_cache_reuses_logic_but_exact_application_metadata_stays_bound():
    compiler = NativeOntologyCompiler()
    release = registry_v1().release("v1", at=NOW, created_by="one")
    first = compiler.compile(release)
    second = compiler.compile(release.model_copy(update={"created_by": "two"}))
    assert first.native is second.native
    assert first.binding.release_fingerprint == second.binding.release_fingerprint
    assert first.binding.release_artifact_fingerprint != second.binding.release_artifact_fingerprint
    with pytest.raises(ValueError, match="fingerprint"):
        compiler.compile(release.model_copy(update={"fingerprint": "tampered"}))
