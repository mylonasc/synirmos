"""Thematic tests for large-ontology TBox compilation, slicing, chunked persistence, and OBO/OWL/RDF import."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

import pytest

from examples.plant_ontology.baselines import build_synthetic_po_dict, load_ci_fixture
from examples.plant_ontology.fetch_corpus import DEFAULT_CACHE_DIR
from synirmos import KnowledgeBase, Ontology
from synirmos.core.graph import ApprovalStatus, Visibility
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.extraction.gliner import GlinerExtractor
from synirmos.extraction.profiles import profile_for_extractor
from synirmos.parsing.enrichment import Enricher
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.obo import (
    OntologyReadLimits,
    canonical_curie_id,
    import_obo_document,
)
from synirmos.processing.ontology.owl import import_owl_document
from synirmos.processing.ontology.rdf import RDFReadLimits, import_ontology_document
from synirmos.processing.ontology.tbox import tbox_index_for
from synirmos.retrieval.reasoning import compile_reasoning_plan, resolve_entity_types
from synirmos.storage.errors import ReadIntegrityError
from synirmos.storage.mappings.local_ontology import (
    CHUNK_LABEL,
    CHUNKED_FORMAT,
    chunk_ids_for,
    definition_writes,
    read_definition,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "plant_ontology"


def test_tbox_index_fast_compilation_and_cached_reasoning() -> None:
    ont = Ontology.from_dict(build_synthetic_po_dict(2_000))
    t0 = perf_counter()
    schema = compile_schema(ont._release)
    compile_ms = (perf_counter() - t0) * 1000.0
    assert len(schema.allowed_classes) == 2_000
    assert compile_ms < 1_000.0

    resolve_entity_types(["onto:po_0025131"], ont._release, include_subclasses=True)
    compile_reasoning_plan(ont._release, requested_relations=["PART_OF"])

    t1 = perf_counter()
    for _ in range(10):
        res = resolve_entity_types(["onto:po_0025131"], ont._release, include_subclasses=True)
        plan = compile_reasoning_plan(ont._release, requested_relations=["PART_OF"])
    per_query_ms = ((perf_counter() - t1) * 1000.0) / 10.0
    assert len(res.class_ids) > 1_000
    assert plan.requested_predicates == ("PART_OF",)
    assert per_query_ms < 2.0

    tampered = ont._release.model_copy(update={"fingerprint": "0" * 64})
    with pytest.raises(ValueError, match="fingerprint"):
        tbox_index_for(tampered)


def test_ontology_slice_and_extraction_profile_backward_compat() -> None:
    ontology: Ontology = load_ci_fixture()["ontology"]
    full_schema = ontology.schema

    base_ext = GlinerExtractor(full_schema, **ontology.vocabulary.extractor_options())
    full_profile = profile_for_extractor(base_ext, full_schema, ontology_release="po-v1")
    assert "vocabulary_fingerprint" not in full_profile.model_dump(mode="json")

    floral_slice = ontology.slice(
        class_ids=["onto:po_0000229", "onto:po_0000230", "onto:po_0009046"],
        predicate_ids=["onto:develops_from", "onto:part_of"],
        include_ancestors=True,
    )
    assert floral_slice.parent_ontology_fingerprint == ontology.fingerprint
    assert floral_slice.parent_schema_fingerprint == full_schema.fingerprint
    assert len(floral_slice.sub_schema.allowed_classes) < 15
    assert "onto:po_0000229" in floral_slice.sub_schema.allowed_classes
    assert "onto:po_0025131" in floral_slice.sub_schema.allowed_classes
    assert set(floral_slice.sub_schema.allowed_predicates) == {
        "onto:develops_from",
        "onto:part_of",
    }

    with pytest.raises(ValueError, match="Unknown or inactive"):
        ontology.slice(class_ids=["onto:nonexistent_class"])
    with pytest.raises(ValueError, match="Unknown or inactive"):
        ontology.slice(predicate_ids=["onto:nonexistent_rel"])
    assert ontology.full_slice().sub_schema == full_schema

    rich_ont = Ontology.from_dict(
        {
            "entities": {
                "Organ": {"definition": "Plant organ"},
                "Leaf": {"parents": "Organ"},
                "Stage": {"definition": "Dev stage"},
            },
            "relations": {
                "part_of": {"domain": "Organ", "range": "Organ", "transitive": True},
                "sub_part_of": {"parents": "part_of", "domain": "Leaf", "range": "Organ"},
                "occurs_in": {"domain": "Organ", "range": "Stage"},
                "indirect_part": {"chains": [["sub_part_of", "part_of"]]},
                "weight": {
                    "domain": "Organ",
                    "datatype": {"kind": "float", "relation_predicates": ["onto:part_of"]},
                },
            },
        }
    )
    tbox = rich_ont.tbox
    assert "onto:organ" in tbox.ancestors_of("onto:leaf")
    assert tbox.allowed_classes_for("onto:unknown", "domains") == ()
    with pytest.raises(ValueError, match="domains or ranges"):
        tbox.allowed_classes_for("onto:part_of", "bad")

    dr_slice = rich_ont.slice(
        class_ids=["onto:leaf"],
        predicate_ids=["onto:occurs_in"],
        include_ancestors=True,
        include_domain_range_classes=True,
    )
    assert "onto:stage" in dr_slice.sub_schema.allowed_classes
    assert "onto:occurs_in" in dr_slice.sub_schema.allowed_predicates

    pruned = rich_ont.slice(class_ids=["onto:leaf"], include_ancestors=True)
    assert "onto:occurs_in" not in pruned.sub_schema.allowed_predicates
    assert "onto:part_of" in pruned.sub_schema.allowed_predicates
    assert any(r.property_id == "onto:weight" for r in pruned.sub_schema.attribute_rules)

    all_cls_slice = rich_ont.slice(predicate_ids=["onto:part_of"])
    assert set(all_cls_slice.sub_schema.allowed_classes) == {
        "onto:organ",
        "onto:leaf",
        "onto:stage",
    }


def test_chunked_local_ontology_definition_persistence_and_integrity(tmp_path: Path) -> None:
    large_ont = Ontology.from_dict(build_synthetic_po_dict(1_500))
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    vis = Visibility(
        source_instance="local:test",
        collection_ids=("local:test:col",),
        approval=ApprovalStatus.PROPOSED,
        timing=RevisionTiming(valid=ValidInterval(start=now), observed_at=now, info_horizon=now),
    )
    writes = definition_writes(large_ont._release, vis)
    assert len(writes) >= 3
    manifest = writes[-1]
    assert manifest.properties.to_dict()["format"] == CHUNKED_FORMAT
    assert len(chunk_ids_for(manifest)) == len(writes) - 1
    assert all(CHUNK_LABEL in w.labels for w in writes[:-1])

    chunks_map = {w.entity_id: w for w in writes[:-1]}
    assert read_definition(manifest, large_ont.fingerprint, chunks=chunks_map) == large_ont._release
    bad_chunk = writes[0].model_copy(
        update={
            "properties": writes[0].properties.model_copy(
                update={"root": json.dumps({**writes[0].properties.to_dict(), "text": "tampered"})}
            )
        }
    )
    with pytest.raises(ReadIntegrityError, match="Invalid stored ontology definition"):
        read_definition(
            manifest, large_ont.fingerprint, chunks={**chunks_map, bad_chunk.entity_id: bad_chunk}
        )

    small_ont = load_ci_fixture()["ontology"]
    small_writes = definition_writes(small_ont._release, vis)
    assert len(small_writes) == 1
    assert chunk_ids_for(None) == ()
    assert chunk_ids_for(small_writes[0]) == ()
    assert read_definition(small_writes[0], small_ont.fingerprint) == small_ont._release
    with pytest.raises(ValueError, match="max_chunk_bytes"):
        definition_writes(small_ont._release, vis, max_chunk_bytes=2)
    with pytest.raises(ReadIntegrityError, match="requires its chunk records"):
        read_definition(manifest, large_ont.fingerprint, chunks=None)
    with pytest.raises(ReadIntegrityError, match="Invalid stored ontology definition"):
        read_definition(manifest, large_ont.fingerprint, chunks={})
    with pytest.raises(ReadIntegrityError, match="missing at this pin"):
        read_definition(None, large_ont.fingerprint)

    embedder = HashEmbeddings(dimension=32)
    with KnowledgeBase.open(tmp_path / "kb_chunked", ontology=large_ont, embeddings=embedder) as kb:
        out = Enricher("plant:obs", "rev:large:1")
        sec = out.entity("Section", key="s1", evidence="s1", metadata={"heading": "Intro"})
        out.native_passage(
            "Floral meristem initiates on the shoot apex.", owner=sec, locator="s1:p0"
        )
        kb.ingest(out.finish(), observed_at=now)

        obs = kb.observation("plant:obs", "rev:large:1")
        assert obs is not None and obs.ontology is not None
        assert obs.ontology.fingerprint == large_ont.fingerprint
        assert len(obs.ontology.schema.allowed_classes) == 1_500

        kb.sync_index()
        ctx = kb.retrieve("floral meristem", mode="hybrid", top_k=5, hops=0)
        assert all(CHUNK_LABEL not in ent.labels for ent in ctx.entities)


def test_ontology_load_obo_ci_slice_and_tbox_relations(tmp_path: Path) -> None:
    obo_path = FIXTURE_DIR / "po_slice.obo"
    ont, report = Ontology.import_file(obo_path)
    assert report is not None
    assert len(ont.schema.allowed_classes) == 176
    assert len(ont.schema.allowed_predicates) == 6

    tbox = ont.tbox
    assert tbox.external_id_to_class_id["PO:0009046"] == "onto:po_0009046"
    flower = tbox.active_classes["onto:po_0009046"]
    assert flower.name == "flower"
    assert flower.external_id == "PO:0009046"
    rel_pairs = {(r.predicate_id, r.target_class_id) for r in flower.relations}
    assert ("onto:part_of", "onto:po_0009049") in rel_pairs
    assert ("onto:develops_from", "onto:po_0000229") in rel_pairs
    assert tbox.relations_out["onto:po_0009046"] == flower.relations
    assert ("onto:part_of", "onto:po_0009046") in tbox.relations_in["onto:po_0009049"]
    assert Ontology.load(obo_path).fingerprint == ont.fingerprint

    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    with KnowledgeBase.open(tmp_path / "kb_obo", ontology=ont) as kb:
        out = Enricher("plant:obo", "rev:1")
        sec = out.entity("Section", key="s1", evidence="s1")
        out.native_passage("Flower develops from floral meristem.", owner=sec, locator="s1:p0")
        kb.ingest(out.finish(), observed_at=now)
        obs = kb.observation("plant:obo", "rev:1")
        assert obs is not None and obs.ontology is not None
        assert obs.ontology.fingerprint == ont.fingerprint


def test_obo_obsolete_synonyms_external_refs_and_limits() -> None:
    obo = b"""format-version: 1.2
data-version: releases/2026-01-09
import: http://purl.obolibrary.org/obo/ro.owl

[Term]
id: PO:0000001
name: flower
namespace: plant_anatomy
def: "A reproductive shoot." [POC:curators]
subset: Angiosperm
synonym: "blossom (exact)" EXACT []
synonym: "bloom (broad)" BROAD []
synonym: "flor (Spanish, exact)" EXACT Spanish []
is_a: BFO:0000040 ! external material entity
relationship: part_of PO:0000002 ! inflorescence
relationship: only_in_taxon NCBITaxon:33090 ! external taxon

[Term]
id: PO:0000002
name: inflorescence
namespace: plant_anatomy
synonym: "bloom (broad)" BROAD []

[Term]
id: PO:0000099
name: flower
is_obsolete: true

[Typedef]
id: part_of
name: part_of
is_transitive: true
inverse_of: has_part

[Typedef]
id: has_part
name: has_part
"""
    imported = import_obo_document(obo)
    ont = Ontology._from_registry(imported.registry)
    assert imported.report.version == "releases/2026-01-09"
    assert set(ont.schema.allowed_classes) == {"onto:po_0000001", "onto:po_0000002"}
    flower = ont.tbox.active_classes["onto:po_0000001"]
    assert "blossom" in flower.aliases
    assert len(flower.scoped_synonyms) == 3
    assert flower.namespace == "plant_anatomy"
    assert flower.subsets == ("Angiosperm",)
    assert any("ignored remote import" in msg for msg in imported.report.unrecognized)
    assert any("BFO:0000040" in msg for msg in imported.report.unrecognized)
    assert any("NCBITaxon:33090" in msg for msg in imported.report.unrecognized)

    with pytest.raises(ValueError, match="max_bytes"):
        import_obo_document(obo, limits=OntologyReadLimits(max_bytes=16))
    with pytest.raises(ValueError, match="max_terms"):
        import_obo_document(obo, limits=OntologyReadLimits(max_terms=1))
    assert canonical_curie_id("PO:0009046") == "onto:po_0009046"
    assert canonical_curie_id("12345") == "onto:t_12345"


def test_owl_rdfxml_and_turtle_existential_restrictions(tmp_path: Path) -> None:
    owl_xml = b"""<?xml version="1.0"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
         xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#"
         xmlns:owl="http://www.w3.org/2002/07/owl#"
         xmlns:obo="http://purl.obolibrary.org/obo/"
         xmlns:oboInOwl="http://www.geneontology.org/formats/oboInOwl#">
  <owl:Ontology rdf:about="http://purl.obolibrary.org/obo/po.owl">
    <owl:versionIRI rdf:resource="http://purl.obolibrary.org/obo/po/releases/test/po.owl"/>
    <owl:imports rdf:resource="http://purl.obolibrary.org/obo/ro.owl"/>
  </owl:Ontology>
  <owl:ObjectProperty rdf:about="http://purl.obolibrary.org/obo/BFO_000050">
    <rdf:type rdf:resource="http://www.w3.org/2002/07/owl#TransitiveProperty"/>
    <oboInOwl:shorthand>part_of</oboInOwl:shorthand>
    <rdfs:label>part_of</rdfs:label>
  </owl:ObjectProperty>
  <owl:Class rdf:about="http://purl.obolibrary.org/obo/PO_0009049">
    <oboInOwl:id>PO:0009049</oboInOwl:id>
    <rdfs:label>inflorescence</rdfs:label>
    <obo:IAO_0000115>A reproductive shoot system bearing flowers.</obo:IAO_0000115>
  </owl:Class>
  <owl:Class rdf:about="http://purl.obolibrary.org/obo/PO_0009046">
    <oboInOwl:id>PO:0009046</oboInOwl:id>
    <rdfs:label>flower</rdfs:label>
    <obo:IAO_0000115>A determinate reproductive shoot.</obo:IAO_0000115>
    <oboInOwl:hasOBONamespace>plant_anatomy</oboInOwl:hasOBONamespace>
    <oboInOwl:inSubset rdf:resource="http://purl.obolibrary.org/obo/po#Angiosperm"/>
    <oboInOwl:hasExactSynonym>blossom</oboInOwl:hasExactSynonym>
    <oboInOwl:hasRelatedSynonym>floral unit</oboInOwl:hasRelatedSynonym>
    <rdfs:subClassOf>
      <owl:Restriction>
        <owl:onProperty rdf:resource="http://purl.obolibrary.org/obo/BFO_000050"/>
        <owl:someValuesFrom rdf:resource="http://purl.obolibrary.org/obo/PO_0009049"/>
      </owl:Restriction>
    </rdfs:subClassOf>
  </owl:Class>
  <owl:Class rdf:about="http://purl.obolibrary.org/obo/PO_0009999">
    <oboInOwl:id>PO:0009999</oboInOwl:id>
    <rdfs:label>obsolete organ</rdfs:label>
    <owl:deprecated rdf:datatype="http://www.w3.org/2001/XMLSchema#boolean">true</owl:deprecated>
  </owl:Class>
</rdf:RDF>
"""
    owl_path = tmp_path / "mini_po.owl"
    owl_path.write_bytes(owl_xml)
    ont, report = Ontology.import_file(owl_path)
    assert report is not None
    assert set(ont.schema.allowed_classes) == {"onto:po_0009046", "onto:po_0009049"}
    assert "onto:part_of" in ont.schema.allowed_predicates
    flower = ont.tbox.active_classes["onto:po_0009046"]
    assert flower.external_id == "PO:0009046"
    assert flower.subsets == ("Angiosperm",)
    assert any(
        r.predicate_id == "onto:part_of" and r.target_class_id == "onto:po_0009049"
        for r in flower.relations
    )
    assert any("owl:imports" in msg for msg in report.unrecognized)

    ttl = b"""
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix po: <urn:synirmos:ontology:> .

po:flower a owl:Class ;
    rdfs:label "flower" ;
    rdfs:subClassOf [
        a owl:Restriction ;
        owl:onProperty po:part_of ;
        owl:someValuesFrom po:inflorescence
    ] .
po:inflorescence a owl:Class ; rdfs:label "inflorescence" .
po:part_of a owl:ObjectProperty ; rdfs:label "part of" .
"""
    with pytest.raises(ValueError, match="blank nodes"):
        import_ontology_document(ttl, document_format="turtle", limits=RDFReadLimits())
    imp_ttl = import_ontology_document(
        ttl,
        document_format="turtle",
        limits=RDFReadLimits(),
        allow_existential_restrictions=True,
    )
    f_ttl = Ontology._from_registry(imp_ttl.registry).tbox.active_classes["onto:flower"]
    assert any(
        r.predicate_id == "onto:part_of" and r.target_class_id == "onto:inflorescence"
        for r in f_ttl.relations
    )

    with pytest.raises(ValueError, match="Invalid OWL/RDF-XML"):
        import_owl_document(b"<not-xml")
    with pytest.raises(ValueError, match="max_bytes"):
        import_owl_document(owl_xml, limits=OntologyReadLimits(max_bytes=10))
    with pytest.raises(ValueError, match="max_terms"):
        import_owl_document(owl_xml, limits=OntologyReadLimits(max_terms=1))

    for bad in ({"max_bytes": 0}, {"max_triples": 0}, {"max_terms": 0}):
        with pytest.raises(ValueError):
            OntologyReadLimits(**bad)
    assert OntologyReadLimits().to_rdf_limits().max_bytes == 1_048_576
    assert canonical_curie_id("onto:already_valid") == "onto:already_valid"
    with pytest.raises(ValueError):
        canonical_curie_id("!!!")

    edge_obo = b"""format-version: 1.2

[Instance]
id: inst:1

[Term]
id: PO:0000010
def: unquoted def ! comment
synonym: "escaped \\"syn\\"" RELATED []

[Typedef]
id: adj
name: adjacent
def: "Adjacent relation" []
is_symmetric: true
is_a: ext_parent
inverse_of: missing_inv
"""
    edge_imp = import_obo_document(edge_obo)
    assert any("skipped stanza" in m for m in edge_imp.report.unrecognized)
    assert any("external typedef parent" in m for m in edge_imp.report.unrecognized)
    assert any("unresolved typedef inverse_of" in m for m in edge_imp.report.unrecognized)
    assert "onto:po_0000010" in edge_imp.report.defaulted_names

    edge_owl = b"""<?xml version="1.0"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
         xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#"
         xmlns:owl="http://www.w3.org/2002/07/owl#">
  <owl:Ontology rdf:about="http://example.org/test.owl">
    <owl:versionInfo>v1.0</owl:versionInfo>
  </owl:Ontology>
  <owl:ObjectProperty rdf:about="http://example.org/ns#sym_rel">
    <rdf:type rdf:resource="http://www.w3.org/2002/07/owl#SymmetricProperty"/>
    <rdfs:comment>Symmetric test relation</rdfs:comment>
  </owl:ObjectProperty>
  <owl:Class rdf:about="http://example.org/ns#cls_a">
    <rdfs:comment>Comment-only class</rdfs:comment>
    <owl:equivalentClass rdf:resource="http://example.org/ns#other"/>
    <rdfs:subClassOf rdf:resource="http://example.org/ns#ext_parent"/>
  </owl:Class>
</rdf:RDF>
"""
    owl_imp = import_owl_document(edge_owl)
    assert owl_imp.report.version == "v1.0"
    assert any("equivalentClass" in m for m in owl_imp.report.unrecognized)
    assert any("external subClassOf" in m for m in owl_imp.report.unrecognized)


def test_cached_full_plant_ontology_obo_owl_parity_when_present(tmp_path: Path) -> None:
    po_obo_path = DEFAULT_CACHE_DIR / "ontology" / "po.obo"
    po_owl_path = DEFAULT_CACHE_DIR / "ontology" / "po.owl"
    if not (po_obo_path.is_file() and po_owl_path.is_file()):
        pytest.skip("Full po.obo/po.owl cache not downloaded locally")

    limits = OntologyReadLimits.large()
    po_obo, _ = Ontology.import_file(po_obo_path, limits=limits)
    po_owl, _ = Ontology.import_file(po_owl_path, limits=limits)
    obo_classes = set(po_obo.schema.allowed_classes)
    owl_classes = set(po_owl.schema.allowed_classes)
    assert len(obo_classes) >= 1_500
    assert len(obo_classes & owl_classes) / len(obo_classes) >= 0.99

    obo_rels = {
        (c.class_id, r.predicate_id, r.target_class_id)
        for c in po_obo._release.classes
        for r in c.relations
    }
    owl_rels = {
        (c.class_id, r.predicate_id, r.target_class_id)
        for c in po_owl._release.classes
        for r in c.relations
    }
    assert len(obo_rels & owl_rels) / len(obo_rels) >= 0.99

    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    with KnowledgeBase.open(
        tmp_path / "kb_full_po", ontology=po_obo, embeddings=HashEmbeddings(dimension=32)
    ) as kb:
        out = Enricher("plant:full", "rev:1")
        sec = out.entity("Section", key="s1", evidence="s1")
        out.native_passage("Flower develops from floral meristem.", owner=sec, locator="s1:p0")
        kb.ingest(out.finish(), observed_at=now)
        obs = kb.observation("plant:full", "rev:1")
        assert obs is not None and obs.ontology is not None
        assert obs.ontology.fingerprint == po_obo.fingerprint
