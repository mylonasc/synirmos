"""Tests for L2 large-ontology ingestion (#221): OBO 1.4, OWL/RDF existentials & Plant Ontology."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from examples.plant_ontology.baselines import FIXTURE_DIR
from examples.plant_ontology.fetch_corpus import DEFAULT_CACHE_DIR
from synirmos import KnowledgeBase, Ontology
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.parsing.enrichment import Enricher
from synirmos.processing.ontology.obo import (
    OntologyReadLimits,
    canonical_curie_id,
    import_obo_document,
)
from synirmos.processing.ontology.owl import import_owl_document
from synirmos.processing.ontology.rdf import RDFReadLimits, import_ontology_document

REPO_ROOT = Path(__file__).resolve().parents[1]
L2_NOTEBOOK = REPO_ROOT / "review-notebooks" / "L2_large_ontology_ingestion.ipynb"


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

    # Deterministic fingerprint across repeated loads
    ont2 = Ontology.load(obo_path)
    assert ont2.fingerprint == ont.fingerprint

    # Persist and reload in KnowledgeBase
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
is_transitive: true
inverse_of: part_of
"""
    imported = import_obo_document(obo)
    ont = Ontology._from_registry(imported.registry)
    assert imported.report.version == "releases/2026-01-09"
    # Obsolete term excluded from active release; active classes == 2
    assert set(ont.schema.allowed_classes) == {"onto:po_0000001", "onto:po_0000002"}
    flower = ont.tbox.active_classes["onto:po_0000001"]
    assert "blossom" in flower.aliases
    assert len(flower.scoped_synonyms) == 3
    assert flower.namespace == "plant_anatomy"
    assert flower.subsets == ("Angiosperm",)
    # External references and remote imports surfaced explicitly (never silent!)
    assert any("ignored remote import" in msg for msg in imported.report.unrecognized)
    assert any("BFO:0000040" in msg for msg in imported.report.unrecognized)
    assert any("NCBITaxon:33090" in msg for msg in imported.report.unrecognized)

    # Limits fail closed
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
  <owl:ObjectProperty rdf:about="http://purl.obolibrary.org/obo/BFO_0000050">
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
        <owl:onProperty rdf:resource="http://purl.obolibrary.org/obo/BFO_0000050"/>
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

    # Also test Turtle existential restriction opt-in (default strict still rejects blank nodes!)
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
    ont_ttl = Ontology._from_registry(imp_ttl.registry)
    f_ttl = ont_ttl.tbox.active_classes["onto:flower"]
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

    # Exercise edge-case OBO/OWL constructs & OntologyReadLimits validation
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

    # Persist and reload full Plant Ontology cleanly in KnowledgeBase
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


def test_l2_review_notebook_executes_cleanly() -> None:
    assert L2_NOTEBOOK.is_file()
    notebook = json.loads(L2_NOTEBOOK.read_text(encoding="utf-8"))
    namespace: dict[str, Any] = {}
    code_cells = [c for c in notebook["cells"] if c.get("cell_type") == "code"]
    assert len(code_cells) >= 3
    for idx, cell in enumerate(code_cells):
        source = "".join(cell.get("source", ()))
        exec(compile(source, f"{L2_NOTEBOOK.name}#cell-{idx}", "exec"), namespace)
