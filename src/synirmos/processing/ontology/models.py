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
from typing import Self

from pydantic import Field, StrictBool, field_validator, model_serializer, model_validator

from ...core.attributes import DatatypeProperty
from ...core.contracts import SHA256, ArtifactSpec, ContractModel, NonBlank
from ...core.models import FrozenModel

__all__ = [
    "ClassKey",
    "CompilationBinding",
    "ONTOLOGY_ID_PATTERN",
    "OntologyClass",
    "OntologyProperty",
    "OntologyRelease",
    "OntologyStatus",
    "PropertyEntailment",
    "PropertyChainDeclaration",
    "PropertyIdentity",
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


class OntologyClass(FrozenModel):
    class_id: str
    name: str
    definition: str = ""
    parent_ids: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    status: OntologyStatus = OntologyStatus.ACTIVE
    introduced_in: str = "v1"
    keys: tuple[ClassKey, ...] = ()

    def __init__(self, **data) -> None:
        super().__init__(**data)
        if not ONTOLOGY_ID_PATTERN.match(self.class_id):
            raise ValueError(f"Invalid ontology class ID: {self.class_id!r}")
        if not self.name.strip():
            raise ValueError("Ontology class names must not be blank")

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        # Existing release fingerprints are hash-bound to the field layout;
        # a class without key declarations keeps the pre-identity layout.
        data = handler(self)
        if not self.keys:
            data.pop("keys", None)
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
            or self.identity
            or self.contextualizing
        ):
            raise ValueError(
                "datatype properties cannot declare object ranges, parents, traversal, "
                "Horn axioms, or identity signals"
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
        if self.identity is None:
            data.pop("identity", None)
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
