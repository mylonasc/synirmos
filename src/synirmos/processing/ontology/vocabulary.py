"""One detached model-facing vocabulary over the canonical ontology identifiers."""

import re
from dataclasses import dataclass

from ...extraction.schema import ExtractionSchema
from .compiler import compile_schema
from .models import OntologyClass, OntologyProperty, OntologyRelease

_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def natural_phrase_label(name: str) -> str:
    """Split CamelCase and underscores without changing canonical ontology IDs."""
    words = _CAMEL_BOUNDARY.sub(" ", name.replace("_", " ")).split()
    return " ".join(word if word.isupper() else word.lower() for word in words)


def _projected_names(names: dict[str, str]) -> dict[str, str]:
    projected, taken = {}, set()
    for entity_id in sorted(names):
        raw = names[entity_id]
        phrase = natural_phrase_label(raw)
        label = phrase if phrase.casefold() not in taken else raw
        if label.strip().casefold() in taken:
            raise ValueError(f"Model label collision: {label!r}")
        projected[entity_id] = label
        taken.add(label.strip().casefold())
    return projected


@dataclass(frozen=True)
class Vocabulary:
    classes: tuple[OntologyClass, ...]
    properties: tuple[OntologyProperty, ...]

    @classmethod
    def from_release(cls, release: OntologyRelease, schema: ExtractionSchema | None = None):
        schema = compile_schema(release) if schema is None else schema
        return cls(
            tuple(c for c in release.classes if c.class_id in schema.allowed_classes),
            tuple(p for p in release.properties if p.property_id in schema.allowed_predicates),
        )

    def entity_labels(self, *, projected: bool = True) -> dict[str, str]:
        names = {c.class_id: c.name for c in self.classes}
        return _projected_names(names) if projected else names

    def relation_labels(self, *, projected: bool = True) -> dict[str, str]:
        names = {p.property_id: p.name for p in self.properties}
        return _projected_names(names) if projected else names

    def aliases(self) -> dict[str, tuple[str, ...]]:
        """Names and aliases for linking; no alias becomes another canonical ID."""
        return {
            **{c.class_id: (c.name, *c.aliases) for c in self.classes},
            **{p.property_id: (p.name, *p.aliases) for p in self.properties},
        }

    def extractor_options(self, *, projected: bool = True, descriptions: bool = True) -> dict:
        """Options for GLiNER/Relex; select descriptions without altering the ontology."""
        if type(projected) is not bool or type(descriptions) is not bool:
            raise ValueError("Vocabulary options must be booleans")
        return {
            "class_labels": self.entity_labels(projected=projected),
            "predicate_labels": self.relation_labels(projected=projected),
            "label_descriptions": {
                c.class_id: c.definition
                for c in self.classes
                if descriptions and c.definition.strip()
            },
            "predicate_descriptions": {
                p.property_id: p.definition
                for p in self.properties
                if descriptions and p.definition.strip()
            },
        }
