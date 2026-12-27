"""Streaming, bounded OBO 1.4 parser for large open-world ontologies (L2 #221).

Parses ``[Term]`` and ``[Typedef]`` stanzas offline with zero remote import
fetches. Preserves external CURIEs (e.g. ``PO:0009046`` -> ``onto:po_0009046``),
scoped synonyms (``EXACT``/``RELATED``/``NARROW``/``BROAD``), namespaces,
subsets, obsolete terms (``OntologyStatus.RETIRED``), and class-level TBox
relations (``part_of``, ``develops_from``, ``participates_in``, etc.).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from .models import (
    ONTOLOGY_ID_PATTERN,
    OntologyClass,
    OntologyClassRelation,
    OntologyProperty,
    OntologyStatus,
    PropertyEntailment,
    ScopedSynonym,
)
from .rdf import ImportedOntology, ImportReport, RDFReadLimits
from .registry import OntologyRegistry

_DEFAULT_TIME = datetime(1970, 1, 1, tzinfo=UTC)
_QUOTED_RE = re.compile(r'^"((?:[^"\\]|\\.)*)"(?:\s+(.*))?$')
_SYNONYM_TAIL_RE = re.compile(r"^(EXACT|RELATED|NARROW|BROAD)\s*(?:([A-Za-z0-9_.:-]+)\s*)?\[.*\]")
_SLUG_BAD_RE = re.compile(r"[^a-z0-9_]+")
_TRAILING_SCOPE_RE = re.compile(r"\s*\((?:exact|related|narrow|broad)(?:,\s*[^)]+)?\)\s*$", re.I)


@dataclass(frozen=True)
class OntologyReadLimits:
    """Explicit offline ingestion caps; no hidden remote imports or unbounded reads."""

    max_bytes: int = 1_048_576
    max_triples: int = 10_000
    max_terms: int = 50_000

    def __post_init__(self) -> None:
        if type(self.max_bytes) is not int or self.max_bytes < 1:
            raise ValueError("max_bytes must be a positive integer")
        if type(self.max_triples) is not int or self.max_triples < 1:
            raise ValueError("max_triples must be a positive integer")
        if type(self.max_terms) is not int or self.max_terms < 1:
            raise ValueError("max_terms must be a positive integer")

    @classmethod
    def large(cls) -> OntologyReadLimits:
        """Opt-in preset for multi-thousand-term OBO/OWL ontologies (up to 64 MiB)."""
        return cls(max_bytes=64 * 1024 * 1024, max_triples=500_000, max_terms=200_000)

    def to_rdf_limits(self) -> RDFReadLimits:
        return RDFReadLimits(max_bytes=self.max_bytes, max_triples=self.max_triples)


def canonical_curie_id(raw_id: str) -> str:
    """Deterministically normalize an OBO CURIE or local name to ``onto:<snake>``."""
    cleaned = raw_id.strip()
    if cleaned.startswith("onto:") and ONTOLOGY_ID_PATTERN.fullmatch(cleaned):
        return cleaned
    slug = _SLUG_BAD_RE.sub("_", cleaned.lower().replace(":", "_").replace("-", "_")).strip("_")
    if not slug:
        raise ValueError(f"Cannot derive canonical onto: ID from {raw_id!r}")
    if not slug[0].isalpha():
        slug = "t_" + slug
    candidate = f"onto:{slug}"
    if not ONTOLOGY_ID_PATTERN.fullmatch(candidate):
        raise ValueError(f"Normalized ontology ID is invalid: {candidate!r}")
    return candidate


def _unescape_obo(text: str) -> str:
    return (
        text.replace(r"\"", '"')
        .replace(r"\\", "\\")
        .replace(r"\n", " ")
        .replace(r"\t", " ")
        .strip()
    )


def _strip_comment(value: str) -> str:
    """Strip unescaped OBO ``! comment`` suffixes from tag values."""
    escaped = False
    in_quotes = False
    for idx, ch in enumerate(value):
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
        elif ch == '"':
            in_quotes = not in_quotes
        elif ch == "!" and not in_quotes:
            return value[:idx].strip()
    return value.strip()


def _parse_synonym(raw_value: str) -> ScopedSynonym | None:
    match = _QUOTED_RE.match(raw_value.strip())
    if not match:
        return None
    raw_text = _unescape_obo(match.group(1))
    tail = (match.group(2) or "").strip()
    scope: Literal["EXACT", "RELATED", "NARROW", "BROAD"] = "EXACT"
    syn_type: str | None = None
    tail_match = _SYNONYM_TAIL_RE.match(tail)
    if tail_match:
        scope = tail_match.group(1)  # type: ignore[assignment]
        syn_type = tail_match.group(2)
    cleaned_text = _TRAILING_SCOPE_RE.sub("", raw_text).strip() or raw_text
    if not cleaned_text:
        return None
    return ScopedSynonym(text=cleaned_text, scope=scope, synonym_type=syn_type)


def _parse_def(raw_value: str) -> str:
    match = _QUOTED_RE.match(raw_value.strip())
    if match:
        return _unescape_obo(match.group(1))
    return _strip_comment(raw_value)


@dataclass
class _RawTerm:
    raw_id: str = ""
    name: str = ""
    definition: str = ""
    namespace: str | None = None
    subsets: list[str] = field(default_factory=list)
    parents: list[str] = field(default_factory=list)
    relationships: list[tuple[str, str]] = field(default_factory=list)
    synonyms: list[ScopedSynonym] = field(default_factory=list)
    alt_ids: list[str] = field(default_factory=list)
    is_obsolete: bool = False


@dataclass
class _RawTypedef:
    raw_id: str = ""
    name: str = ""
    definition: str = ""
    parents: list[str] = field(default_factory=list)
    transitive: bool = False
    symmetric: bool = False
    inverse_of: str | None = None
    is_obsolete: bool = False


def _flush_stanza(
    kind: str | None,
    current: _RawTerm | _RawTypedef | None,
    terms: list[_RawTerm],
    typedefs: list[_RawTypedef],
    max_terms: int,
) -> None:
    if kind == "Term" and isinstance(current, _RawTerm) and current.raw_id:
        if len(terms) >= max_terms:
            raise ValueError(f"OBO ontology exceeds max_terms ({max_terms})")
        terms.append(current)
    elif kind == "Typedef" and isinstance(current, _RawTypedef) and current.raw_id:
        typedefs.append(current)


def _apply_term_tag(current: _RawTerm, tag: str, val: str) -> int:
    if tag == "id":
        current.raw_id = _strip_comment(val).split()[0]
    elif tag == "name":
        current.name = _strip_comment(val)
    elif tag == "def":
        current.definition = _parse_def(val)
        return 1
    elif tag == "namespace":
        current.namespace = _strip_comment(val)
    elif tag == "subset":
        if sub := _strip_comment(val):
            current.subsets.append(sub)
    elif tag == "is_a":
        if parent_tok := _strip_comment(val).split()[0]:
            current.parents.append(parent_tok)
    elif tag == "relationship":
        parts = _strip_comment(val).split()
        if len(parts) >= 2:
            current.relationships.append((parts[0], parts[1]))
    elif tag == "synonym":
        if (syn := _parse_synonym(val)) is not None:
            current.synonyms.append(syn)
            return 1
    elif tag == "alt_id":
        if alt := _strip_comment(val).split()[0]:
            current.alt_ids.append(alt)
    elif tag == "is_obsolete":
        current.is_obsolete = _strip_comment(val).lower() == "true"
    elif tag in {"comment", "xref", "created_by", "creation_date", "replaced_by", "consider"}:
        return 1
    return 0


def _apply_typedef_tag(current: _RawTypedef, tag: str, val: str) -> int:
    if tag == "id":
        current.raw_id = _strip_comment(val).split()[0]
    elif tag == "name":
        current.name = _strip_comment(val)
    elif tag == "def":
        current.definition = _parse_def(val)
        return 1
    elif tag == "is_a":
        if parent_tok := _strip_comment(val).split()[0]:
            current.parents.append(parent_tok)
    elif tag == "is_transitive":
        current.transitive = _strip_comment(val).lower() == "true"
    elif tag == "is_symmetric":
        current.symmetric = _strip_comment(val).lower() == "true"
    elif tag == "inverse_of":
        if inv_tok := _strip_comment(val).split()[0]:
            current.inverse_of = inv_tok
    elif tag == "is_obsolete":
        current.is_obsolete = _strip_comment(val).lower() == "true"
    return 0


def _parse_obo_stanzas(
    text: str, max_terms: int
) -> tuple[str | None, list[_RawTerm], list[_RawTypedef], list[str], int]:
    version: str | None = None
    terms: list[_RawTerm] = []
    typedefs: list[_RawTypedef] = []
    unrecognized: list[str] = []
    annotation_count = 0
    stanza_kind: str | None = None
    current: _RawTerm | _RawTypedef | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            _flush_stanza(stanza_kind, current, terms, typedefs, max_terms)
            stanza_kind, current = None, None
            continue
        if line.startswith("[") and line.endswith("]"):
            _flush_stanza(stanza_kind, current, terms, typedefs, max_terms)
            stanza_kind = line[1:-1].strip()
            if stanza_kind == "Term":
                current = _RawTerm()
            elif stanza_kind == "Typedef":
                current = _RawTypedef()
            else:
                current = None
                unrecognized.append(f"skipped stanza [{stanza_kind}]")
            continue
        if ":" not in line:
            continue
        tag, raw_val = line.split(":", 1)
        tag, val = tag.strip(), raw_val.strip()
        if stanza_kind is None:
            if tag == "data-version":
                version = _strip_comment(val)
            elif tag == "import":
                unrecognized.append(f"ignored remote import: {_strip_comment(val)}")
        elif stanza_kind == "Term" and isinstance(current, _RawTerm):
            annotation_count += _apply_term_tag(current, tag, val)
        elif stanza_kind == "Typedef" and isinstance(current, _RawTypedef):
            annotation_count += _apply_typedef_tag(current, tag, val)

    _flush_stanza(stanza_kind, current, terms, typedefs, max_terms)
    return version, terms, typedefs, unrecognized, annotation_count


def _build_obo_properties(
    typedef_by_id: dict[str, _RawTypedef],
    prop_id_map: dict[str, str],
    active_prop_ids: set[str],
    unrecognized: list[str],
) -> list[OntologyProperty]:
    properties: list[OntologyProperty] = []
    seen_prop_names: set[str] = set()
    for raw_pid in sorted(typedef_by_id):
        td = typedef_by_id[raw_pid]
        pid = prop_id_map[raw_pid]
        status = OntologyStatus.RETIRED if td.is_obsolete else OntologyStatus.ACTIVE
        display = (td.name or raw_pid.replace("_", " ")).strip()
        if display.casefold() in seen_prop_names:
            display = f"{display} ({raw_pid})"
        seen_prop_names.add(display.casefold())

        parent_ids: list[str] = []
        for raw_p in td.parents:
            mapped = prop_id_map.get(raw_p)
            if mapped and mapped in active_prop_ids and mapped != pid:
                parent_ids.append(mapped)
            elif raw_p not in prop_id_map:
                unrecognized.append(f"external typedef parent {raw_pid} is_a {raw_p}")

        inv_mapped = None
        if td.inverse_of is not None:
            cand = prop_id_map.get(td.inverse_of)
            if cand and cand in active_prop_ids and cand != pid:
                inv_mapped = cand
            else:
                unrecognized.append(f"unresolved typedef inverse_of {raw_pid} -> {td.inverse_of}")

        entailment = (
            PropertyEntailment(
                transitive=td.transitive,
                symmetric=td.symmetric,
                inverse_of=inv_mapped,
            )
            if (td.transitive or td.symmetric or inv_mapped is not None)
            else None
        )
        properties.append(
            OntologyProperty(
                property_id=pid,
                name=display,
                definition=td.definition,
                parent_ids=tuple(sorted(set(parent_ids))),
                status=status,
                entailment=entailment,
            )
        )
    return properties


def _build_obo_classes(
    terms: list[_RawTerm],
    term_id_map: dict[str, str],
    active_term_raw_ids: set[str],
    prop_id_map: dict[str, str],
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
    for term in sorted(terms, key=lambda t: term_id_map[t.raw_id]):
        cid = term_id_map[term.raw_id]
        status = OntologyStatus.RETIRED if term.is_obsolete else OntologyStatus.ACTIVE
        name = term.name.strip() or term.raw_id
        if not term.name.strip():
            defaulted_names.append(cid)
        if name.casefold() in seen_tokens:
            name = f"{name} ({term.raw_id})"
        seen_tokens.add(cid.casefold())
        seen_tokens.add(name.casefold())

        parent_ids: list[str] = []
        class_rels: list[OntologyClassRelation] = []
        if not term.is_obsolete:
            for raw_p in term.parents:
                if raw_p in active_term_raw_ids and term_id_map[raw_p] != cid:
                    parent_ids.append(term_id_map[raw_p])
                elif raw_p not in term_id_map:
                    unrecognized.append(f"external is_a {term.raw_id} -> {raw_p}")
            for pred_raw, tgt_raw in term.relationships:
                pid = prop_id_map.get(pred_raw)
                if pid not in active_prop_ids:
                    unrecognized.append(
                        f"inactive/unknown relationship predicate {term.raw_id} {pred_raw} {tgt_raw}"
                    )
                elif tgt_raw in active_term_raw_ids:
                    class_rels.append(
                        OntologyClassRelation(
                            predicate_id=pid, target_class_id=term_id_map[tgt_raw]
                        )
                    )
                else:
                    unrecognized.append(f"external relationship {term.raw_id} {pred_raw} {tgt_raw}")

        aliases: list[str] = []
        dedup_scoped: list[ScopedSynonym] = []
        seen_scoped: set[tuple[str, str, str | None]] = set()
        for syn in term.synonyms:
            key = (syn.text, syn.scope, syn.synonym_type)
            if key not in seen_scoped:
                seen_scoped.add(key)
                dedup_scoped.append(syn)
            if (
                not term.is_obsolete
                and syn.scope == "EXACT"
                and syn.synonym_type is None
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
                definition=term.definition,
                parent_ids=tuple(sorted(set(parent_ids))),
                aliases=tuple(aliases),
                status=status,
                external_id=term.raw_id,
                namespace=term.namespace,
                subsets=tuple(sorted(set(term.subsets))),
                scoped_synonyms=tuple(dedup_scoped),
                relations=tuple(
                    sorted(set(class_rels), key=lambda r: (r.predicate_id, r.target_class_id))
                ),
            )
        )
    return classes, defaulted_names


def import_obo_document(
    data: bytes,
    *,
    limits: OntologyReadLimits | None = None,
    at: datetime = _DEFAULT_TIME,
) -> ImportedOntology:
    """Parse an OBO 1.4 byte payload into an :class:`ImportedOntology` offline."""
    active_limits = limits if limits is not None else OntologyReadLimits()
    if len(data) > active_limits.max_bytes:
        raise ValueError("Ontology exceeds max_bytes")

    version, terms, typedefs, unrecognized, annotation_count = _parse_obo_stanzas(
        data.decode("utf-8"), active_limits.max_terms
    )
    term_id_map = {term.raw_id: canonical_curie_id(term.raw_id) for term in terms}
    active_term_raw_ids = {term.raw_id for term in terms if not term.is_obsolete}

    typedef_by_id = {td.raw_id: td for td in typedefs}
    for term in terms:
        if not term.is_obsolete:
            for pred_raw, _ in term.relationships:
                typedef_by_id.setdefault(
                    pred_raw, _RawTypedef(raw_id=pred_raw, name=pred_raw.replace("_", " "))
                )

    prop_id_map = {raw_pid: canonical_curie_id(raw_pid) for raw_pid in typedef_by_id}
    active_prop_ids = {
        prop_id_map[raw_pid] for raw_pid, td in typedef_by_id.items() if not td.is_obsolete
    }
    reserved_tokens = {
        *(prop_id_map[r].casefold() for r, td in typedef_by_id.items() if not td.is_obsolete),
        *(
            (td.name or r).strip().casefold()
            for r, td in typedef_by_id.items()
            if not td.is_obsolete
        ),
        *(term_id_map[t.raw_id].casefold() for t in terms if not t.is_obsolete),
        *((t.name or t.raw_id).strip().casefold() for t in terms if not t.is_obsolete),
    }

    properties = _build_obo_properties(typedef_by_id, prop_id_map, active_prop_ids, unrecognized)
    classes, defaulted_names = _build_obo_classes(
        terms,
        term_id_map,
        active_term_raw_ids,
        prop_id_map,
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
