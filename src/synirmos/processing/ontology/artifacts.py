"""Immutable release artifact I/O; fingerprint verified on read, never trusted."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .models import OntologyRelease, OntologyStatus


def write_release_artifact(release: OntologyRelease, path: str | Path) -> Path:
    suffix = Path(path).suffix.lower()
    payload = release.model_dump(mode="json")
    if suffix == ".json":
        Path(path).write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    elif suffix == ".toml":
        import tomli_w

        Path(path).write_bytes(tomli_w.dumps(_toml_safe(payload)).encode("utf-8"))
    else:
        raise ValueError("artifact path must end in .json or .toml")
    return Path(path)


def read_release_artifact(path: str | Path) -> OntologyRelease:
    import tomllib

    suffix = Path(path).suffix.lower()
    if suffix == ".json":
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    elif suffix == ".toml":
        with Path(path).open("rb") as handle:
            payload = tomllib.load(handle)
    else:
        raise ValueError("artifact path must end in .json or .toml")
    release = OntologyRelease.model_validate(payload)
    validate_release(release)
    return release


def _toml_safe(value):
    if value is None:
        return None
    if isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): _toml_safe(v) for k, v in value.items() if v is not None}
    if isinstance(value, (list, tuple)):
        return [_toml_safe(v) for v in value if v is not None]
    return str(value)


def _expected_fingerprint(release: OntologyRelease) -> str:
    payload = {
        "version": release.version,
        "classes": sorted(
            json.dumps(c.model_dump(mode="json"), sort_keys=True) for c in release.classes
        ),
        "properties": sorted(
            json.dumps(p.model_dump(mode="json"), sort_keys=True) for p in release.properties
        ),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def validate_release(release: OntologyRelease) -> None:
    """Fail closed on duplicates, dangling references and alias collisions."""
    _check_unique(release)
    _check_references(release)
    _check_validation(release)
    _check_named(release)
    _check_aliases(release)
    if release.fingerprint != _expected_fingerprint(release):
        raise ValueError("release fingerprint does not match content")


def _check_named(release: OntologyRelease) -> None:
    classes = {c.class_id for c in release.classes if c.status == OntologyStatus.ACTIVE}
    objects = {
        p.property_id
        for p in release.properties
        if p.status == OntologyStatus.ACTIVE and p.datatype is None
    }
    for cls in release.classes:
        rule = cls.horn
        if rule is None:
            continue
        _check_equivalents(cls.class_id, rule.equivalent_to, classes)
        if not rule.class_refs() <= classes:
            raise ValueError("named implications require active classes")
        if any(r.property_id not in objects for r in rule.restrictions):
            raise ValueError("restrictions require active object properties")
    for prop in release.properties:
        if prop.horn:
            _check_equivalents(prop.property_id, prop.horn.equivalent_to, objects)
            if not classes.issuperset(prop.horn.reflexive_on):
                raise ValueError("reflexivity requires an active class scope")


def _check_equivalents(owner, targets, active):
    if (
        owner not in active
        or owner in targets
        or len(set(targets)) != len(targets)
        or not active.issuperset(targets)
    ):
        raise ValueError("equivalence requires distinct active members of the same kind")


def _check_validation(release: OntologyRelease) -> None:
    classes = {c.class_id for c in release.classes if c.status == OntologyStatus.ACTIVE}
    properties = {p.property_id for p in release.properties if p.status == OntologyStatus.ACTIVE}
    objects = {
        p.property_id for p in release.properties if p.property_id in properties and not p.datatype
    }
    for cls in release.classes:
        rule = cls.validation
        if rule is None:
            continue
        if (
            cls.class_id not in classes
            or cls.class_id in rule.disjoint_with
            or not classes.issuperset(rule.disjoint_with)
        ):
            raise ValueError("class disjointness requires distinct active classes")
        refs = set(rule.required)
        refs.update(b.property_id for b in rule.cardinalities)
        refs.update(p for group in rule.exclusive for p in group.properties)
        if not refs <= properties:
            raise ValueError("structural validation requires active properties")
    for prop in release.properties:
        rule = prop.validation
        if rule is not None and (
            prop.property_id not in objects
            or prop.property_id in rule.disjoint_with
            or not objects.issuperset(rule.disjoint_with)
        ):
            raise ValueError("property validation requires distinct active object properties")


def _check_unique(release: OntologyRelease) -> None:
    class_ids = [c.class_id for c in release.classes]
    if len(set(class_ids)) != len(class_ids):
        raise ValueError("duplicate ontology class IDs")
    prop_ids = [p.property_id for p in release.properties]
    if len(set(prop_ids)) != len(prop_ids):
        raise ValueError("duplicate ontology property IDs")


def _check_references(release: OntologyRelease) -> None:
    known = {c.class_id for c in release.classes}
    prop_ids = {p.property_id for p in release.properties}
    objects = {p.property_id for p in release.properties if p.datatype is None}
    for cls in release.classes:
        for parent in cls.parent_ids:
            if parent not in known:
                raise ValueError(f"unknown parent class {parent!r}")
        for key in cls.keys:
            for member in key.properties:
                if member not in prop_ids:
                    raise ValueError(f"unknown key property {member!r}")
                if member not in objects:
                    raise ValueError("key properties must be object properties")
        for rel in cls.relations:
            if rel.predicate_id not in objects:
                raise ValueError(
                    f"TBox relation predicate must be a declared object property: {rel.predicate_id!r}"
                )
            if rel.target_class_id not in known:
                raise ValueError(f"unknown TBox relation target class {rel.target_class_id!r}")
    for prop in release.properties:
        for parent in prop.parent_ids:
            if parent not in prop_ids:
                raise ValueError(f"unknown parent property {parent!r}")
            if parent not in objects:
                raise ValueError("an object property cannot inherit a datatype property")
        for side in (*prop.domains, *prop.ranges):
            if side not in known:
                raise ValueError(f"unknown domain/range class {side!r}")
        inverse = None if prop.entailment is None else prop.entailment.inverse_of
        if inverse is not None and inverse not in prop_ids:
            raise ValueError(f"unknown inverse property {inverse!r}")
        if inverse is not None and inverse not in objects:
            raise ValueError("an inverse must reference an object property")
        for chain in prop.chains:
            for step in chain.steps:
                if step not in objects:
                    raise ValueError(f"chain steps must be declared object properties: {step!r}")
        if prop.datatype and not set(prop.datatype.relation_predicates) <= objects:
            raise ValueError("edge attribute owners must be declared object properties")


def _check_aliases(release: OntologyRelease) -> None:
    seen: dict[str, tuple[str, str]] = {}
    for cls in release.classes:
        for alias in (cls.class_id, cls.name, *cls.aliases):
            key = alias.strip().lower()
            if key in seen and seen[key] != ("class", cls.class_id):
                raise ValueError(f"alias collision on {alias!r}")
            seen[key] = ("class", cls.class_id)
    for prop in release.properties:
        for alias in (prop.property_id, prop.name, *prop.aliases):
            key = alias.strip().lower()
            if key in seen and seen[key] != ("property", prop.property_id):
                raise ValueError(f"alias collision on {alias!r}")
            seen[key] = ("property", prop.property_id)
