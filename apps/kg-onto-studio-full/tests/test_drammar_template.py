"""The bundled Drammar narrative preset imports and publishes unchanged."""

import sys
from datetime import UTC, datetime
from pathlib import Path

from kg_onto_studio_full.main import create_app
from kg_onto_studio_full.turtle import ASSETS

from synirmos.processing.ontology.models import OntologyClass, OntologyProperty

REPO_ROOT = Path(__file__).resolve().parents[3]
DRAMMAR_AT = datetime(1889, 5, 1, tzinfo=UTC)


def client(root):
    from fastapi.testclient import TestClient

    return TestClient(create_app(root, env={}), base_url="http://localhost")


def get(c, path, **params):
    response = c.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def post(c, path, body=None):
    response = c.post(path, json={} if body is None else body)
    assert response.status_code in (200, 201), response.text
    return response.json()


def test_drammar_template_is_editor_ready(tmp_path):
    with client(tmp_path) as c:
        preset = get(c, "/api/ontology/template/drammar")
    assert preset["base_iri"] == "urn:synirmos:drammar:"
    assert preset["version_hint"] == "drammar-sherlock-v2"
    assert "<urn:synirmos:drammar:in_conflict_with>" in preset["text"]
    manifest = preset["manifest"]
    assert manifest["base_iri"] == preset["base_iri"]
    assert len(manifest["classes"]) == 22 and len(manifest["properties"]) == 33


def test_preset_previews_and_publishes_with_manifest_restored(tmp_path):
    with client(tmp_path) as c:
        preset = get(c, "/api/ontology/template/drammar")
        draft = {
            "text": preset["text"],
            "base_iri": preset["base_iri"],
            "manifest": preset["manifest"],
            "version": preset["version_hint"],
            "supersedes": None,
        }
        preview = post(c, "/api/ontology/turtle/preview", draft)
        assert preview["report"]["manifest_restored"] is True
        for key, field, model in (
            ("classes", "class_id", OntologyClass),
            ("properties", "property_id", OntologyProperty),
        ):
            # Names/labels come from Turtle, while the policy manifest owns
            # the rest of the declared metadata. Compare the restored models.
            restored = {item[field]: item for item in preview["draft"][key]}
            expected = {
                identifier: model.model_validate(
                    {field: identifier, "name": restored[identifier]["name"], **item}
                ).model_dump(mode="json")
                for identifier, item in preset["manifest"][key].items()
            }
            assert restored == expected
        assert len(preview["draft"]["classes"]) == 22
        assert len(preview["draft"]["properties"]) == 33
        by_id = {p["property_id"]: p for p in preview["draft"]["properties"]}
        entailment = by_id["onto:precedes"]["entailment"]
        assert entailment["transitive"] is True
        assert by_id["onto:in_conflict_with"]["entailment"]["symmetric"] is True
        assert by_id["onto:is_intended_by"]["entailment"]["inverse_of"] == "onto:intends_plan"
        assert by_id["onto:intends_plan"]["chains"], "property chain is manifest-only"
        assert by_id["onto:chapter_number"]["datatype"]["kind"] == "integer"
        assert len(by_id["onto:in_conflict_with"]["domains"]) > 1, "multi-class alternatives"
        published = post(c, "/api/ontology/turtle", draft)
        release = get(c, f"/api/ontology/{published['id']}")
        assert release["base_iri"] == "urn:synirmos:drammar:"
        assert len(release["release"]["properties"]) == 33


def test_bundled_assets_match_the_example_builders_byte_exact(tmp_path):
    sys.path.insert(0, str(REPO_ROOT / "examples" / "drammar_sherlock"))
    try:
        from drammar_ontology import build_drammar_document
    finally:
        sys.path.pop(0)
    _, onto_doc = build_drammar_document(at=DRAMMAR_AT)
    ttl_path, manifest_path = onto_doc.write(tmp_path, "drammar")
    assert ttl_path.read_bytes() == (ASSETS / "drammar.ttl").read_bytes()
    assert manifest_path.read_bytes() == (ASSETS / "drammar.policy.json").read_bytes()
