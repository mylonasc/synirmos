"""Offline named-Horn compilation, exchange and execution example (#83)."""

import pytest
from gestaltdb.ontology import TYPE_PREDICATE
from gestaltdb.reasoning.engine import DatalogEngine
from gestaltdb.reasoning.model import Fact, ReasoningLimits

from synirmos.processing.ontology import (
    ClassGroup,
    ClassHorn,
    OntologyClass,
    OntologyDocument,
    OntologyProperty,
    OntologyRegistry,
    PropertyHorn,
    Restriction,
)
from synirmos.processing.ontology.rdf import import_ontology_document, manifest_fingerprint
from tests.test_ontology_persistence import T1


def registry():
    a, b, c, d, e, f = (f"onto:{i}" for i in "abcdef")
    p, q, r, s = (f"onto:{i}" for i in "pqrs")
    classes = {
        a: ClassHorn(
            equivalent_to=(b,),
            restrictions=(
                Restriction(kind="only", property_id=p, filler_class=c),
                Restriction(kind="has_value", property_id=q, value="entity:marker"),
                Restriction(kind="has_self", property_id=s),
            ),
        ),
        b: None,
        c: None,
        d: ClassHorn(implied_by=(ClassGroup(operator="intersection", members=(a, c)),)),
        e: ClassHorn(implied_by=(ClassGroup(operator="union", members=(a, c)),)),
        f: ClassHorn(
            restrictions=(
                Restriction(kind="from_value", property_id=q, value="entity:marker"),
                Restriction(kind="from_self", property_id=s),
            )
        ),
    }
    return OntologyRegistry(
        updated_at=T1,
        classes=tuple(OntologyClass(class_id=k, name=k, horn=v) for k, v in classes.items()),
        properties=tuple(
            OntologyProperty(
                property_id=k,
                name=k,
                horn=PropertyHorn(equivalent_to=(r,), reflexive_on=(c,)) if k == p else None,
            )
            for k in (p, q, r, s)
        ),
    )


def test_roundtrip_and_execute_named_implications():
    doc = OntologyDocument.from_registry(registry(), version="v1")
    assert doc.author() == registry()
    compiled = doc.compile(at=T1, created_by="test")
    assert compiled.binding.mapping.implementation_version == "5"
    with pytest.raises(ValueError, match="requires a scoped individual"):
        compiled.require_individuals({"alice"})
    compiled.require_individuals({"entity:marker"})

    def typed(subject, cls):
        return Fact(subject, TYPE_PREDICATE, "onto:" + cls)

    closure = DatalogEngine().evaluate(
        compiled.native.program,
        [
            typed("alice", "b"),
            typed("alice", "c"),
            Fact("alice", "onto:r", "bob"),
            Fact("val", "onto:q", "entity:marker"),
            Fact("self", "onto:s", "self"),
            Fact("other", "onto:s", "unrelated"),
        ],
        limits=ReasoningLimits(),
    )
    for fact in (
        typed("alice", "a"),
        typed("alice", "d"),
        typed("bob", "c"),
        typed("bob", "e"),
        typed("val", "f"),
        typed("self", "f"),
        Fact("alice", "onto:s", "alice"),
        Fact("alice", "onto:q", "entity:marker"),
        Fact("bob", "onto:p", "bob"),
    ):
        assert fact in closure
    for fact in (
        typed("bob", "d"),
        typed("other", "f"),
        typed("val", "a"),
        Fact("other", "onto:p", "other"),
    ):
        assert fact not in closure
    rdf = import_ontology_document(doc.document, at=T1).registry
    assert rdf.lookup_class("onto:a").horn == ClassHorn(equivalent_to=("onto:b",))
    assert rdf.lookup_property("onto:p").horn == PropertyHorn(equivalent_to=("onto:r",))


def test_named_manifest_and_references_fail_closed():
    doc = OntologyDocument.from_registry(registry(), version="v1")
    manifest = doc.manifest
    manifest["classes"]["onto:a"]["horn"]["equivalent_to"] = []
    manifest["manifest_fingerprint"] = manifest_fingerprint(manifest)
    with pytest.raises(ValueError, match="equivalence differs"):
        OntologyDocument(doc.version, doc.base_iri, doc.document, manifest)
    with pytest.raises(ValueError, match="active object properties"):
        registry().deprecate_property("onto:q", at=T1)[0].release("v2", at=T1, created_by="test")
    with pytest.raises(ValueError, match="qualified named individual"):
        Restriction(kind="has_value", property_id="onto:p", value="literal")
    with pytest.raises(ValueError, match="filler class"):
        Restriction(kind="only", property_id="onto:p")


@pytest.mark.parametrize("bundle", [False, True])
def test_pinned_named_release_survives_reopen(tmp_path, bundle):
    from synirmos.core.models import GraphSettings
    from synirmos.storage.backends.gestaltdb import GestaltGraphStore
    from synirmos.storage.mappings.ontology import load_active_release
    from synirmos.storage.mappings.ontology_bundle import OntologyBundleMapper
    from tests.test_ontology_bundle import bundle_scope_at, publish
    from tests.test_ontology_persistence import scope_at
    from tests.test_ontology_releases import write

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
        assert load_active_release(store, scope) == release
