"""Slice 0 completion: artifact I/O, merges and release consistency."""

from datetime import UTC, datetime

import pytest

from synirmos.processing.ontology.artifacts import (
    read_release_artifact,
    validate_release,
    write_release_artifact,
)
from synirmos.processing.ontology.models import OntologyClass
from synirmos.processing.ontology.seed import seed_document_ontology

NOW = datetime(2026, 11, 28, tzinfo=UTC)


def test_artifact_roundtrip_json_toml_and_fingerprint(tmp_path):
    registry = seed_document_ontology(at=NOW)
    release = registry.release("v1", at=NOW, created_by="test")
    validate_release(release)
    for suffix in (".json", ".toml"):
        path = tmp_path / f"ontology{suffix}"
        write_release_artifact(release, path)
        assert read_release_artifact(path) == release
    with pytest.raises(ValueError, match="fingerprint"):
        bad = release.model_copy(update={"fingerprint": "0" * 64})
        validate_release(bad)
    corrupted = tmp_path / "ontology.json"
    write_release_artifact(release, corrupted)
    corrupted.write_text(corrupted.read_text().replace(release.version, "tampered"))
    with pytest.raises(ValueError):
        read_release_artifact(corrupted)
    with pytest.raises(ValueError, match="\\.json or \\.toml"):
        write_release_artifact(release, tmp_path / "ontology.yaml")


def test_merges_supersede_and_old_ids_stay_resolvable():
    from synirmos.processing.ontology.registry import OntologyRegistry

    registry = OntologyRegistry(version=0, updated_at=NOW)
    for name in ("Foo", "Bar"):
        registry, _ = registry.register_class(
            OntologyClass(class_id=f"onto:{name.lower()}", name=name), at=NOW
        )
    registry, merged = registry.merge_classes(["onto:foo", "onto:bar"], "Baz", at=NOW)
    assert merged.class_id == "onto:baz"
    assert registry.lookup_class("onto:foo") is not None
    assert registry.lookup_class("onto:bar") is not None
    assert registry.lookup_class("onto:baz") is merged
    assert registry.lookup_class("onto:foo").status.value == "retired"
    release = registry.release("v1", at=NOW, created_by="test")
    validate_release(release)
    assert "onto:baz" in {c.class_id for c in release.classes}
    with pytest.raises(ValueError, match="already exists"):
        registry.merge_classes(["onto:foo", "onto:baz"], "Baz", at=NOW)
    with pytest.raises(ValueError, match="Unknown"):
        registry.merge_classes(["onto:baz", "onto:missing"], "New", at=NOW)
    with pytest.raises(ValueError, match="at least two"):
        registry.merge_classes(["onto:baz"], "Solo", at=NOW)


def test_release_consistency_fails_closed():
    registry = seed_document_ontology(at=NOW)
    release = registry.release("v1", at=NOW, created_by="test")
    dup = release.model_copy(update={"classes": (*release.classes, release.classes[0])})
    with pytest.raises(ValueError, match="duplicate"):
        validate_release(dup)
    bad_parent = release.classes[0].model_copy(update={"parent_ids": ("onto:missing",)})
    with pytest.raises(ValueError, match="unknown parent"):
        validate_release(release.model_copy(update={"classes": (*release.classes[1:], bad_parent)}))
    collision = release.classes[0].model_copy(update={"aliases": (release.classes[1].name,)})
    with pytest.raises(ValueError, match="alias collision"):
        validate_release(release.model_copy(update={"classes": (*release.classes[1:], collision)}))
    bad_domain = release.properties[0].model_copy(update={"domains": ("onto:missing",)})
    with pytest.raises(ValueError, match="unknown domain"):
        validate_release(
            release.model_copy(update={"properties": (bad_domain, *release.properties[1:])})
        )
    assert isinstance(OntologyClass(class_id="onto:extra", name="Extra"), OntologyClass)
