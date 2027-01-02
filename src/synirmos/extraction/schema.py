"""Caller-supplied extraction vocabulary; no ontology compiler or agent dependency."""

from __future__ import annotations

import json
from functools import cached_property
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, RootModel, WithJsonSchema, field_validator, model_serializer

from ..core.attributes import DatatypeProperty
from ..core.contracts import ContractModel, NonBlank, canonical_json, json_fingerprint
from ..core.graph import Properties

_ConstraintJSON = Annotated[
    str,
    WithJsonSchema(
        {
            "type": "object",
            "additionalProperties": {"type": "array", "items": {"type": "string", "minLength": 1}},
        }
    ),
]


class ClassAlternatives(RootModel[_ConstraintJSON]):
    """Deeply immutable finite class sets, encoded as ordinary JSON maps."""

    model_config = ConfigDict(frozen=True)

    @field_validator("root", mode="before")
    @classmethod
    def object_json(cls, value):
        if not isinstance(value, dict):
            raise ValueError("class alternatives must be a mapping")
        result = {}
        for key, options in value.items():
            if (
                not isinstance(key, str)
                or not key.strip()
                or not isinstance(options, (tuple, list))
            ):
                raise ValueError("class alternatives require nonblank predicates and class lists")
            if any(not isinstance(i, str) or not i.strip() for i in options):
                raise ValueError("class alternatives require nonblank class IDs")
            result[key] = sorted(set(options))
        return canonical_json(result)

    @model_serializer
    def to_dict(self) -> dict[str, list[str]]:
        return json.loads(self.root)

    def __contains__(self, key: str) -> bool:
        return key in self.to_dict()

    def get(self, key: str) -> tuple[str, ...]:
        return tuple(self.to_dict().get(key, ()))


class AttributeRule(ContractModel):
    property_id: NonBlank
    datatype: DatatypeProperty
    entity_classes: tuple[NonBlank, ...] = ()

    @field_validator("property_id")
    @classmethod
    def require_onto_prefix(cls, value: str) -> str:
        if not value.startswith("onto:"):
            raise ValueError(f"attribute property_id must start with 'onto:': {value!r}")
        return value


class ExtractionSchema(ContractModel):
    """Allowed classes/predicates with optional domain/range alternatives.

    Multiple allowed domain/range classes are alternatives, not conjunctive
    native axioms. Missing constraints mean unconstrained; an explicit empty set
    forbids every class. v2 maps are deeply immutable, not frozen mutable dicts.
    """

    schema_version: Literal[2] = 2
    allowed_classes: tuple[NonBlank, ...] = ()
    allowed_predicates: tuple[NonBlank, ...] = ()
    domains: ClassAlternatives = Field(default_factory=lambda: ClassAlternatives({}))
    ranges: ClassAlternatives = Field(default_factory=lambda: ClassAlternatives({}))
    attribute_rules: tuple[AttributeRule, ...] = ()

    @field_validator("attribute_rules")
    @classmethod
    def unique_attribute_rules(cls, rules):
        if len({rule.property_id for rule in rules}) != len(rules):
            raise ValueError("duplicate attribute declarations")
        return tuple(sorted(rules, key=lambda rule: rule.property_id))

    @model_serializer(mode="wrap")
    def preserve_default_identity(self, handler):
        fields = handler(self)
        if not self.attribute_rules:
            fields.pop("attribute_rules", None)
        return fields

    def check_attributes(
        self, attributes: Properties, *, owner: str, relation: bool = False
    ) -> None:
        allowed = {
            r.property_id: r.datatype
            for r in self.attribute_rules
            if owner in (r.datatype.relation_predicates if relation else r.entity_classes)
        }
        for key, value in attributes.to_dict().items():
            if key not in allowed or not key.startswith("onto:"):
                raise ValueError(f"attribute {key!r} is not declared for {owner!r}")
            allowed[key].check_value(value)

    @cached_property
    def fingerprint(self) -> str:
        return json_fingerprint(self.model_dump(mode="json"))

    def check_class(self, class_id: str) -> None:
        if class_id not in self.allowed_classes:
            raise ValueError(f"class {class_id!r} not in extraction schema")

    def check_predicate(self, predicate_id: str, subject_class: str, object_class: str) -> None:
        self.check_class(subject_class)
        self.check_class(object_class)
        if predicate_id not in self.allowed_predicates:
            raise ValueError(f"predicate {predicate_id!r} not in extraction schema")
        domains = self.domains.get(predicate_id)
        if predicate_id in self.domains and subject_class not in domains:
            raise ValueError(f"predicate {predicate_id!r} domain excludes {subject_class!r}")
        ranges = self.ranges.get(predicate_id)
        if predicate_id in self.ranges and object_class not in ranges:
            raise ValueError(f"predicate {predicate_id!r} range excludes {object_class!r}")
