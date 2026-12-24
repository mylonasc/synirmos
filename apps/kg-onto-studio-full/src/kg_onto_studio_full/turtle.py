"""Map a bounded Turtle draft to Synirmos's existing ontology contracts."""

import json
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit

from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.document import OntologyDocument
from synirmos.processing.ontology.rdf import (
    DEFAULT_BASE_IRI,
    RDFReadLimits,
    import_ontology_document,
)

from .demo import ONTOLOGY
from .workspace import ACTOR, Workbench, now

TEMPLATE = """@prefix onto: <urn:synirmos:ontology:> .
@prefix rdf:  <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix owl:  <http://www.w3.org/2002/07/owl#> .

# Terms used by the North Observatory walkthrough.
onto:person a rdfs:Class ;
    rdfs:label "Person" ; rdfs:comment "A named person." .
onto:organization a rdfs:Class ;
    rdfs:label "Organization" ; rdfs:comment "A named institution." .
onto:method a rdfs:Class ;
    rdfs:label "Method" ; rdfs:comment "A named research technique." .

onto:works_for a rdf:Property ;
    rdfs:label "works for" ; rdfs:comment "The person works for the organization." ;
    rdfs:domain onto:person ; rdfs:range onto:organization ;
    owl:inverseOf onto:employs .
onto:employs a rdf:Property ;
    rdfs:label "employs" ; rdfs:comment "The organization employs the person." ;
    rdfs:domain onto:organization ; rdfs:range onto:person .
"""
TEMPLATE += """
# Additional domain vocabulary for the four-chapter field report.
onto:dataset a rdfs:Class ;
    rdfs:label "Dataset" ; rdfs:comment "A named collection of data." .
"""
for prop in ONTOLOGY["properties"][2:]:
    TEMPLATE += (
        f"\n{prop['property_id']} a rdf:Property ;\n"
        f'    rdfs:label "{prop["name"]}" ; rdfs:comment "{prop["definition"]}" ;\n'
        f"    rdfs:domain {prop['domains'][0]} ; rdfs:range {prop['ranges'][0]} .\n"
    )


def template() -> dict:
    return {
        "text": TEMPLATE,
        "base_iri": DEFAULT_BASE_IRI,
        "traversal": [p["property_id"] for p in ONTOLOGY["properties"] if p.get("contextualizing")],
    }


ASSETS = Path(__file__).resolve().parent / "assets"


def drammar_template() -> dict:
    """Return the bundled Drammar narrative preset as an editor-ready draft.

    The Turtle graph and its verified companion manifest are the exported pair
    from `examples/drammar_sherlock/drammar_ontology.py` (see
    `assets/README.md`). No traversal override is sent: the manifest restores
    the example's own `contextualizing` traversal flags member-exactly.
    """

    manifest = json.loads((ASSETS / "drammar.policy.json").read_text(encoding="utf-8"))
    return {
        "text": (ASSETS / "drammar.ttl").read_text(encoding="utf-8"),
        "base_iri": manifest["base_iri"],
        "manifest": manifest,
        "version_hint": manifest["release_version"],
    }


def draft(w: Workbench, data, *, publish: bool = False) -> dict:
    at = now()
    base = data.base_iri
    parsed = urlsplit(base)
    if (
        parsed.scheme not in {"http", "https", "urn"}
        or (parsed.scheme in {"http", "https"} and not parsed.hostname)
        or not base.endswith(("#", "/", ":"))
        or any(c.isspace() or c in '<>"{}' for c in base)
    ):
        raise ValueError("Namespace must be an absolute HTTP(S) IRI or URN ending in #, / or :")
    try:
        imported = import_ontology_document(
            data.text.encode("utf-8"),
            base_iri=base,
            manifest=data.manifest,
            limits=RDFReadLimits(max_bytes=256_000, max_triples=4096),
            at=at,
        )
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(
            "Invalid Turtle policy manifest; use the matching exported JSON file"
        ) from exc
    registry = imported.registry
    if not registry.classes:
        raise ValueError("Declare at least one class in the selected namespace")
    if data.traversal is not None:
        if len(set(data.traversal)) != len(data.traversal):
            raise ValueError("Traversal predicate IDs must be unique")
        if set(data.traversal) - {p.property_id for p in registry.properties if p.datatype is None}:
            raise ValueError("Traversal entries must be declared object property IDs (onto:…)")
        registry = registry.model_copy(
            update={
                "properties": tuple(
                    p.model_copy(update={"contextualizing": p.property_id in data.traversal})
                    for p in registry.properties
                )
            }
        )
    supersedes = w.get("release", data.supersedes)["version"] if data.supersedes else None
    artifact = OntologyDocument.from_registry(
        registry,
        version=data.version,
        base_iri=base,
        supersedes=supersedes,
    )
    if publish:
        return w.publish_artifact(artifact, at)
    release = artifact.release(at=at, created_by=ACTOR)
    return {
        "draft": {
            "version": data.version,
            "classes": release.classes,
            "properties": release.properties,
            "supersedes": data.supersedes,
        },
        "schema": compile_schema(release),
        "report": asdict(imported.report),
    }
