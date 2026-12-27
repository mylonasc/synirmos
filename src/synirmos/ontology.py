"""Use ontology-guided extraction without authoring or publishing release artifacts."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path

from pydantic import Field, JsonValue

from .core.contracts import ArtifactSpec
from .core.primitives import FrozenModel
from .parsing.ontology import (
    StructuralPack,
    native_label_map,
    native_predicate_map,
    structural_release,
)
from .processing.ontology.artifacts import validate_release
from .processing.ontology.models import (
    ONTOLOGY_ID_PATTERN,
    OntologyClass,
    OntologyProperty,
    OntologyRelease,
    PropertyChainDeclaration,
    PropertyEntailment,
)
from .processing.ontology.native import CompiledRelease, NativeOntologyCompiler
from .processing.ontology.obo import OntologyReadLimits, import_obo_document
from .processing.ontology.owl import import_owl_document
from .processing.ontology.rdf import (
    DEFAULT_BASE_IRI,
    ImportReport,
    RDFReadLimits,
    import_ontology_document,
)
from .processing.ontology.registry import OntologyRegistry
from .processing.ontology.tbox import TBoxIndex, tbox_index_for
from .processing.ontology.vocabulary import (
    OntologySlice,
    Vocabulary,
    natural_phrase_label,
    slice_release,
)

# Definition metadata only, never an assertion of source availability.
_DEFINITION_TIME = datetime(1970, 1, 1, tzinfo=UTC)


class _Specification(FrozenModel):
    entities: tuple[str, ...] | dict[str, dict[str, JsonValue]] = ()
    relations: dict[str, dict[str, JsonValue]] = Field(default_factory=dict)


def _identifier(name: str) -> str:
    if not isinstance(name, str):
        raise ValueError("Ontology term names must be strings")
    identifier = (
        name
        if name.startswith("onto:")
        else "onto:" + natural_phrase_label(name).lower().replace(" ", "_")
    )
    if not ONTOLOGY_ID_PATTERN.fullmatch(identifier):
        raise ValueError(f"Expected an onto: ID or a simple name, got {name!r}")
    return identifier


def _references(value) -> tuple[str, ...]:
    values = (value,) if isinstance(value, str) else value
    if not isinstance(values, (list, tuple)):
        raise ValueError("Expected a term name or a sequence of term names")
    return tuple(_identifier(name) for name in values)


def _member(name: str, definition: dict, kind: str):
    data = dict(definition)
    if "class_id" in data or "property_id" in data:
        raise ValueError("Use a canonical onto: ID as the mapping key, not an ID field")
    data.setdefault("name", name.removeprefix("onto:").replace("_", " "))
    if "parents" in data:
        if "parent_ids" in data:
            raise ValueError("Choose parents or parent_ids, not both")
        data["parent_ids"] = _references(data.pop("parents"))
    if kind == "class":
        return OntologyClass(class_id=_identifier(name), **data)
    for single, plural in (("domain", "domains"), ("range", "ranges")):
        if single in data:
            if plural in data:
                raise ValueError(f"Choose {single} or {plural}, not both")
            data[plural] = _references(data.pop(single))
    ent_keys = {k: data.pop(k) for k in ("inverse_of", "symmetric", "transitive") if k in data}
    if ent_keys:
        if "entailment" in data:
            raise ValueError(
                "Choose entailment or shorthand keys (inverse_of/symmetric/transitive)"
            )
        if ent_keys.get("inverse_of") is not None:
            ent_keys["inverse_of"] = _identifier(ent_keys["inverse_of"])
        data["entailment"] = PropertyEntailment(**ent_keys)
    elif isinstance(data.get("entailment"), dict) and data["entailment"].get("inverse_of"):
        ent_copy = dict(data["entailment"])
        ent_copy["inverse_of"] = _identifier(ent_copy["inverse_of"])
        data["entailment"] = PropertyEntailment(**ent_copy)
    if "chains" in data and isinstance(data["chains"], (list, tuple)):
        normalized_chains = []
        for chain in data["chains"]:
            if isinstance(chain, PropertyChainDeclaration):
                normalized_chains.append(chain)
            elif isinstance(chain, dict):
                steps = tuple(_identifier(s) for s in chain.get("steps", ()))
                normalized_chains.append(PropertyChainDeclaration(steps=steps))
            elif isinstance(chain, (list, tuple)):
                normalized_chains.append(
                    PropertyChainDeclaration(steps=tuple(_identifier(s) for s in chain))
                )
            else:
                raise ValueError(f"Invalid property chain specification: {chain!r}")
        data["chains"] = tuple(normalized_chains)
    return OntologyProperty(property_id=_identifier(name), **data)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key!r}")
        result[key] = value
    return result


@dataclass(frozen=True)
class Ontology:
    """One immutable definition with shared extraction and native reasoning views."""

    _release: OntologyRelease

    def __post_init__(self):
        validate_release(self._release)

    @classmethod
    def _from_registry(cls, registry: OntologyRegistry):
        # One internal definition snapshot, no export/import or persistence lifecycle.
        registry = registry.model_copy(
            update={
                "classes": tuple(sorted(registry.classes, key=lambda c: c.class_id)),
                "properties": tuple(sorted(registry.properties, key=lambda p: p.property_id)),
            }
        )
        return cls(
            registry.release("local-v1", at=_DEFINITION_TIME, created_by="synirmos:ontology")
        )

    @classmethod
    def from_dict(cls, definition: dict):
        spec = _Specification.model_validate(definition)
        entities = spec.entities
        if not isinstance(entities, dict):
            # Do not collapse duplicate declarations into a dictionary.
            classes = tuple(_member(name, {}, "class") for name in entities)
        else:
            classes = tuple(_member(name, item, "class") for name, item in entities.items())
        registry = OntologyRegistry(
            updated_at=_DEFINITION_TIME,
            classes=classes,
            properties=tuple(
                _member(name, item, "property") for name, item in spec.relations.items()
            ),
        )
        return cls._from_registry(registry)

    @classmethod
    def import_file(
        cls,
        path: str | Path,
        *,
        base_iri: str = DEFAULT_BASE_IRI,
        max_bytes: int | None = None,
        limits: OntologyReadLimits | None = None,
    ) -> tuple[Ontology, ImportReport | None]:
        """Read one local JSON, Turtle, N-Triples, OBO 1.4 or OWL/RDF-XML file with report."""
        if limits is not None and max_bytes is not None:
            raise ValueError("Pass either max_bytes or limits, not both")
        if limits is not None:
            if not isinstance(limits, OntologyReadLimits):
                raise TypeError("limits must be an OntologyReadLimits instance")
            active_limits = limits
        elif max_bytes is not None:
            if type(max_bytes) is not int or max_bytes < 1:
                raise ValueError("max_bytes must be a positive integer")
            active_limits = OntologyReadLimits(max_bytes=max_bytes)
        else:
            active_limits = OntologyReadLimits()

        target = Path(path)
        formats = {".ttl": "turtle", ".nt": "nt", ".json": "json", ".obo": "obo", ".owl": "owl"}
        if target.suffix not in formats:
            raise ValueError("Expected .json, .ttl, .nt, .obo or .owl ontology file")
        if not target.is_file():
            raise ValueError("Expected a local regular file")
        with target.open("rb") as file:
            data = file.read(active_limits.max_bytes + 1)
        if len(data) > active_limits.max_bytes:
            raise ValueError("Ontology exceeds max_bytes")
        fmt = formats[target.suffix]
        if fmt == "json":
            return cls.from_dict(json.loads(data, object_pairs_hook=_unique_object)), None
        if fmt == "obo":
            imported = import_obo_document(data, limits=active_limits, at=_DEFINITION_TIME)
            return cls._from_registry(imported.registry), imported.report
        if fmt == "owl":
            imported = import_owl_document(data, limits=active_limits, at=_DEFINITION_TIME)
            return cls._from_registry(imported.registry), imported.report
        imported = import_ontology_document(
            data,
            document_format=fmt,
            base_iri=base_iri,
            limits=RDFReadLimits(
                max_bytes=active_limits.max_bytes, max_triples=active_limits.max_triples
            ),
            at=_DEFINITION_TIME,
        )
        return cls._from_registry(imported.registry), imported.report

    @classmethod
    def load(
        cls,
        path: str | Path,
        *,
        base_iri: str = DEFAULT_BASE_IRI,
        max_bytes: int | None = None,
        limits: OntologyReadLimits | None = None,
    ):
        """Read one local JSON, Turtle, N-Triples, OBO 1.4 or OWL/RDF-XML file offline."""
        ontology, _ = cls.import_file(path, base_iri=base_iri, max_bytes=max_bytes, limits=limits)
        return ontology

    @classmethod
    def structural(cls, *packs: StructuralPack) -> Ontology:
        """Build the built-in structural ontology for document, code, and/or git enrichments."""
        return cls(structural_release(*packs))

    @classmethod
    def compose(cls, *ontologies: Ontology) -> Ontology:
        """Merge compatible ontology definitions without silently dropping conflicts."""
        if not ontologies:
            raise ValueError("Expected at least one Ontology to compose")
        if any(not isinstance(item, Ontology) for item in ontologies):
            raise TypeError("Ontology.compose expects Ontology instances")
        classes: dict[str, OntologyClass] = {}
        properties: dict[str, OntologyProperty] = {}
        for item in ontologies:
            for member in item._release.classes:
                existing = classes.get(member.class_id)
                if existing is not None and existing != member:
                    raise ValueError(f"Conflicting ontology class definition: {member.class_id!r}")
                classes[member.class_id] = member
            for member in item._release.properties:
                existing = properties.get(member.property_id)
                if existing is not None and existing != member:
                    raise ValueError(
                        f"Conflicting ontology property definition: {member.property_id!r}"
                    )
                properties[member.property_id] = member
        return cls._from_registry(
            OntologyRegistry(
                updated_at=_DEFINITION_TIME,
                classes=tuple(classes.values()),
                properties=tuple(properties.values()),
            )
        )

    def native_labels(self) -> dict[str, str]:
        """Collision-checked ``onto:class_id -> NativeLabel`` mapping for this ontology."""
        return native_label_map(self._release)

    def native_predicates(self) -> dict[str, str]:
        """Collision-checked ``onto:property_id -> NATIVE_PREDICATE`` map for object properties."""
        return native_predicate_map(self._release)

    @property
    def fingerprint(self) -> str:
        return self._release.fingerprint

    @cached_property
    def tbox(self) -> TBoxIndex:
        return tbox_index_for(self._release)

    @cached_property
    def compiled(self) -> CompiledRelease:
        return NativeOntologyCompiler().compile(self._release)

    @property
    def schema(self):
        return self.compiled.schema

    @cached_property
    def vocabulary(self) -> Vocabulary:
        return Vocabulary.from_release(self._release, self.schema)

    def full_slice(self) -> OntologySlice:
        """Return the unpruned working slice covering the full authoritative schema."""
        return OntologySlice(
            sub_schema=self.schema,
            vocabulary=self.vocabulary,
            parent_ontology_fingerprint=self.fingerprint,
            parent_schema_fingerprint=self.schema.fingerprint,
        )

    def slice(
        self,
        *,
        class_ids: Iterable[str] | None = None,
        predicate_ids: Iterable[str] | None = None,
        include_ancestors: bool = True,
        include_domain_range_classes: bool = False,
        selector_spec: ArtifactSpec | None = None,
        diagnostics: tuple[str, ...] = (),
    ) -> OntologySlice:
        """Derive a bounded, self-consistent proposer slice from this ontology."""
        return slice_release(
            self._release,
            self.schema,
            class_ids=class_ids,
            predicate_ids=predicate_ids,
            include_ancestors=include_ancestors,
            include_domain_range_classes=include_domain_range_classes,
            selector_spec=selector_spec,
            diagnostics=diagnostics,
        )
