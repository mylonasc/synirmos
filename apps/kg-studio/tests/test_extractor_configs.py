"""Extractor configuration presets: persistence, protection and test probes."""

from __future__ import annotations

from fastapi.testclient import TestClient


def _ids(payload: dict) -> set[str]:
    return {item["id"] for item in payload["configs"]}


def test_builtin_presets_are_seeded(client: TestClient) -> None:
    response = client.get("/api/extractor-configs")
    assert response.status_code == 200
    payload = response.json()
    assert {
        "builtin-heuristic",
        "builtin-gliner-small-cpu",
        "builtin-gliner-multi-cpu",
        "builtin-gliner-relex-cpu",
        "builtin-ollama-chat",
    } <= _ids(payload)
    gliner = next(i for i in payload["configs"] if i["id"] == "builtin-gliner-small-cpu")
    assert gliner["strategy"] == "gliner"
    assert gliner["builtin"] is True
    assert gliner["config"]["model_id"] == "fastino/gliner2.5-small-v1"
    assert gliner["config"]["device"] == "cpu"


def test_copy_edit_reset_and_delete_cycle(client: TestClient) -> None:
    source = client.get("/api/extractor-configs/builtin-gliner-small-cpu").json()
    copy = client.post(
        "/api/extractor-configs",
        json={
            "name": "My GLiNER copy",
            "strategy": source["strategy"],
            "config": {**source["config"], "threshold": 0.55},
        },
    )
    assert copy.status_code == 201, copy.text
    copy_id = copy.json()["id"]
    assert copy.json()["builtin"] is False
    assert copy.json()["config"]["threshold"] == 0.55

    edited = client.patch(
        f"/api/extractor-configs/{copy_id}",
        json={"name": "Renamed copy", "config": {**source["config"], "threshold": 0.7}},
    )
    assert edited.status_code == 200
    assert edited.json()["name"] == "Renamed copy"
    assert edited.json()["config"]["threshold"] == 0.7

    assert client.delete(f"/api/extractor-configs/{copy_id}").status_code == 204
    assert copy_id not in _ids(client.get("/api/extractor-configs").json())

    protected = client.delete("/api/extractor-configs/builtin-heuristic")
    assert protected.status_code == 409

    edited_builtin = client.patch(
        "/api/extractor-configs/builtin-heuristic",
        json={"config": {"max_entities": 32}},
    )
    assert edited_builtin.status_code == 200
    assert edited_builtin.json()["edited"] is True
    restored = client.post("/api/extractor-configs/builtin-heuristic/reset")
    assert restored.status_code == 200
    assert restored.json()["edited"] is False
    restored_again = client.post("/api/extractor-configs/builtin-ollama-chat/reset")
    assert restored_again.status_code == 200
    assert client.post("/api/extractor-configs/missing-config/reset").status_code == 404


def test_invalid_strategy_and_malformed_config_rejected(client: TestClient) -> None:
    response = client.post(
        "/api/extractor-configs", json={"name": "Bad", "strategy": "nope", "config": {}}
    )
    assert response.status_code == 422
    response = client.post(
        "/api/extractor-configs",
        json={
            "name": "Bad config",
            "strategy": "gliner",
            "config": {"threshold": 5.0, "device": "quantum"},
        },
    )
    assert response.status_code == 422


def test_persistence_round_trip(tmp_path, client: TestClient) -> None:
    created = client.post(
        "/api/extractor-configs",
        json={"name": "Persisted", "strategy": "heuristic", "config": {}},
    )
    assert created.status_code == 201
    from kg_studio.extractor_configs import ExtractorConfigStore

    reopened = ExtractorConfigStore(tmp_path / "extractor_configs.json")
    assert "Persisted" in {item["name"] for item in reopened.list_configs()}


def test_heuristic_probe_reports_real_counts(client: TestClient) -> None:
    response = client.post("/api/extractor-configs/builtin-heuristic/test")
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    probe_check = next(c for c in payload["checks"] if c["name"] == "probe extraction")
    assert probe_check["ok"] is True
    assert probe_check["probe"]["entities"] > 0
    assert probe_check["probe"]["backend_calls"] == 0


def test_gliner_probe_reports_missing_backend_without_crash(client: TestClient) -> None:
    # The probe path must degrade to a readable check, never a 500, even when
    # the backend package import is forced away.
    from kg_studio.strategies import gliner as gliner_strategy

    original = gliner_strategy.available
    gliner_strategy.available = lambda: False
    try:
        response = client.post("/api/extractor-configs/builtin-gliner-small-cpu/test")
    finally:
        gliner_strategy.available = original
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is False
    failed = next(c for c in payload["checks"] if c["name"] == "backend package installed")
    assert failed["ok"] is False
    assert "uv sync" in failed["detail"]
