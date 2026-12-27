"""Label-projection tests for the release -> GLiNER seam (Refs #119, #149).

The checkpoints are conditioned on natural-word/phrase labels; camelCase
release names collapse relation scores to zero on the real checkpoint. These
tests pin the deterministic projection, its collision fallback, the
projected-by-default release seam (with an explicit opt-out) and the fact
that the task fingerprint changes with the projection.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from synirmos.extraction.gliner_relex import _RelexBackend
from synirmos.processing.ontology.gliner import (
    gliner_for_release,
    natural_phrase_label,
    relex_for_release,
)
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.processing.ontology.vocabulary import _projected_names
from tests.test_gliner_extractor import StubBackend

NOW = datetime(2026, 12, 24, tzinfo=UTC)

AGENT = "onto:agent"
CLUE = "onto:physical_clue"
HOLDS = "onto:holds_asset"
HOLDS_SNAKE = "onto:holds_asset_alt"


def _release():
    registry = OntologyRegistry(updated_at=NOW)
    registry, _ = registry.register_class(
        OntologyClass(class_id=AGENT, name="Agent", definition="An acting agent."), at=NOW
    )
    registry, _ = registry.register_class(OntologyClass(class_id=CLUE, name="PhysicalClue"), at=NOW)
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id=HOLDS,
            name="holdsAsset",
            definition="An agent holds an asset.",
            domains=(AGENT,),
            ranges=(CLUE,),
        ),
        at=NOW,
    )
    return registry.release("v1", at=NOW, created_by="test")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("holdsAsset", "holds asset"),
        ("worksFor", "works for"),
        ("works_for", "works for"),
        ("Person", "person"),
        ("ConflictedAlly", "conflicted ally"),
        ("inTimeline", "in timeline"),
        ("boundTo", "bound to"),
        ("CCH", "CCH"),
        ("XMLParser", "XML parser"),
        ("has  Effect", "has effect"),
        ("  controlsInstrument  ", "controls instrument"),
        # Boundaries are ASCII; lowercase() still normalizes the whole label.
        ("caféPlan", "caféplan"),
    ],
)
def test_natural_phrase_label_variants(name: str, expected: str) -> None:
    assert natural_phrase_label(name) == expected


def test_projection_collision_falls_back_to_raw_name() -> None:
    projected = _projected_names({HOLDS: "holdsAsset", HOLDS_SNAKE: "holds_asset"})
    # Sorted ID order keeps the first ID's phrase; the colliding ID keeps its raw name.
    values = sorted(projected.values())
    assert values == ["holds asset", "holds_asset"]
    assert projected[HOLDS] == "holds asset"
    assert projected[HOLDS_SNAKE] == "holds_asset"


def _gliner_schema_of(extractor) -> tuple[dict, list]:
    backend = extractor._ensure_backend()
    schema = extractor._gliner_schema(backend)
    if isinstance(backend, _RelexBackend):
        return schema.entity_labels, schema.relation_labels
    return schema.entities_arg, schema.relations_arg


def test_release_seam_feeds_projected_labels_by_default() -> None:
    release = _release()
    extractor = gliner_for_release(release, device="cpu", backend=StubBackend({}))
    entities, relations = _gliner_schema_of(extractor)
    assert sorted(entities) == ["agent", "physical clue"]
    assert relations["holds asset"] == "An agent holds an asset."
    assert entities["agent"] == "An acting agent."


def test_release_seam_project_labels_false_keeps_raw_names() -> None:
    release = _release()
    extractor = gliner_for_release(
        release, device="cpu", project_labels=False, backend=StubBackend({})
    )
    entities, relations = _gliner_schema_of(extractor)
    assert sorted(entities) == ["Agent", "PhysicalClue"]
    assert list(relations) == ["holdsAsset"]


def test_relex_release_seam_projects_relation_labels() -> None:
    class _V1Stub:
        def inference(self, texts, **kwargs):
            return [[]], [[]]

    release = _release()
    extractor = relex_for_release(release, device="cpu", backend=_V1Stub())
    entities, relations = _gliner_schema_of(extractor)
    assert sorted(entities) == ["agent", "physical clue"]
    assert relations == ["holds asset"]


def test_task_fingerprint_tracks_the_projection() -> None:
    release = _release()
    projected = gliner_for_release(release, device="cpu", backend=StubBackend({}))
    raw = gliner_for_release(release, device="cpu", project_labels=False, backend=StubBackend({}))
    assert projected.task_spec.config_fingerprint != raw.task_spec.config_fingerprint
    assert projected.schema.fingerprint == raw.schema.fingerprint
