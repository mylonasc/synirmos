"""Stage 1 interchange tests: RDF document/manifest round-trips and equivalence.

S1-04 evidence: the Turtle document plus policy manifest reproduce the seed
registry exactly (up to RDF-unordered member order, which releases normalize),
the native GestaltDB importer accepts our documents in strict mode, and every
lossy or out-of-contract input fails closed or is explicitly reported. The v3
release/storage path is untouched (S1-05); behavior parity is covered by the
existing suite.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.native import NativeOntologyCompiler
from synirmos.processing.ontology.rdf import (
    DEFAULT_BASE_IRI,
    RDFReadLimits,
    document_canonical_hash,
    document_manifest_pair,
    import_ontology_document,
    manifest_fingerprint,
)
from synirmos.processing.ontology.seed import seed_document_ontology
from tests.test_ontology_compilation import inherited_registry

FIXTURES = Path(__file__).parent / "fixtures" / "ontology"
AT = datetime(2026, 11, 30, tzinfo=UTC)


def seed_release(version="v1", at=AT, created_by="rdf-test"):
    registry = seed_document_ontology(at=at)
    return registry, registry.release(version, at=at, created_by=created_by)


def test_export_matches_checked_in_fixture_and_is_deterministic():
    registry, _ = seed_release()
    document, manifest = document_manifest_pair(registry, version="v1")
    assert document == (FIXTURES / "document_ontology.ttl").read_bytes()
    stored = json.loads((FIXTURES / "document_ontology.policy.json").read_text())
    assert manifest == stored
    again, _ = document_manifest_pair(seed_document_ontology(at=AT), version="v1")
    assert again == document


def test_hash_and_import_use_the_same_triple_and_format_admission():
    data = (FIXTURES / "document_ontology.ttl").read_bytes()
    for read in (document_canonical_hash, import_ontology_document):
        with pytest.raises(ValueError, match="max_triples=1"):
            read(data, limits=RDFReadLimits(max_triples=1))
        with pytest.raises(ValueError, match="unsupported RDF format"):
            read(data, document_format="json-ld")


def test_parent_order_roundtrips_exactly():
    # Regression: parent order is fingerprint-relevant, but RDF cannot carry
    # it, so the manifest must — otherwise publication silently cannot reload.
    from synirmos.processing.ontology.models import OntologyClass
    from synirmos.processing.ontology.registry import OntologyRegistry

    registry = OntologyRegistry(updated_at=AT)
    for class_id in ("onto:b", "onto:a"):
        registry, _ = registry.register_class(
            OntologyClass(class_id=class_id, name=class_id), at=AT
        )
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:c", name="C", parent_ids=("onto:b", "onto:a")), at=AT
    )
    release = registry.release("v1", at=AT, created_by="t")
    document, manifest = document_manifest_pair(registry, version="v1")
    assert manifest["classes"]["onto:c"]["parent_ids"] == ["onto:b", "onto:a"]
    back = import_ontology_document(document, manifest=manifest)
    assert back.report.unrecognized == ()
    assert back.registry == registry
    assert back.registry.release("v1", at=AT, created_by="t") == release


def test_manifest_must_agree_with_document_hierarchy_and_singletons():
    from synirmos.processing.ontology.models import OntologyClass
    from synirmos.processing.ontology.registry import OntologyRegistry

    registry = OntologyRegistry(updated_at=AT)
    for class_id in ("onto:b", "onto:a"):
        registry, _ = registry.register_class(
            OntologyClass(class_id=class_id, name=class_id), at=AT
        )
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:c", name="C", parent_ids=("onto:b", "onto:a")), at=AT
    )
    document, manifest = document_manifest_pair(registry, version="v1")

    hierarchy = json.loads(json.dumps(manifest))
    hierarchy["classes"]["onto:c"]["parent_ids"] = ["onto:a"]
    hierarchy["manifest_fingerprint"] = manifest_fingerprint(
        {k: v for k, v in hierarchy.items() if k != "manifest_fingerprint"}
    )
    with pytest.raises(ValueError, match="manifest hierarchy differs"):
        import_ontology_document(document, manifest=hierarchy)

    seed_registry, _ = seed_release()
    seed_document, seed_manifest = document_manifest_pair(seed_registry, version="v1")
    clash = json.loads(json.dumps(seed_manifest))
    clash["properties"]["onto:has_chunk"]["domains"] = ["onto:person"]
    clash["manifest_fingerprint"] = manifest_fingerprint(
        {k: v for k, v in clash.items() if k != "manifest_fingerprint"}
    )
    with pytest.raises(ValueError, match="contradicts the document singleton"):
        import_ontology_document(seed_document, manifest=clash)


def test_manifest_is_bound_to_the_document():
    _, manifest = document_manifest_pair(seed_document_ontology(at=AT), version="v1")
    assert manifest["manifest_fingerprint"] == manifest_fingerprint(manifest)
    assert manifest["format"] == "synirmos-ontology-policy/1"
    assert manifest["base_iri"] == DEFAULT_BASE_IRI


def _member_key(item):
    return getattr(item, "class_id", None) or item.property_id


def test_roundtrip_reproduces_registry_members_and_release():
    registry, release = seed_release()
    document, manifest = document_manifest_pair(registry, version="v1")
    back = import_ontology_document(document, manifest=manifest)
    assert back.report.manifest_restored
    assert back.report.unrecognized == () and back.report.defaulted_names == ()
    assert {c.class_id for c in back.registry.classes} == {c.class_id for c in registry.classes}
    assert {p.property_id for p in back.registry.properties} == {
        p.property_id for p in registry.properties
    }
    assert sorted(back.registry.classes, key=_member_key) == sorted(
        registry.classes, key=_member_key
    )
    assert sorted(back.registry.properties, key=_member_key) == sorted(
        registry.properties, key=_member_key
    )
    rerelease = back.registry.release("v1", at=AT, created_by="rdf-test")
    assert rerelease == release


def test_roundtrip_preserves_hierarchy_aliases_and_lifecycle():
    # Export mirrors release(): ACTIVE members only. Retired absorbed classes
    # survive as resolvable aliases on the survivor, not as separate members;
    # registry-internal history stays out of the interchange pair (Stage 2).
    registry = inherited_registry()
    registry, merged = registry.merge_classes(("onto:person", "onto:organization"), "Actor", at=AT)
    registry, _ = registry.add_class_alias(merged.class_id, "protagonist", at=AT)
    document, manifest = document_manifest_pair(registry, version="v2", supersedes="v1")
    assert manifest["supersedes"] == "v1"
    assert "onto:person" not in manifest["classes"]
    back = import_ontology_document(document, manifest=manifest).registry
    survivor = back.lookup_class("onto:actor")
    assert {"onto:person", "onto:organization", "protagonist"} <= set(survivor.aliases)
    assert back.lookup_class("onto:person").class_id == "onto:actor"
    assert set(back.subclasses_of("onto:actor")) >= {"onto:actor", "onto:employee"}
    assert manifest["properties"]["onto:works_for"]["domains"] == ["onto:actor"]
    assert manifest["properties"]["onto:works_for"]["contextualizing"] is True


def _normalized_schema(schema):
    # RDF is unordered: member insertion order cannot round-trip, so compare
    # the admitted vocabulary and constraints order-insensitively.
    dumped = schema.model_dump(mode="json")
    dumped["allowed_classes"] = sorted(dumped["allowed_classes"])
    dumped["allowed_predicates"] = sorted(dumped["allowed_predicates"])
    return dumped


def test_compiled_schema_and_native_binding_survive_the_roundtrip():
    registry, release = seed_release()
    document, manifest = document_manifest_pair(registry, version="v1")
    back = import_ontology_document(document, manifest=manifest).registry
    other = back.release("v1", at=AT, created_by="rdf-test")
    assert _normalized_schema(compile_schema(other)) == _normalized_schema(compile_schema(release))
    first = NativeOntologyCompiler().compile(release)
    second = NativeOntologyCompiler().compile(other)
    assert _normalized_schema(second.schema) == _normalized_schema(first.schema)
    assert second.binding.extraction_only_constraints == (first.binding.extraction_only_constraints)


def test_native_strict_importer_accepts_our_documents():
    from gestaltdb.ontology.adapters.rdf import RDFDocument, import_rdf

    registry, _ = seed_release()
    document, _ = document_manifest_pair(registry, version="v1")
    result = import_rdf(
        RDFDocument(data=document, format="turtle"),
        ontology_id="urn:synirmos:ontology:",
        strict=True,
    )
    assert result.complete and result.unsupported_count == 0
    assert result.annotation_count > 0
    assert result.compile() is not None


def test_native_importer_reports_unsupported_statements_explicitly():
    from gestaltdb.ontology.adapters.rdf import (
        RDFDocument,
        RDFImportResult,
        import_rdf,
    )
    from gestaltdb.ontology.model import OntologyError

    data = (FIXTURES / "unsupported_axioms.ttl").read_bytes()
    with pytest.raises(OntologyError):
        import_rdf(
            RDFDocument(data=data, format="turtle"),
            ontology_id="urn:synirmos:ontology:",
            strict=True,
        )
    lax: RDFImportResult = import_rdf(
        RDFDocument(data=data, format="turtle"),
        ontology_id="urn:synirmos:ontology:",
        strict=False,
    )
    assert not lax.complete and lax.unsupported_count > 0 and lax.diagnostics


def test_strict_import_rejects_every_silent_loss_shape():
    registry, _ = seed_release()
    document, manifest = document_manifest_pair(registry, version="v1")

    tampered = dict(manifest)
    tampered["classes"] = dict(tampered["classes"])
    tampered["classes"]["onto:person"] = dict(tampered["classes"]["onto:person"], aliases=["human"])
    with pytest.raises(ValueError, match="fingerprint"):
        import_ontology_document(document, manifest=tampered)

    foreign = (
        document
        + b"\n<urn:elsewhere:thing> <http://www.w3.org/1999/02/22-rdf-syntax-ns#type> <http://www.w3.org/2002/07/owl#Class> .\n"
    )
    with pytest.raises(ValueError, match="outside the ontology namespace"):
        import_ontology_document(foreign)

    bnode = document + b'\n_:x <http://www.w3.org/2000/01/rdf-schema#label> "ghost" .\n'
    with pytest.raises(ValueError, match="blank nodes"):
        import_ontology_document(bnode)

    multi = (
        document + b"<urn:synirmos:ontology:has_chunk> "
        b"<http://www.w3.org/2000/01/rdf-schema#domain> "
        b"<urn:synirmos:ontology:person> .\n"
    )
    with pytest.raises(ValueError, match="contradicts disjunctive"):
        import_ontology_document(multi)

    changed = document.replace(b'owl:versionInfo "v1"', b'owl:versionInfo "v2"')
    assert manifest["document_sha256"] != document_canonical_hash(changed)
    with pytest.raises(ValueError, match="does not match this document"):
        import_ontology_document(changed, manifest=manifest)


def test_nonstrict_import_collects_instead_of_dropping():
    data = (FIXTURES / "unsupported_axioms.ttl").read_bytes()
    back = import_ontology_document(data, strict=False, at=AT)
    assert not back.report.manifest_restored
    assert len(back.report.unrecognized) >= 4
    assert back.report.version == "bad"
    assert {c.class_id for c in back.registry.classes} == {
        "onto:person",
        "onto:organization",
        "onto:employee",
    }


def test_document_only_import_reports_unconstrained_sides():
    registry, _ = seed_release()
    document, _ = document_manifest_pair(registry, version="v1")
    back = import_ontology_document(document, at=AT)
    assert set(back.report.unconstrained) == {
        "onto:mentions",
        "onto:authored_by",
        "onto:defines",
        "onto:part_of",
        "onto:related_to",
    }
    assert back.report.defaulted_names == ()


def test_bounds_and_format_failures_are_explicit():
    registry, _ = seed_release()
    document, manifest = document_manifest_pair(registry, version="v1")
    with pytest.raises(ValueError, match="unsupported RDF format"):
        import_ontology_document(document, document_format="n3", manifest=manifest)
    with pytest.raises(ValueError, match="invalid RDF document"):
        import_ontology_document(b"not turtle at all {{{", manifest=manifest)
    with pytest.raises(ValueError, match="max_bytes"):
        import_ontology_document(document, manifest=manifest, limits=RDFReadLimits(max_bytes=10))
    with pytest.raises(ValueError, match="max_triples"):
        import_ontology_document(document, manifest=manifest, limits=RDFReadLimits(max_triples=1))


def test_ntriples_documents_import_identically():
    import rdflib

    registry, release = seed_release()
    document, manifest = document_manifest_pair(registry, version="v1")
    graph = rdflib.Graph()
    graph.parse(data=document, format="turtle")
    nt = graph.serialize(format="nt").encode("utf-8")
    back = import_ontology_document(nt, document_format="nt", manifest=manifest)
    rert = back.registry.release("v1", at=AT, created_by="rdf-test")
    assert rert.fingerprint == release.fingerprint


def test_release_storage_path_is_untouched_by_interchange():
    # S1-05: the adapter must not depend on storage, runtime or extraction
    # internals — interchange stays a pure registry/document seam.
    import ast

    tree = ast.parse(
        (
            Path(__file__).parent.parent / "src" / "synirmos" / "processing" / "ontology" / "rdf.py"
        ).read_text()
    )
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    assert not {
        name
        for name in imported
        if name.startswith(("synirmos.storage", "synirmos.runtime", "synirmos.extraction"))
    }
