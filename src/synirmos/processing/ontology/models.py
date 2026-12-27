"""Ontology metamodel: versioned classes, properties, and releases.

The ontology is the single semantic contract for extraction and
retrieval. This module defines the internal representation (plain
``FrozenModel``s, no OWL/SHACL engine): human-readable stable IDs of the
form ``onto:snake_name``, subclass/subproperty hierarchies, domain/range
constraints, aliases, lifecycle status, and retrieval tags
(``contextualizing``) that later drive graph traversal without code
changes.
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Literal, Self

from pydantic import (
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_serializer,
    model_validator,
)

from ...core.attributes import DatatypeProperty
from ...core.contracts import SHA256, ArtifactSpec, ContractModel, NonBlank
from ...core.models import FrozenModel
from .named import ClassHorn, PropertyHorn

__all__ = [
    "ClassKey",
    "ClassValidation",
    "CountBound",
    "ExclusiveProperties",
    "PropertyValidation",
    "CompilationBinding",
    "ONTOLOGY_ID_PATTERN",
    "OntologyClass",
    "OntologyClassRelation",
    "OntologyProperty",
    "OntologyRelease",
    "OntologyStatus",
    "PropertyEntailment",
    "PropertyChainDeclaration",
    "PropertyIdentity",
    "ScopedSynonym",
    "class_id_for",
    "property_id_for",
]

ONTOLOGY_ID_PATTERN = re.compile(r"^onto:[a-z][a-z0-9_]*$")


class OntologyStatus(StrEnum):
    PROPOSED = "proposed"
    ACTIVE = "active"
    DEPRECATED = "deprecated"
    RETIRED = "retired"


def class_id_for(name: str) -> str:
    """Derive a stable, human-readable class ID from a display name."""

    slug = re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")
    if not slug:
        raise ValueError("Ontology class names must contain alphanumeric characters")
    return f"onto:{slug}"


def property_id_for(name: str) -> str:
    """Derive a stable, human-readable property ID from a display name."""

    slug = re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")
    if not slug:
        raise ValueError("Ontology property names must contain alphanumeric characters")
    return f"onto:{slug}"


class CountBound(FrozenModel):
    property_id: str
    minimum: StrictInt = Field(default=0, ge=0)
    maximum: StrictInt | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def check_bounds(self) -> Self:
        if self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("minimum exceeds maximum")
        if not self.minimum and self.maximum is None:
            raise ValueError("empty cardinality bound")
        return self


class ExclusiveProperties(FrozenModel):
    properties: tuple[str, ...] = Field(min_length=2, max_length=64)
    mode: Literal["one-of", "at-most-one"] = "one-of"

    @field_validator("properties")
    @classmethod
    def distinct(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(values)) != len(values):
            raise ValueError("exclusive properties must be distinct")
        return values


class ClassValidation(FrozenModel):
    """Structural constraints explicitly close this class for validation only."""

    disjoint_with: tuple[str, ...] = ()
    required: tuple[str, ...] = ()
    cardinalities: tuple[CountBound, ...] = ()
    exclusive: tuple[ExclusiveProperties, ...] = ()

    @property
    def closed(self) -> bool:
        return bool(self.required or self.cardinalities or self.exclusive)

    @model_validator(mode="after")
    def check(self) -> Self:
        if not self.closed and not self.disjoint_with:
            raise ValueError("empty class validation declaration")
        for group in (
            self.disjoint_with,
            self.required,
            tuple(b.property_id for b in self.cardinalities),
            tuple(frozenset(g.properties) for g in self.exclusive),
        ):
            if len(set(group)) != len(group):
                raise ValueError("duplicate class validation constraint")
        return self


class PropertyValidation(FrozenModel):
    disjoint_with: tuple[str, ...] = ()
    irreflexive: StrictBool = False
    functional_conflict: StrictBool = False

    @model_validator(mode="after")
    def check(self) -> Self:
        if not (self.disjoint_with or self.irreflexive or self.functional_conflict):
            raise ValueError("empty property validation declaration")
        if len(set(self.disjoint_with)) != len(self.disjoint_with):
            raise ValueError("duplicate disjoint property")
        return self


class ScopedSynonym(FrozenModel):
    """Scoped OBO/OWL synonym retained for hybrid indexing without forcing label bijection."""

    text: NonBlank
    scope: Literal["EXACT", "RELATED", "NARROW", "BROAD"] = "EXACT"
    synonym_type: str | None = None

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        if self.synonym_type is None:
            data.pop("synonym_type", None)
        return data


class OntologyClassRelation(FrozenModel):
    """Class-level TBox relation (e.g. OBO ``part_of`` / ``develops_from`` or OWL existential)."""

    predicate_id: str
    target_class_id: str

    @model_validator(mode="after")
    def check_ids(self) -> Self:
        if not ONTOLOGY_ID_PATTERN.fullmatch(self.predicate_id):
            raise ValueError(f"Invalid TBox relation predicate ID: {self.predicate_id!r}")
        if not ONTOLOGY_ID_PATTERN.fullmatch(self.target_class_id):
            raise ValueError(f"Invalid TBox relation target class ID: {self.target_class_id!r}")
        return self


class OntologyClass(FrozenModel):
    class_id: str
    name: str
    definition: str = ""
    parent_ids: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    status: OntologyStatus = OntologyStatus.ACTIVE
    introduced_in: str = "v1"
    keys: tuple[ClassKey, ...] = ()
    validation: ClassValidation | None = None
    horn: ClassHorn | None = None
    external_id: str | None = None
    namespace: str | None = None
    subsets: tuple[str, ...] = ()
    scoped_synonyms: tuple[ScopedSynonym, ...] = ()
    relations: tuple[OntologyClassRelation, ...] = ()

    def __init__(self, **data) -> None:
        super().__init__(**data)
        if not ONTOLOGY_ID_PATTERN.match(self.class_id):
            raise ValueError(f"Invalid ontology class ID: {self.class_id!r}")
        if not self.name.strip():
            raise ValueError("Ontology class names must not be blank")

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        # Existing release fingerprints are hash-bound to the field layout;
        # optional fields omit themselves when empty/None to preserve identity.
        data = handler(self)
        if not self.keys:
            data.pop("keys", None)
        if self.horn is None:
            data.pop("horn", None)
        if self.validation is None:
            data.pop("validation", None)
        if self.external_id is None:
            data.pop("external_id", None)
        if self.namespace is None:
            data.pop("namespace", None)
        if not self.subsets:
            data.pop("subsets", None)
        if not self.scoped_synonyms:
            data.pop("scoped_synonyms", None)
        if not self.relations:
            data.pop("relations", None)
        return data


class PropertyEntailment(FrozenModel):
    """Opt-in Horn declarations, independent of extraction and review policy."""

    transitive: StrictBool = False
    symmetric: StrictBool = False
    inverse_of: str | None = None

    @model_validator(mode="after")
    def check_declarations(self) -> Self:
        if self.inverse_of is not None and not ONTOLOGY_ID_PATTERN.fullmatch(self.inverse_of):
            raise ValueError("inverse_of must be an ontology property ID")
        if not (self.transitive or self.symmetric or self.inverse_of):
            raise ValueError("empty property entailment declaration")
        return self


class PropertyChainDeclaration(FrozenModel):
    """Ordered role composition whose result is the declaring property.

    ``PropertyChainDeclaration(steps=(p, q))`` on ``r`` means
    ``r(X, Z) :- p(X, Y), q(Y, Z)``: step order is significant, repetition is
    allowed, and the composition is native entailment — it is never a
    single-step retrieval expansion.
    """

    steps: tuple[str, ...]

    @field_validator("steps")
    @classmethod
    def check_steps(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not 2 <= len(value) <= 8:
            raise ValueError("property chains must declare between 2 and 8 steps")
        for item in value:
            if not ONTOLOGY_ID_PATTERN.fullmatch(item):
                raise ValueError("chain steps must be ontology property IDs")
        return value


class PropertyIdentity(FrozenModel):
    """Functional/inverse-functional signals; declarations never approve merges."""

    functional: StrictBool = False
    inverse_functional: StrictBool = False

    @model_validator(mode="after")
    def check_declarations(self) -> Self:
        if not (self.functional or self.inverse_functional):
            raise ValueError("empty property identity declaration")
        return self


class ClassKey(FrozenModel):
    """One HasKey group: class members distinguished by these object properties."""

    properties: tuple[str, ...] = Field(min_length=1, max_length=64)

    @field_validator("properties")
    @classmethod
    def check_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("key properties must be distinct")
        for item in value:
            if not ONTOLOGY_ID_PATTERN.fullmatch(item):
                raise ValueError("key properties must be ontology property IDs")
        return value


class OntologyProperty(FrozenModel):
    property_id: str
    name: str
    definition: str = ""
    domains: tuple[str, ...] = ()
    ranges: tuple[str, ...] = ()
    parent_ids: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    contextualizing: bool = False
    status: OntologyStatus = OntologyStatus.ACTIVE
    introduced_in: str = "v1"
    entailment: PropertyEntailment | None = None
    chains: tuple[PropertyChainDeclaration, ...] = ()
    identity: PropertyIdentity | None = None
    validation: PropertyValidation | None = None
    horn: PropertyHorn | None = None
    datatype: DatatypeProperty | None = None

    def __init__(self, **data) -> None:
        super().__init__(**data)
        if not ONTOLOGY_ID_PATTERN.match(self.property_id):
            raise ValueError(f"Invalid ontology property ID: {self.property_id!r}")
        if not self.name.strip():
            raise ValueError("Ontology property names must not be blank")
        if self.datatype is not None and (
            self.ranges
            or self.parent_ids
            or self.entailment
            or self.horn
            or self.identity
            or self.validation
            or self.contextualizing
        ):
            raise ValueError(
                "datatype properties cannot declare object ranges, parents, traversal, "
                "Horn axioms, object validation, or identity signals"
            )
        if self.chains:
            if self.datatype is not None:
                raise ValueError("datatype properties cannot declare property chains")
            if len({chain.steps for chain in self.chains}) != len(self.chains):
                raise ValueError("duplicate property chain declarations")
            if any(self.property_id in chain.steps for chain in self.chains):
                raise ValueError(
                    "property chains cannot derive from themselves; declare transitivity instead"
                )

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        # Existing release fingerprints and persisted compilation bindings are
        # hash-bound to the field layout. No declaration means the old layout.
        data = handler(self)
        if self.entailment is None:
            data.pop("entailment", None)
        if not self.chains:
            data.pop("chains", None)
        if self.horn is None:
            data.pop("horn", None)
        if self.identity is None:
            data.pop("identity", None)
        if self.validation is None:
            data.pop("validation", None)
        if self.datatype is None:
            data.pop("datatype", None)
        return data


class OntologyRelease(FrozenModel):
    version: str
    fingerprint: str
    classes: tuple[OntologyClass, ...] = ()
    properties: tuple[OntologyProperty, ...] = ()
    created_at: datetime
    created_by: str = ""
    supersedes: str | None = None


class CompilationBinding(ContractModel):
    """Serializable exact application/native linkage; no native framework types."""

    release_fingerprint: NonBlank
    release_artifact_fingerprint: SHA256
    extraction_schema_fingerprint: SHA256
    native_revision: SHA256
    native_profile: NonBlank
    mapping: ArtifactSpec
    extraction_only_constraints: tuple[NonBlank, ...] = ()
