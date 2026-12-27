"""Streaming, bounded OWL/RDF-XML importer with existential TBox relations (L2 #221).

Handles OBO Foundry OWL/RDF-XML distributions such as Planteome's ``po.owl``
without loading remote ``owl:imports`` or requiring full OWL-DL reasoning.
Extracts ``owl:Class``, ``owl:ObjectProperty``, ``rdfs:label``, OBO definitions
(``IAO_0000115`` / ``rdfs:comment``), scoped ``oboInOwl`` synonyms, namespaces,
subsets, ``owl:deprecated`` -> ``RETIRED``, direct ``rdfs:subClassOf``, and
existential class restrictions (``SubClassOf(C, ObjectSomeValuesFrom(R, D))``)
as structured :class:`OntologyClassRelation` links. Unsupported OWL-DL
constructs are surfaced explicitly in :class:`ImportReport`.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from .models import (
    OntologyClass,
    OntologyClassRelation,
    OntologyProperty,
    OntologyStatus,
    PropertyEntailment,
    ScopedSynonym,
)
from .obo import OntologyReadLimits, canonical_curie_id
from .rdf import ImportedOntology, ImportReport
from .registry import OntologyRegistry

_DEFAULT_TIME = datetime(1970, 1, 1, tzinfo=UTC)

_RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
_RDFS = "http://www.w3.org/2000/01/rdf-schema#"
_OWL = "http://www.w3.org/2002/07/owl#"
_OBO = "http://purl.obolibrary.org/obo/"
_OBO_IN_OWL = "http://www.geneontology.org/formats/oboInOwl#"

_RDF_ABOUT = f"{{{_RDF}}}about"
_RDF_RESOURCE = f"{{{_RDF}}}resource"
_RDF_TYPE = f"{{{_RDF}}}type"

_TAG_CLASS = f"{{{_OWL}}}Class"
_TAG_OBJ_PROP = f"{{{_OWL}}}ObjectProperty"
_TAG_ONTOLOGY = f"{{{_OWL}}}Ontology"
_TAG_VERSION_IRI = f"{{{_OWL}}}versionIRI"
_TAG_VERSION_INFO = f"{{{_OWL}}}versionInfo"
_TAG_IMPORTS = f"{{{_OWL}}}imports"
_TAG_DEPRECATED = f"{{{_OWL}}}deprecated"
_TAG_INVERSE_OF = f"{{{_OWL}}}inverseOf"
_TAG_RESTRICTION = f"{{{_OWL}}}Restriction"
_TAG_ON_PROPERTY = f"{{{_OWL}}}onProperty"
_TAG_SOME_VALUES_FROM = f"{{{_OWL}}}someValuesFrom"
_TAG_EQUIV_CLASS = f"{{{_OWL}}}equivalentClass"

_TAG_LABEL = f"{{{_RDFS}}}label"
_TAG_COMMENT = f"{{{_RDFS}}}comment"
_TAG_SUBCLASS_OF = f"{{{_RDFS}}}subClassOf"
_TAG_SUBPROP_OF = f"{{{_RDFS}}}subPropertyOf"

_TAG_DEF = f"{{{_OBO}}}IAO_0000115"
_TAG_OBO_ID = f"{{{_OBO_IN_OWL}}}id"
_TAG_OBO_SHORTHAND = f"{{{_OBO_IN_OWL}}}shorthand"
_TAG_OBO_NS = f"{{{_OBO_IN_OWL}}}hasOBONamespace"
_TAG_OBO_SUBSET = f"{{{_OBO_IN_OWL}}}inSubset"

_SYNONYM_TAGS: dict[str, Literal["EXACT", "RELATED", "NARROW", "BROAD"]] = {
    f"{{{_OBO_IN_OWL}}}hasExactSynonym": "EXACT",
    f"{{{_OBO_IN_OWL}}}hasRelatedSynonym": "RELATED",
    f"{{{_OBO_IN_OWL}}}hasNarrowSynonym": "NARROW",
    f"{{{_OBO_IN_OWL}}}hasBroadSynonym": "BROAD",
}

_TRANSITIVE_URI = f"{_OWL}TransitiveProperty"
_SYMMETRIC_URI = f"{_OWL}SymmetricProperty"


def _iri_to_curie(iri: str) -> str:
    """Convert an OBO PURL or generic IRI to a stable CURIE/local identifier."""
    if iri.startswith(_OBO):
        local = iri[len(_OBO) :]
        if "_" in local and "#" not in local:
            prefix, rest = local.split("_", 1)
            if prefix and rest:
                return f"{prefix}:{rest}"
        if "#" in local:
            return local.rsplit("#", 1)[-1]
        return local
    if "#" in iri:
        return iri.rsplit("#", 1)[-1]
    return iri.rstrip("/").rsplit("/", 1)[-1]


@dataclass
class _OwlClassDraft:
    iri: str
    external_id: str
    name: str = ""
    definition: str = ""
    namespace: str | None = None
    subsets: list[str] = field(default_factory=list)
    parents: list[str] = field(default_factory=list)
    existentials: list[tuple[str, str]] = field(default_factory=list)
    synonyms: list[ScopedSynonym] = field(default_factory=list)
    deprecated: bool = False


@dataclass
class _OwlPropDraft:
    iri: str
    shorthand: str | None = None
    obo_id: str | None = None
    name: str = ""
    definition: str = ""
    parents: list[str] = field(default_factory=list)
    transitive: bool = False
    symmetric: bool = False
    inverse_of: str | None = None
    deprecated: bool = False


def _parse_owl_property_elem(elem: ET.Element, draft: _OwlPropDraft) -> int:
    annotations = 0
    for child in elem:
        ctag = child.tag
        text = (child.text or "").strip()
        res = child.attrib.get(_RDF_RESOURCE, "").strip()
        if ctag == _TAG_OBO_SHORTHAND and text:
            draft.shorthand = text
        elif ctag == _TAG_OBO_ID and text:
            draft.obo_id = text
        elif ctag == _TAG_LABEL and text and not draft.name:
            draft.name = text
        elif ctag in {_TAG_DEF, _TAG_COMMENT} and text and not draft.definition:
            draft.definition = text
            annotations += 1
        elif ctag == _TAG_SUBPROP_OF and res:
            draft.parents.append(res)
        elif ctag == _TAG_INVERSE_OF and res:
            draft.inverse_of = res
        elif ctag == _RDF_TYPE:
            if res == _TRANSITIVE_URI:
                draft.transitive = True
            elif res == _SYMMETRIC_URI:
                draft.symmetric = True
        elif ctag == _TAG_DEPRECATED and text.lower() == "true":
            draft.deprecated = True
    return annotations


def _parse_owl_subclass_child(
    child: ET.Element, cdraft: _OwlClassDraft, unrecognized: list[str]
) -> None:
    res = child.attrib.get(_RDF_RESOURCE, "").strip()
    if res:
        cdraft.parents.append(res)
        return
    restr = child.find(_TAG_RESTRICTION)
    if restr is None:
        unrecognized.append(f"unsupported complex rdfs:subClassOf on {cdraft.external_id}")
        return
    on_prop_el = restr.find(_TAG_ON_PROPERTY)
    some_el = restr.find(_TAG_SOME_VALUES_FROM)
    p_iri = on_prop_el.attrib.get(_RDF_RESOURCE, "").strip() if on_prop_el is not None else ""
    t_iri = some_el.attrib.get(_RDF_RESOURCE, "").strip() if some_el is not None else ""
    if p_iri and t_iri:
        cdraft.existentials.append((p_iri, t_iri))
    else:
        unrecognized.append(f"unsupported owl:Restriction on {cdraft.external_id}")


def _parse_owl_class_elem(elem: ET.Element, cdraft: _OwlClassDraft, unrecognized: list[str]) -> int:
    annotations = 0
    for child in elem:
        ctag = child.tag
        text = (child.text or "").strip()
        res = child.attrib.get(_RDF_RESOURCE, "").strip()
        if ctag == _TAG_OBO_ID and text:
            cdraft.external_id = text
        elif ctag == _TAG_LABEL and text and not cdraft.name:
            cdraft.name = text
        elif ctag == _TAG_DEF and text:
            cdraft.definition = text
            annotations += 1
        elif ctag == _TAG_COMMENT and text and not cdraft.definition:
            cdraft.definition = text
            annotations += 1
        elif ctag == _TAG_OBO_NS and text:
            cdraft.namespace = text
        elif ctag == _TAG_OBO_SUBSET and res:
            cdraft.subsets.append(_iri_to_curie(res))
        elif ctag == _TAG_DEPRECATED and text.lower() == "true":
            cdraft.deprecated = True
        elif ctag in _SYNONYM_TAGS and text:
            cdraft.synonyms.append(ScopedSynonym(text=text, scope=_SYNONYM_TAGS[ctag]))
            annotations += 1
        elif ctag == _TAG_SUBCLASS_OF:
            _parse_owl_subclass_child(child, cdraft, unrecognized)
        elif ctag == _TAG_EQUIV_CLASS:
            unrecognized.append(f"unsupported owl:equivalentClass on {cdraft.external_id}")
    return annotations


def _parse_owl_elements(
    root: ET.Element, max_terms: int
) -> tuple[str | None, dict[str, _OwlClassDraft], dict[str, _OwlPropDraft], list[str], int]:
    version: str | None = None
    unrecognized: list[str] = []
    annotation_count = 0
    class_drafts: dict[str, _OwlClassDraft] = {}
    prop_drafts: dict[str, _OwlPropDraft] = {}

    for elem in root:
        tag = elem.tag
        if tag == _TAG_ONTOLOGY:
            for child in elem:
                if child.tag == _TAG_VERSION_IRI and child.attrib.get(_RDF_RESOURCE):
                    version = child.attrib[_RDF_RESOURCE]
                elif child.tag == _TAG_VERSION_INFO and (child.text or "").strip():
                    version = (child.text or "").strip()
                elif child.tag == _TAG_IMPORTS and child.attrib.get(_RDF_RESOURCE):
                    unrecognized.append(f"ignored owl:imports {child.attrib[_RDF_RESOURCE]}")
        elif tag == _TAG_OBJ_PROP:
            iri = elem.attrib.get(_RDF_ABOUT, "").strip()
            if iri:
                draft = prop_drafts.setdefault(iri, _OwlPropDraft(iri=iri))
                annotation_count += _parse_owl_property_elem(elem, draft)
        elif tag == _TAG_CLASS:
            iri = elem.attrib.get(_RDF_ABOUT, "").strip()
            if not iri:
                continue
            if iri not in class_drafts and len(class_drafts) >= max_terms:
                raise ValueError(f"OWL ontology exceeds max_terms ({max_terms})")
            cdraft = class_drafts.setdefault(
                iri, _OwlClassDraft(iri=iri, external_id=_iri_to_curie(iri))
            )
            annotation_count += _parse_owl_class_elem(elem, cdraft, unrecognized)
    return version, class_drafts, prop_drafts, unrecognized, annotation_count


def _build_owl_properties(
    prop_drafts: dict[str, _OwlPropDraft],
    prop_iri_to_id: dict[str, str],
    active_prop_ids: set[str],
) -> list[OntologyProperty]:
    properties: list[OntologyProperty] = []
    seen_prop_names: set[str] = set()
    for iri in sorted(prop_drafts, key=lambda x: prop_iri_to_id[x]):
        pd = prop_drafts[iri]
        pid = prop_iri_to_id[iri]
        status = OntologyStatus.RETIRED if pd.deprecated else OntologyStatus.ACTIVE
        display = (pd.name or pd.shorthand or _iri_to_curie(iri)).strip()
        if display.casefold() in seen_prop_names:
            display = f"{display} ({_iri_to_curie(iri)})"
        seen_prop_names.add(display.casefold())

        parent_ids = tuple(
            sorted(
                {
                    prop_iri_to_id[p_iri]
                    for p_iri in pd.parents
                    if p_iri in prop_iri_to_id
                    and prop_iri_to_id[p_iri] in active_prop_ids
                    and prop_iri_to_id[p_iri] != pid
                }
            )
        )
        inv_mapped = None
        if pd.inverse_of is not None:
            cand = prop_iri_to_id.get(pd.inverse_of)
            if cand and cand in active_prop_ids and cand != pid:
                inv_mapped = cand
        entailment = (
            PropertyEntailment(
                transitive=pd.transitive,
                symmetric=pd.symmetric,
                inverse_of=inv_mapped,
            )
            if (pd.transitive or pd.symmetric or inv_mapped is not None)
            else None
        )
        properties.append(
            OntologyProperty(
                property_id=pid,
                name=display,
                definition=pd.definition,
                parent_ids=parent_ids,
                status=status,
                entailment=entailment,
            )
        )
    return properties


def _build_owl_classes(
    declared_classes: dict[str, _OwlClassDraft],
    class_iri_to_id: dict[str, str],
    active_class_iris: set[str],
    prop_iri_to_id: dict[str, str],
    active_prop_ids: set[str],
    properties: list[OntologyProperty],
    reserved_tokens: set[str],
    unrecognized: list[str],
) -> tuple[list[OntologyClass], list[str]]:
    classes: list[OntologyClass] = []
    defaulted_names: list[str] = []
    seen_tokens: set[str] = {p.property_id.casefold() for p in properties} | {
        p.name.casefold() for p in properties
    }
    for iri in sorted(declared_classes, key=lambda x: class_iri_to_id[x]):
        cd = declared_classes[iri]
        cid = class_iri_to_id[iri]
        status = OntologyStatus.RETIRED if cd.deprecated else OntologyStatus.ACTIVE
        name = cd.name.strip() or cd.external_id
        if not cd.name.strip():
            defaulted_names.append(cid)
        if name.casefold() in seen_tokens:
            name = f"{name} ({cd.external_id})"
        seen_tokens.add(cid.casefold())
        seen_tokens.add(name.casefold())

        parent_ids_list: list[str] = []
        class_rels: list[OntologyClassRelation] = []
        if not cd.deprecated:
            for p_iri in cd.parents:
                if p_iri in active_class_iris and class_iri_to_id[p_iri] != cid:
                    parent_ids_list.append(class_iri_to_id[p_iri])
                elif p_iri not in declared_classes:
                    unrecognized.append(
                        f"external subClassOf {cd.external_id} -> {_iri_to_curie(p_iri)}"
                    )
            for p_iri, t_iri in cd.existentials:
                pid = prop_iri_to_id.get(p_iri)
                if pid not in active_prop_ids:
                    unrecognized.append(
                        f"inactive/unknown existential property on {cd.external_id}: {p_iri}"
                    )
                elif t_iri in active_class_iris:
                    class_rels.append(
                        OntologyClassRelation(
                            predicate_id=pid, target_class_id=class_iri_to_id[t_iri]
                        )
                    )
                else:
                    unrecognized.append(
                        f"external existential target {cd.external_id} {pid} -> {_iri_to_curie(t_iri)}"
                    )

        aliases: list[str] = []
        dedup_scoped: list[ScopedSynonym] = []
        seen_scoped: set[tuple[str, str, str | None]] = set()
        for syn in cd.synonyms:
            key = (syn.text, syn.scope, syn.synonym_type)
            if key not in seen_scoped:
                seen_scoped.add(key)
                dedup_scoped.append(syn)
            if (
                not cd.deprecated
                and syn.scope == "EXACT"
                and syn.text.casefold() not in seen_tokens
                and syn.text.casefold() not in reserved_tokens
            ):
                aliases.append(syn.text)
                seen_tokens.add(syn.text.casefold())
                reserved_tokens.add(syn.text.casefold())

        classes.append(
            OntologyClass(
                class_id=cid,
                name=name,
                definition=cd.definition,
                parent_ids=tuple(sorted(set(parent_ids_list))),
                aliases=tuple(aliases),
                status=status,
                external_id=cd.external_id,
                namespace=cd.namespace,
                subsets=tuple(sorted(set(cd.subsets))),
                scoped_synonyms=tuple(dedup_scoped),
                relations=tuple(
                    sorted(set(class_rels), key=lambda r: (r.predicate_id, r.target_class_id))
                ),
            )
        )
    return classes, defaulted_names


def import_owl_document(
    data: bytes,
    *,
    limits: OntologyReadLimits | None = None,
    at: datetime = _DEFAULT_TIME,
) -> ImportedOntology:
    """Parse an OWL/RDF-XML byte payload offline with explicit existential TBox relations."""
    active_limits = limits if limits is not None else OntologyReadLimits()
    if len(data) > active_limits.max_bytes:
        raise ValueError("Ontology exceeds max_bytes")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid OWL/RDF-XML document: {exc}") from exc

    version, class_drafts, prop_drafts, unrecognized, annotation_count = _parse_owl_elements(
        root, active_limits.max_terms
    )
    declared_classes = {
        iri: d
        for iri, d in class_drafts.items()
        if d.name or d.definition or d.parents or d.existentials or d.deprecated
    }
    class_iri_to_id = {
        iri: canonical_curie_id(d.external_id) for iri, d in declared_classes.items()
    }
    active_class_iris = {iri for iri, d in declared_classes.items() if not d.deprecated}

    for cdraft in declared_classes.values():
        if not cdraft.deprecated:
            for p_iri, _ in cdraft.existentials:
                prop_drafts.setdefault(p_iri, _OwlPropDraft(iri=p_iri, name=_iri_to_curie(p_iri)))

    prop_iri_to_id: dict[str, str] = {}
    used_prop_ids: set[str] = set()
    for iri in sorted(prop_drafts):
        pd = prop_drafts[iri]
        pid = canonical_curie_id(pd.shorthand or pd.obo_id or _iri_to_curie(iri))
        if pid in used_prop_ids:
            pid = canonical_curie_id(_iri_to_curie(iri))
        used_prop_ids.add(pid)
        prop_iri_to_id[iri] = pid

    active_prop_ids = {prop_iri_to_id[iri] for iri, pd in prop_drafts.items() if not pd.deprecated}
    reserved_tokens = {
        *(prop_iri_to_id[i].casefold() for i, pd in prop_drafts.items() if not pd.deprecated),
        *(
            (pd.name or pd.shorthand or _iri_to_curie(i)).strip().casefold()
            for i, pd in prop_drafts.items()
            if not pd.deprecated
        ),
        *(class_iri_to_id[i].casefold() for i, cd in declared_classes.items() if not cd.deprecated),
        *(
            (cd.name or cd.external_id).strip().casefold()
            for i, cd in declared_classes.items()
            if not cd.deprecated
        ),
    }

    properties = _build_owl_properties(prop_drafts, prop_iri_to_id, active_prop_ids)
    classes, defaulted_names = _build_owl_classes(
        declared_classes,
        class_iri_to_id,
        active_class_iris,
        prop_iri_to_id,
        active_prop_ids,
        properties,
        reserved_tokens,
        unrecognized,
    )
    registry = OntologyRegistry(updated_at=at, classes=tuple(classes), properties=tuple(properties))
    report = ImportReport(
        version=version,
        annotation_count=annotation_count,
        defaulted_names=tuple(sorted(defaulted_names)),
        unrecognized=tuple(unrecognized),
        manifest_restored=False,
        unconstrained=tuple(
            sorted(p.property_id for p in properties if p.status is OntologyStatus.ACTIVE)
        ),
    )
    return ImportedOntology(registry=registry, report=report)
