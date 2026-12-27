"""Canonical RDF interchange: registry to (Turtle document + policy manifest) and back.

Follows INV-02 option 3: the Turtle document carries the native-admissible
semantic subset (classes, properties, hierarchy, singleton domain/range,
identity-property typing, annotations); the sibling JSON manifest carries
aliases, lifecycle metadata, HasKey groups and extraction-only alternatives,
bound to the document by SHA-256. Published releases persist this verified pair
through the v4 bundle mapper (``storage/mappings/ontology_bundle.py``).

The native GestaltDB importer accepts the emitted documents in strict mode;
it counts annotations but does not preserve them, which is exactly why the
manifest exists. Parsing here is bounded (byte/triple caps, no remote fetch,
no import resolution) and fails closed on anything unrecognized in strict
mode — loss is always explicit, never silent.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime

from ...core.attributes import DatatypeProperty
from ...core.contracts import json_fingerprint
from ...core.models import ensure_utc
from .models import (
    ClassKey,
    ClassValidation,
    OntologyClass,
    OntologyClassRelation,
    OntologyProperty,
    OntologyStatus,
    PropertyChainDeclaration,
    PropertyEntailment,
    PropertyIdentity,
    PropertyValidation,
)
from .named import ClassHorn, PropertyHorn
from .registry import OntologyRegistry

__all__ = [
    "DEFAULT_BASE_IRI",
    "MANIFEST_FORMAT",
    "ImportedOntology",
    "ImportReport",
    "RDFReadLimits",
    "document_canonical_hash",
    "document_manifest_pair",
    "export_ontology_document",
    "export_policy_manifest",
    "graph_canonical_hash",
    "import_ontology_document",
    "manifest_fingerprint",
]

#: Canonical default `onto:*` <-> IRI base URN (INV-02). URNs are absolute IRIs
#: (accepted by GestaltDB's native importer), claim no DNS namespace, and are
#: never dereferenced. `onto:*` IDs stay verbatim; nothing is derived from IRIs.
DEFAULT_BASE_IRI = "urn:synirmos:ontology:"

MANIFEST_FORMAT = "synirmos-ontology-policy/1"

_RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
_RDFS = "http://www.w3.org/2000/01/rdf-schema#"
_OWL = "http://www.w3.org/2002/07/owl#"
_XSD = "http://www.w3.org/2001/XMLSchema#"
_DATATYPE_IRIS = {
    kind: _XSD + name
    for kind, name in (
        ("string", "string"),
        ("integer", "integer"),
        ("float", "double"),
        ("boolean", "boolean"),
        ("datetime", "dateTime"),
    )
}
_IRI_DATATYPES = {iri: kind for kind, iri in _DATATYPE_IRIS.items()}


@dataclass(frozen=True)
class RDFReadLimits:
    """Bounded offline parsing; mirrors the native importer defaults."""

    max_bytes: int = 1_048_576
    max_triples: int = 10_000


@dataclass
class _DocumentModel:
    """Statements collected from one parsed graph before registry building."""

    strict: bool
    classes: dict = field(default_factory=dict)
    properties: dict = field(default_factory=dict)
    annotations: dict = field(default_factory=dict)
    unrecognized: list = field(default_factory=list)
    version: str | None = None
    annotation_count: int = 0

    def note(self, message: str, triple=None) -> None:
        if triple is not None:
            message = f"{message}: {' '.join(node.n3() for node in triple)}"
        if self.strict:
            raise ValueError(message)
        self.unrecognized.append(message)


@dataclass(frozen=True)
class ImportReport:
    """Exactly what the document carried beyond exact reconstruction."""

    version: str | None
    annotation_count: int
    defaulted_names: tuple[str, ...] = ()
    unrecognized: tuple[str, ...] = ()
    manifest_restored: bool = False
    #: Properties whose document left a domain or range side unconstrained.
    #: Without a manifest these need policy data for full fidelity.
    unconstrained: tuple[str, ...] = ()


@dataclass(frozen=True)
class ImportedOntology:
    registry: OntologyRegistry
    report: ImportReport


def _local_id(iri: str, base_iri: str) -> str:
    return "onto:" + iri[len(base_iri) :]


def _iri(item_id: str, base_iri: str) -> str:
    return base_iri + item_id[len("onto:") :]


def export_ontology_document(
    registry: OntologyRegistry, *, version: str, base_iri: str = DEFAULT_BASE_IRI
) -> bytes:
    """Serialize the native-admissible semantic subset as deterministic Turtle.

    Only ACTIVE classes/properties are emitted (matching `release()`), and
    only singleton domain/range classes become `rdfs:domain`/`rdfs:range`.
    Multi-class alternatives are extraction policy, not RDFS semantics
    (conjunction in RDFS would contradict their disjunctive meaning), and live
    in the manifest. Identity signal typing (`owl:FunctionalProperty`/
    `owl:InverseFunctionalProperty`) is carried here; HasKey groups live only
    in the manifest because `owl:hasKey` needs an RDF list and blank nodes are
    not an exchange form. Triples are added in sorted order, keeping the bytes
    deterministic for a given registry.
    """

    import rdflib

    triples: list[tuple[str, str, str, bool]] = []
    ontology_iri = base_iri.rstrip(":")
    triples.append((ontology_iri, _RDF + "type", _OWL + "Ontology", False))
    triples.append((ontology_iri, _OWL + "versionInfo", version, True))
    for cls in sorted(registry.active_classes(), key=lambda c: c.class_id):
        subject = _iri(cls.class_id, base_iri)
        triples.append((subject, _RDF + "type", _OWL + "Class", False))
        if cls.horn:
            for target in cls.horn.equivalent_to:
                triples.append((subject, _OWL + "equivalentClass", _iri(target, base_iri), False))
        if cls.validation:
            for target in cls.validation.disjoint_with:
                triples.append((subject, _OWL + "disjointWith", _iri(target, base_iri), False))
        triples.append((subject, _RDFS + "label", cls.name, True))
        if cls.definition:
            triples.append((subject, _RDFS + "comment", cls.definition, True))
        for parent in sorted(cls.parent_ids):
            triples.append((subject, _RDFS + "subClassOf", _iri(parent, base_iri), False))
    for prop in sorted(registry.active_properties(), key=lambda p: p.property_id):
        subject = _iri(prop.property_id, base_iri)
        kind = "ObjectProperty" if prop.datatype is None else "DatatypeProperty"
        triples.append((subject, _RDF + "type", _OWL + kind, False))
        triples.append((subject, _RDFS + "label", prop.name, True))
        if prop.definition:
            triples.append((subject, _RDFS + "comment", prop.definition, True))
        for parent in sorted(prop.parent_ids):
            triples.append((subject, _RDFS + "subPropertyOf", _iri(parent, base_iri), False))
        if len(prop.domains) == 1:
            triples.append((subject, _RDFS + "domain", _iri(prop.domains[0], base_iri), False))
        if prop.datatype is not None:
            triples.append((subject, _RDFS + "range", _DATATYPE_IRIS[prop.datatype.kind], False))
        elif len(prop.ranges) == 1:
            triples.append((subject, _RDFS + "range", _iri(prop.ranges[0], base_iri), False))
        if prop.entailment is not None:
            triples.extend(_entailment_triples(subject, prop.entailment, base_iri))
        if prop.horn:
            for target in prop.horn.equivalent_to:
                triples.append(
                    (subject, _OWL + "equivalentProperty", _iri(target, base_iri), False)
                )
        if prop.identity is not None:
            triples.extend(_identity_triples(subject, prop.identity))
        if prop.validation:
            for target in prop.validation.disjoint_with:
                triples.append(
                    (subject, _OWL + "propertyDisjointWith", _iri(target, base_iri), False)
                )
            if prop.validation.irreflexive:
                triples.append((subject, _RDF + "type", _OWL + "IrreflexiveProperty", False))

    graph = rdflib.Graph()
    for subject, predicate, obj, is_literal in sorted(triples):
        graph.add(
            (
                rdflib.URIRef(subject),
                rdflib.URIRef(predicate),
                rdflib.Literal(obj) if is_literal else rdflib.URIRef(obj),
            )
        )
    return graph.serialize(format="turtle").encode("utf-8")


def _entailment_triples(subject: str, entailment: PropertyEntailment, base_iri: str):
    if entailment.transitive:
        yield subject, _RDF + "type", _OWL + "TransitiveProperty", False
    if entailment.symmetric:
        yield subject, _RDF + "type", _OWL + "SymmetricProperty", False
    if entailment.inverse_of is not None:
        yield subject, _OWL + "inverseOf", _iri(entailment.inverse_of, base_iri), False


def _identity_triples(subject: str, identity: PropertyIdentity):
    if identity.functional:
        yield subject, _RDF + "type", _OWL + "FunctionalProperty", False
    if identity.inverse_functional:
        yield subject, _RDF + "type", _OWL + "InverseFunctionalProperty", False


def export_policy_manifest(
    registry: OntologyRegistry,
    *,
    version: str,
    document_sha256: str,
    base_iri: str = DEFAULT_BASE_IRI,
    supersedes: str | None = None,
) -> dict:
    """Build the sibling manifest holding everything the document must not say."""

    manifest = {
        "format": MANIFEST_FORMAT,
        "release_version": version,
        "supersedes": supersedes,
        "base_iri": base_iri,
        "document_sha256": document_sha256,
        "exported_at": registry.updated_at.isoformat(),
        "registry_version": registry.version,
        # RDF is unordered: record authoring order explicitly so our own
        # documents round-trip member-exact instead of merely member-equal.
        # Orders mirror exactly what the document carries (active members).
        "class_order": [cls.class_id for cls in registry.active_classes()],
        "property_order": [prop.property_id for prop in registry.active_properties()],
        "classes": {
            cls.class_id: {
                "aliases": list(cls.aliases),
                "status": cls.status.value,
                "introduced_in": cls.introduced_in,
                **({"horn": cls.horn.model_dump(mode="json")} if cls.horn else {}),
                "definition": cls.definition,
                "parent_ids": list(cls.parent_ids),
                **({"keys": [list(key.properties) for key in cls.keys]} if cls.keys else {}),
                **(
                    {"validation": cls.validation.model_dump(mode="json")} if cls.validation else {}
                ),
            }
            for cls in sorted(registry.active_classes(), key=lambda c: c.class_id)
        },
        "properties": {
            prop.property_id: {
                "aliases": list(prop.aliases),
                "status": prop.status.value,
                "introduced_in": prop.introduced_in,
                **({"horn": prop.horn.model_dump(mode="json")} if prop.horn else {}),
                "definition": prop.definition,
                "domains": list(prop.domains),
                "ranges": list(prop.ranges),
                "parent_ids": list(prop.parent_ids),
                "contextualizing": prop.contextualizing,
                **(
                    {"validation": prop.validation.model_dump(mode="json")}
                    if prop.validation
                    else {}
                ),
                **(
                    {"entailment": prop.entailment.model_dump(mode="json")}
                    if prop.entailment is not None
                    else {}
                ),
                **(
                    {"chains": [chain.model_dump(mode="json") for chain in prop.chains]}
                    if prop.chains
                    else {}
                ),
                **(
                    {"identity": prop.identity.model_dump(mode="json")}
                    if prop.identity is not None
                    else {}
                ),
                **({"datatype": prop.datatype.model_dump(mode="json")} if prop.datatype else {}),
            }
            for prop in sorted(registry.active_properties(), key=lambda p: p.property_id)
        },
    }
    manifest["manifest_fingerprint"] = manifest_fingerprint(manifest)
    return manifest


def manifest_fingerprint(manifest: dict) -> str:
    """Recompute the fingerprint a manifest claims (covers the document hash too)."""

    return json_fingerprint(
        {key: value for key, value in manifest.items() if key != "manifest_fingerprint"}
    )


def _parse_graph(data: bytes, document_format: str, limits: RDFReadLimits):
    import rdflib

    if document_format not in ("turtle", "nt", "xml"):
        raise ValueError(f"unsupported RDF format: {document_format!r}")
    if len(data) > limits.max_bytes:
        raise ValueError(f"RDF document exceeds max_bytes={limits.max_bytes}")
    graph = rdflib.Graph()
    try:
        graph.parse(data=data, format=document_format)
    except Exception as exc:
        raise ValueError(f"invalid RDF document: {exc}") from exc
    if len(graph) > limits.max_triples:
        raise ValueError(f"RDF document exceeds max_triples={limits.max_triples}")
    return graph


def graph_canonical_hash(graph) -> str:
    """Hash one parsed graph; import hashes the graph it already bounded."""

    lines = sorted(graph.serialize(format="nt").splitlines())
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def document_canonical_hash(
    data: bytes, document_format: str = "turtle", limits: RDFReadLimits | None = None
) -> str:
    """Canonical triple-set hash used to bind the policy manifest."""

    return graph_canonical_hash(_parse_graph(data, document_format, limits or RDFReadLimits()))


def document_manifest_pair(
    registry: OntologyRegistry,
    *,
    version: str,
    base_iri: str = DEFAULT_BASE_IRI,
    supersedes: str | None = None,
) -> tuple[bytes, dict]:
    """Export a registry as a bound (document, manifest) pair."""

    document = export_ontology_document(registry, version=version, base_iri=base_iri)
    manifest = export_policy_manifest(
        registry,
        version=version,
        document_sha256=document_canonical_hash(document),
        base_iri=base_iri,
        supersedes=supersedes,
    )
    return document, manifest


def import_ontology_document(
    data: bytes,
    *,
    document_format: str = "turtle",
    base_iri: str = DEFAULT_BASE_IRI,
    manifest: dict | None = None,
    strict: bool = True,
    limits: RDFReadLimits | None = None,
    at: datetime | None = None,
    allow_existential_restrictions: bool = False,
) -> ImportedOntology:
    """Rebuild a registry from a document plus an optional policy manifest.

    In strict mode any unrecognized triple, blank node, multi-valued
    `rdfs:domain`/`rdfs:range`, annotation on an undeclared term, or manifest
    mismatch raises: loss is impossible by construction. Non-strict mode
    collects the same items into `ImportReport.unrecognized`. Document-only
    import restores the semantic subset (names from labels, singleton
    domain/range) and reports exactly what was defaulted or dropped; only a
    matching manifest restores aliases, lifecycle metadata, full alternatives
    and flags. `release()` re-validates the rebuilt registry before return.
    """

    import rdflib

    graph = _parse_graph(data, document_format, limits or RDFReadLimits())

    model = _DocumentModel(strict=strict)

    def local(term) -> str | None:
        return (
            _local_id(str(term), base_iri)
            if isinstance(term, rdflib.URIRef) and str(term).startswith(base_iri)
            else None
        )

    handled_bnodes: set = set()
    if allow_existential_restrictions:
        for bnode in sorted(
            {
                s
                for s in graph.subjects(
                    rdflib.URIRef(_RDF + "type"), rdflib.URIRef(_OWL + "Restriction")
                )
                if isinstance(s, rdflib.BNode)
            },
            key=str,
        ):
            on_props = list(graph.objects(bnode, rdflib.URIRef(_OWL + "onProperty")))
            some_vals = list(graph.objects(bnode, rdflib.URIRef(_OWL + "someValuesFrom")))
            owners = list(graph.subjects(rdflib.URIRef(_RDFS + "subClassOf"), bnode))
            bnode_triples = list(graph.triples((bnode, None, None)))
            if (
                len(on_props) == 1
                and len(some_vals) == 1
                and len(bnode_triples) == 3
                and owners
                and all(local(o) is not None for o in owners)
                and local(on_props[0]) is not None
                and local(some_vals[0]) is not None
            ):
                p_id = local(on_props[0])
                t_id = local(some_vals[0])
                assert p_id is not None and t_id is not None
                for owner in owners:
                    o_id = local(owner)
                    assert o_id is not None
                    model.classes.setdefault(o_id, _new_item())["relations"].append((p_id, t_id))
                handled_bnodes.add(bnode)

    for triple in sorted(graph, key=lambda t: tuple(str(v) for v in t)):
        subject, predicate, obj = triple
        pred, item_id = str(predicate), local(subject)
        if subject in handled_bnodes or obj in handled_bnodes:
            continue
        if any(isinstance(v, rdflib.BNode) for v in triple):
            model.note("blank nodes are not an exchange form", triple)
            continue
        if pred == _RDF + "type" and str(obj) == _OWL + "Ontology":
            if str(subject) != base_iri.rstrip(":"):
                if manifest is not None:
                    model.note("ontology header does not match the manifest namespace", triple)
                else:
                    version_info = graph.value(subject, rdflib.URIRef(_OWL + "versionInfo"))
                    if version_info is not None:
                        model.version = str(version_info)
            continue
        if str(subject) == base_iri.rstrip(":") and pred == _OWL + "versionInfo":
            if model.version is not None:
                model.note("multiple ontology versions", triple)
            model.version = str(obj)
            continue
        if item_id is None:
            model.note("term outside the ontology namespace", triple)
            continue
        _add_statement(model, item_id, pred, obj, triple, local)

    for item_id in model.annotations:
        if item_id not in model.classes and item_id not in model.properties:
            model.note(f"annotation on undeclared term {item_id}")

    _verify_manifest(manifest, doc_hash=graph_canonical_hash(graph), base_iri=base_iri, model=model)
    if manifest is not None:
        moment = datetime.fromisoformat(manifest["exported_at"])
    elif at is not None:
        moment = ensure_utc(at)
    else:
        moment = datetime.now(UTC)

    registry, defaulted = _build_registry(model, manifest, moment)
    # `release()` re-validates; never trust the parse without it.
    registry.release(
        version=(manifest or {}).get("release_version", model.version or "unversioned"),
        at=moment,
        created_by="rdf-import",
    )
    unconstrained = (
        ()
        if manifest is not None
        else tuple(
            sorted(
                item_id
                for item_id in model.properties
                if not model.properties[item_id]["domains"]
                or not model.properties[item_id]["ranges"]
            )
        )
    )
    return ImportedOntology(
        registry=registry,
        report=ImportReport(
            version=model.version,
            annotation_count=model.annotation_count,
            defaulted_names=tuple(sorted(defaulted)),
            unrecognized=tuple(model.unrecognized),
            manifest_restored=manifest is not None,
            unconstrained=unconstrained,
        ),
    )


def _add_statement(model: _DocumentModel, item_id: str, pred: str, obj, triple, local) -> None:
    """Dispatch one triple to its kind handler."""

    import rdflib

    if pred == _RDF + "type":
        _add_declaration(model, item_id, str(obj), triple)
    elif pred in (_RDFS + "subClassOf", _RDFS + "subPropertyOf"):
        if not isinstance(obj, rdflib.URIRef) or local(obj) is None:
            model.note("hierarchy target outside the ontology namespace", triple)
        else:
            target = model.classes if pred.endswith("subClassOf") else model.properties
            target.setdefault(item_id, _new_item())["parents"].append(local(obj))
    elif pred in (_RDFS + "domain", _RDFS + "range"):
        if (
            pred == _RDFS + "range"
            and isinstance(obj, rdflib.URIRef)
            and str(obj) in _IRI_DATATYPES
        ):
            entry = model.properties.setdefault(item_id, _new_item())
            if entry["literal_range"] is not None:
                model.note("multiple literal ranges are not supported", triple)
            else:
                entry["literal_range"] = _IRI_DATATYPES[str(obj)]
        elif not isinstance(obj, rdflib.URIRef) or local(obj) is None:
            model.note("domain/range target outside the ontology namespace", triple)
        else:
            _add_domain_range(model, item_id, pred, local(obj), triple)
    elif pred == _OWL + "inverseOf":
        _add_inverse(model, item_id, local(obj), triple)
    elif pred in (
        _OWL + "disjointWith",
        _OWL + "propertyDisjointWith",
        _OWL + "equivalentClass",
        _OWL + "equivalentProperty",
    ):
        target = local(obj)
        if target is None:
            model.note("axiom target outside the ontology namespace", triple)
        else:
            members = (
                model.classes
                if pred in (_OWL + "disjointWith", _OWL + "equivalentClass")
                else model.properties
            )
            slot = "equivalent" if pred.startswith(_OWL + "equivalent") else "disjoint"
            members.setdefault(item_id, _new_item())[slot].append(target)
    elif pred == _OWL + "hasKey":
        model.note(
            "owl:hasKey lists are not an exchange form; declare key groups in the policy manifest",
            triple,
        )
    elif pred == _OWL + "propertyChainAxiom":
        model.note(
            "owl:propertyChainAxiom lists are not an exchange form; declare ordered "
            "chains in the policy manifest",
            triple,
        )
    elif pred in (_RDFS + "label", _RDFS + "comment"):
        if not isinstance(obj, rdflib.Literal):
            model.note("annotation must be a literal", triple)
        else:
            _add_annotation(model, item_id, pred, str(obj), triple)
    else:
        model.note("unrecognized statement", triple)


def _add_declaration(model: _DocumentModel, item_id: str, obj_iri: str, triple) -> None:
    entailment_types = {
        _OWL + "TransitiveProperty": "transitive",
        _OWL + "SymmetricProperty": "symmetric",
    }
    identity_types = {
        _OWL + "FunctionalProperty": "functional",
        _OWL + "InverseFunctionalProperty": "inverse_functional",
    }
    if obj_iri in (_OWL + "Class", _RDFS + "Class"):
        model.classes.setdefault(item_id, _new_item())
    elif obj_iri == _RDF + "Property":
        model.properties.setdefault(item_id, _new_item())
    elif obj_iri in (_OWL + "ObjectProperty", _OWL + "DatatypeProperty"):
        entry = model.properties.setdefault(item_id, _new_item())
        kind = obj_iri.removeprefix(_OWL)
        other = entry["property_kind"]
        if other is not None and other != kind:
            model.note("property is declared both object and datatype", triple)
        entry["property_kind"] = kind
    elif obj_iri == _OWL + "IrreflexiveProperty":
        model.properties.setdefault(item_id, _new_item())["irreflexive"] = True
    elif obj_iri in entailment_types:
        model.properties.setdefault(item_id, _new_item())["entailment"][
            entailment_types[obj_iri]
        ] = True
    elif obj_iri in identity_types:
        entry = model.properties.setdefault(item_id, _new_item())
        entry["identity"][identity_types[obj_iri]] = True
    else:
        model.note("unsupported declaration", triple)


def _add_inverse(model: _DocumentModel, item_id: str, target: str | None, triple) -> None:
    if target is None:
        model.note("inverse property target outside the ontology namespace", triple)
        return
    entailment = model.properties.setdefault(item_id, _new_item())["entailment"]
    if "inverse_of" in entailment and entailment["inverse_of"] != target:
        model.note("multiple inverse properties are not supported", triple)
        return
    entailment["inverse_of"] = target


def _add_domain_range(model: _DocumentModel, item_id: str, pred: str, target: str, triple) -> None:
    slot = model.properties.setdefault(item_id, _new_item())[
        "domains" if pred.endswith("domain") else "ranges"
    ]
    if target not in slot:
        slot.append(target)
    if len(slot) > 1:
        slot.pop()
        model.note(
            "multiple rdfs:domain/range contradicts disjunctive "
            "extraction alternatives; declare them in the manifest",
            triple,
        )


def _add_annotation(model: _DocumentModel, item_id: str, pred: str, value: str, triple) -> None:
    model.annotation_count += 1
    entry = model.annotations.setdefault(item_id, {})
    key = "name" if pred.endswith("label") else "definition"
    if key in entry and entry[key] != value:
        model.note(f"conflicting annotations on {item_id}", triple)
    else:
        entry[key] = value


def _verify_manifest(
    manifest: dict | None,
    *,
    doc_hash: str,
    base_iri: str,
    model: _DocumentModel,
) -> None:
    if manifest is None:
        return
    if manifest.get("document_sha256") != doc_hash:
        raise ValueError("policy manifest does not match this document")
    if manifest.get("base_iri") != base_iri:
        raise ValueError("policy manifest targets a different base IRI")
    if manifest.get("manifest_fingerprint") != manifest_fingerprint(manifest):
        raise ValueError("policy manifest fingerprint does not match content")
    if model.version != manifest.get("release_version"):
        raise ValueError("ontology version does not match the policy manifest")
    classes = manifest.get("classes", {}) or {}
    properties = manifest.get("properties", {}) or {}
    if set(classes) != set(model.classes) or set(properties) != set(model.properties):
        raise ValueError("policy manifest members differ from document members")
    for kind, members in (("class_order", model.classes), ("property_order", model.properties)):
        order = manifest.get(kind)
        if order is not None and (set(order) != set(members) or len(order) != len(members)):
            raise ValueError(f"policy manifest {kind} differs from document members")
    for item_id, entry in model.classes.items():
        claimed = (classes.get(item_id) or {}).get("parent_ids", ())
        if set(claimed or ()) != set(entry["parents"]):
            raise ValueError(f"manifest hierarchy differs from document for {item_id}")
    for item_id, entry in model.properties.items():
        _verify_property_manifest(item_id, entry, properties[item_id] or {})


def _property_entailment(documented: dict) -> PropertyEntailment | None:
    return PropertyEntailment.model_validate(documented) if documented else None


def _property_identity(documented: dict) -> PropertyIdentity | None:
    return PropertyIdentity.model_validate(documented) if documented else None


def _property_chains(policy: dict) -> tuple[PropertyChainDeclaration, ...]:
    # Chains are manifest-only: owl:propertyChainAxiom needs RDF lists and blank
    # nodes, so the document side never carries them (HasKey precedent).
    claimed = policy.get("chains", [])
    if not isinstance(claimed, list):
        raise ValueError("manifest chains must be an array")
    return tuple(PropertyChainDeclaration.model_validate(item) for item in claimed)


def _verify_property_manifest(item_id: str, entry: dict, policy: dict) -> None:
    if set(policy.get("parent_ids") or ()) != set(entry["parents"]):
        raise ValueError(f"manifest hierarchy differs from document for {item_id}")
    for side in ("domains", "ranges"):
        documented = entry[side]
        if documented and list(policy.get(side, ())) != documented:
            raise ValueError(f"manifest {side} contradicts the document singleton for {item_id}")
    claimed = policy.get("entailment")
    if (
        None if claimed is None else PropertyEntailment.model_validate(claimed)
    ) != _property_entailment(entry["entailment"]):
        raise ValueError(f"manifest entailment differs from document for {item_id}")
    claimed = policy.get("identity")
    if (None if claimed is None else PropertyIdentity.model_validate(claimed)) != (
        _property_identity(entry["identity"])
    ):
        raise ValueError(f"manifest identity differs from document for {item_id}")
    _property_datatype(entry, policy, verify=True)


def _property_datatype(
    entry: dict, policy: dict, *, verify: bool = False
) -> DatatypeProperty | None:
    kind = entry["literal_range"]
    declared = entry["property_kind"] == "DatatypeProperty"
    if declared != (kind is not None) or (declared and entry["ranges"]):
        raise ValueError("datatype property must declare exactly one supported XSD range")
    claimed = policy.get("datatype")
    if (verify and (claimed is None) != (kind is None)) or (claimed is not None and kind is None):
        raise ValueError("manifest datatype differs from document")
    if kind is None:
        return None
    value = (
        DatatypeProperty(kind=kind) if claimed is None else DatatypeProperty.model_validate(claimed)
    )
    if value.kind != kind:
        raise ValueError("manifest datatype range differs from document")
    return value


def _horn(entry, policy, kind):
    targets = sorted(entry["equivalent"])
    if policy is None:
        return kind(equivalent_to=tuple(targets)) if targets else None
    rule = kind.model_validate(policy["horn"]) if "horn" in policy else None
    if sorted(rule.equivalent_to if rule else ()) != targets:
        raise ValueError("manifest equivalence differs from document")
    return rule


def _validation(entry, policy, kind):
    """Preserve manifest ordering, checking every RDF-expressible constraint."""
    targets = sorted(entry["disjoint"])
    if policy is None:
        if not targets and not entry["irreflexive"]:
            return None
        if kind is ClassValidation:
            return ClassValidation(disjoint_with=tuple(targets))
        return PropertyValidation(disjoint_with=tuple(targets), irreflexive=entry["irreflexive"])
    rule = kind.model_validate(policy["validation"]) if "validation" in policy else None
    if (
        sorted(rule.disjoint_with if rule else ()) != targets
        or getattr(rule, "irreflexive", False) != entry["irreflexive"]
    ):
        raise ValueError("manifest validation differs from document")
    return rule


def _build_registry(
    model: _DocumentModel, manifest: dict | None, moment: datetime
) -> tuple[OntologyRegistry, list[str]]:
    defaulted: list[str] = []
    class_order = (manifest or {}).get("class_order") or sorted(model.classes)
    property_order = (manifest or {}).get("property_order") or sorted(model.properties)
    built_classes = {
        item_id: OntologyClass(
            class_id=item_id,
            horn=_horn(
                model.classes[item_id],
                None if manifest is None else _app(manifest, "classes", item_id),
                ClassHorn,
            ),
            validation=_validation(
                model.classes[item_id],
                None if manifest is None else _app(manifest, "classes", item_id),
                ClassValidation,
            ),
            name=_named(item_id, model.annotations, defaulted),
            definition=_defined(item_id, model.annotations, manifest, "classes"),
            parent_ids=_parents(item_id, model.classes[item_id]["parents"], manifest, "classes"),
            aliases=tuple(_app(manifest, "classes", item_id).get("aliases", ())),
            status=OntologyStatus(_app(manifest, "classes", item_id).get("status", "active")),
            introduced_in=_app(manifest, "classes", item_id).get("introduced_in", "v1"),
            keys=tuple(
                ClassKey(properties=tuple(group))
                for group in _app(manifest, "classes", item_id).get("keys", ())
            ),
            relations=tuple(
                OntologyClassRelation(predicate_id=p_id, target_class_id=t_id)
                for p_id, t_id in sorted(set(model.classes[item_id]["relations"]))
            ),
        )
        for item_id in class_order
    }
    built_properties = {
        item_id: OntologyProperty(
            property_id=item_id,
            horn=_horn(
                model.properties[item_id],
                None if manifest is None else _app(manifest, "properties", item_id),
                PropertyHorn,
            ),
            validation=_validation(
                model.properties[item_id],
                None if manifest is None else _app(manifest, "properties", item_id),
                PropertyValidation,
            ),
            name=_named(item_id, model.annotations, defaulted),
            definition=_defined(item_id, model.annotations, manifest, "properties"),
            domains=tuple(
                _app(manifest, "properties", item_id).get(
                    "domains", model.properties[item_id]["domains"]
                )
            ),
            ranges=tuple(
                _app(manifest, "properties", item_id).get(
                    "ranges", model.properties[item_id]["ranges"]
                )
            ),
            parent_ids=_parents(
                item_id, model.properties[item_id]["parents"], manifest, "properties"
            ),
            aliases=tuple(_app(manifest, "properties", item_id).get("aliases", ())),
            contextualizing=bool(
                _app(manifest, "properties", item_id).get("contextualizing", False)
            ),
            status=OntologyStatus(_app(manifest, "properties", item_id).get("status", "active")),
            introduced_in=_app(manifest, "properties", item_id).get("introduced_in", "v1"),
            entailment=_property_entailment(model.properties[item_id]["entailment"]),
            chains=_property_chains(_app(manifest, "properties", item_id)),
            identity=_property_identity(model.properties[item_id]["identity"]),
            datatype=_property_datatype(
                model.properties[item_id], _app(manifest, "properties", item_id)
            ),
        )
        for item_id in property_order
    }
    return (
        OntologyRegistry(
            version=(manifest or {}).get("registry_version", 0),
            classes=tuple(built_classes[key] for key in class_order),
            properties=tuple(built_properties[key] for key in property_order),
            updated_at=moment,
        ),
        defaulted,
    )


def _new_item() -> dict:
    return {
        "parents": [],
        "relations": [],
        "domains": [],
        "ranges": [],
        "entailment": {},
        "disjoint": [],
        "equivalent": [],
        "irreflexive": False,
        "identity": {},
        "literal_range": None,
        "property_kind": None,
    }


def _parents(item_id: str, documented: list, manifest: dict | None, kind: str) -> tuple[str, ...]:
    """Restore fingerprint-relevant parent order from the verified manifest.

    Without a manifest the document cannot carry order, so the import stays
    deterministic but lossy; exact round-trips require the manifest.
    """

    if manifest is None:
        return tuple(sorted(set(documented)))
    return tuple((_app(manifest, kind, item_id).get("parent_ids", ())) or ())


def _app(manifest: dict | None, kind: str, item_id: str) -> dict:
    return ((manifest or {}).get(kind, {}) or {}).get(item_id, {}) or {}


def _named(item_id: str, annotations: dict[str, dict], defaulted: list[str]) -> str:
    name = annotations.get(item_id, {}).get("name")
    if name is None:
        name = item_id.split(":", 1)[1]
        defaulted.append(item_id)
    return name


def _defined(
    item_id: str,
    annotations: dict[str, dict],
    manifest: dict | None,
    kind: str,
) -> str:
    documented = annotations.get(item_id, {}).get("definition", "")
    claimed = _app(manifest, kind, item_id).get("definition", documented)
    if manifest is not None and claimed != documented:
        raise ValueError(f"manifest definition differs from document comment on {item_id}")
    return claimed
