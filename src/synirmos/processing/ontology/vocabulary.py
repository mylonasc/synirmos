"""One detached model-facing vocabulary and bounded slice over canonical ontology IDs."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from ...core.contracts import ArtifactSpec, json_fingerprint
from ...extraction.schema import AttributeRule, ClassAlternatives, ExtractionSchema
from .compiler import compile_schema
from .models import OntologyClass, OntologyProperty, OntologyRelease
from .tbox import tbox_index_for

_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")

FULL_ONTOLOGY_SELECTOR_SPEC = ArtifactSpec(
    implementation="synirmos.processing.ontology.vocabulary:FullOntologySlice",
    implementation_version="1",
    config_fingerprint=json_fingerprint({"mode": "full"}),
)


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


@dataclass(frozen=True)
class OntologySlice:
    """Bounded proposer working vocabulary decoupled from the full authoritative schema.

    ``parent_schema_fingerprint`` remains bound to the full authoritative
    ``ExtractionSchema`` (used by ``validate_proposal`` and governed
    ``publish_approved``), while ``slice_fingerprint`` identifies the exact
    subset exposed to a proposer for honest caching and audit receipts.
    """

    sub_schema: ExtractionSchema
    vocabulary: Vocabulary
    parent_ontology_fingerprint: str
    parent_schema_fingerprint: str
    selector_spec: ArtifactSpec = FULL_ONTOLOGY_SELECTOR_SPEC
    diagnostics: tuple[str, ...] = ()

    @property
    def slice_fingerprint(self) -> str:
        return json_fingerprint(
            {
                "parent_ontology": self.parent_ontology_fingerprint,
                "parent_schema": self.parent_schema_fingerprint,
                "sub_schema": self.sub_schema.fingerprint,
                "classes": [c.class_id for c in self.vocabulary.classes],
                "properties": [p.property_id for p in self.vocabulary.properties],
                "selector": self.selector_spec.fingerprint,
            }
        )

    def extractor_options(self, *, projected: bool = True, descriptions: bool = True) -> dict:
        return self.vocabulary.extractor_options(projected=projected, descriptions=descriptions)


def slice_release(
    release: OntologyRelease,
    full_schema: ExtractionSchema,
    *,
    class_ids: Iterable[str] | None = None,
    predicate_ids: Iterable[str] | None = None,
    include_ancestors: bool = True,
    include_domain_range_classes: bool = False,
    selector_spec: ArtifactSpec | None = None,
    diagnostics: tuple[str, ...] = (),
) -> OntologySlice:
    """Build a self-consistent bounded :class:`OntologySlice` from a validated release."""
    tbox = tbox_index_for(release)
    active_classes = tbox.active_classes
    active_object_props = tbox.active_object_properties

    if class_ids is None:
        kept_classes: set[str] = set(full_schema.allowed_classes)
    else:
        kept_classes = set()
        for raw in class_ids:
            cid = tbox.native_label_to_id.get(raw, raw)
            if cid not in active_classes:
                raise ValueError(f"Unknown or inactive ontology class in slice: {raw!r}")
            kept_classes.add(cid)
            if include_ancestors:
                kept_classes.update(tbox.ancestors_of(cid))

    if predicate_ids is None:
        candidate_preds = tuple(full_schema.allowed_predicates)
    else:
        seen_preds: list[str] = []
        for raw in predicate_ids:
            pid = tbox.native_predicate_to_id.get(raw, raw)
            if pid not in active_object_props:
                raise ValueError(f"Unknown or inactive ontology property in slice: {raw!r}")
            if pid not in seen_preds:
                seen_preds.append(pid)
        candidate_preds = tuple(seen_preds)

    if include_domain_range_classes:
        for pid in candidate_preds:
            prop = active_object_props[pid]
            for cid in (*prop.domains, *prop.ranges):
                if cid in active_classes:
                    kept_classes.add(cid)
                    if include_ancestors:
                        kept_classes.update(tbox.ancestors_of(cid))

    ordered_classes = tuple(c for c in full_schema.allowed_classes if c in kept_classes)
    kept_class_set = set(ordered_classes)

    full_domains = full_schema.domains.to_dict()
    full_ranges = full_schema.ranges.to_dict()
    kept_preds: list[str] = []
    sub_domains: dict[str, list[str]] = {}
    sub_ranges: dict[str, list[str]] = {}
    for pid in candidate_preds:
        dom_allowed = [c for c in full_domains.get(pid, ()) if c in kept_class_set]
        rng_allowed = [c for c in full_ranges.get(pid, ()) if c in kept_class_set]
        if pid in full_domains and not dom_allowed:
            continue
        if pid in full_ranges and not rng_allowed:
            continue
        kept_preds.append(pid)
        if pid in full_domains:
            sub_domains[pid] = dom_allowed
        if pid in full_ranges:
            sub_ranges[pid] = rng_allowed

    kept_pred_set = set(kept_preds)
    sub_attr_rules: list[AttributeRule] = []
    for rule in full_schema.attribute_rules:
        ent_cls = tuple(c for c in rule.entity_classes if c in kept_class_set)
        rel_preds = tuple(p for p in rule.datatype.relation_predicates if p in kept_pred_set)
        if not ent_cls and not rel_preds:
            continue
        dt = (
            rule.datatype.model_copy(update={"relation_predicates": rel_preds})
            if rel_preds != rule.datatype.relation_predicates
            else rule.datatype
        )
        sub_attr_rules.append(
            AttributeRule(property_id=rule.property_id, datatype=dt, entity_classes=ent_cls)
        )

    sub_schema = ExtractionSchema(
        allowed_classes=ordered_classes,
        allowed_predicates=tuple(kept_preds),
        domains=ClassAlternatives(sub_domains),
        ranges=ClassAlternatives(sub_ranges),
        attribute_rules=tuple(sub_attr_rules),
    )
    vocab = Vocabulary(
        classes=tuple(active_classes[cid] for cid in ordered_classes),
        properties=tuple(active_object_props[pid] for pid in kept_preds),
    )
    return OntologySlice(
        sub_schema=sub_schema,
        vocabulary=vocab,
        parent_ontology_fingerprint=release.fingerprint,
        parent_schema_fingerprint=full_schema.fingerprint,
        selector_spec=selector_spec or FULL_ONTOLOGY_SELECTOR_SPEC,
        diagnostics=diagnostics,
    )
