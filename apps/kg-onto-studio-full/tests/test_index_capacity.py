"""Bounded index-generation catalog and JSON error contracts (Refs #119).

The ``index`` catalog kind is capacity-checked like every other kind before
the expensive generation build, and unexpected server faults still return
JSON so the browser UI never chokes parsing a plain-text 500.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from kg_onto_studio_full import indexed
from kg_onto_studio_full import workspace as workspace_module
from kg_onto_studio_full.main import create_app

HASH_RECIPE = {"provider": "hash", "vector_search": "exact"}


@pytest.fixture
def client(tmp_path):
    app_client = TestClient(create_app(tmp_path / "ws", env={}), base_url="http://localhost")
    # Pins and index builds replay a scope with an approved ontology release,
    # so publish the bundled template first (same as the other workflow tests).
    authored = app_client.post(
        "/api/ontology", json=app_client.get("/api/state").json()["template"]
    )
    assert authored.status_code == 201, authored.text
    return app_client


def test_index_build_requires_capacity_before_building(client, monkeypatch):
    pin = client.post("/api/pins", json={"label": "capacity"}).json()["id"]
    first = client.post(f"/api/pins/{pin}/index", json=HASH_RECIPE)
    assert first.status_code == 201, first.text

    monkeypatch.setattr(workspace_module, "CATALOG_LIMIT", 1)
    # Rebuilding the same pin+recipe upserts the existing generation row and
    # must not need new capacity.
    assert client.post(f"/api/pins/{pin}/index", json=HASH_RECIPE).status_code == 201

    refused = client.post(
        f"/api/pins/{pin}/index", json={"provider": "hash", "vector_search": "ann"}
    )
    assert refused.status_code == 400
    assert "Local demo limit reached for index (1)" in refused.json()["detail"]


def test_unexpected_backend_failure_returns_json(client, monkeypatch):
    pin = client.post("/api/pins", json={"label": "fault"}).json()["id"]

    def _boom(*_args, **_kwargs):
        raise RuntimeError("local checkpoint load failed")

    monkeypatch.setattr(indexed, "_owner", _boom)
    failed = client.post(f"/api/pins/{pin}/index", json=HASH_RECIPE)
    assert failed.status_code == 500
    assert "Unexpected RuntimeError: local checkpoint load failed" in failed.json()["detail"]


def test_content_type_is_normalized(client):
    saved = client.post(
        "/api/pins",
        data=json.dumps({"label": "casing"}),
        headers={"Content-Type": " APPLICATION/JSON; charset=utf-8 "},
    )
    assert saved.status_code == 201
    assert saved.json()["label"] == "casing"
