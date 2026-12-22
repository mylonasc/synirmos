"""HTTP surface: bootstrap, capture, annotations, runs and exports."""

from __future__ import annotations

import time

from conftest import DOCUMENT_TEXT, generic_config
from fastapi.testclient import TestClient


def _create_document(client: TestClient, text: str = DOCUMENT_TEXT) -> dict:
    response = client.post(
        "/api/documents/text",
        json={"text": text, "title": "Test document", "media_type": "text/plain"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _wait_for_run(client: TestClient, run_id: str, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/runs/{run_id}")
        assert response.status_code == 200, response.text
        payload = response.json()
        if payload["status"] in {"succeeded", "failed"}:
            return payload
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} did not finish within {timeout}s")


def test_bootstrap_exposes_catalog_limits_and_samples(client: TestClient) -> None:
    response = client.get("/api/bootstrap")
    assert response.status_code == 200
    payload = response.json()

    assert payload["app"]["name"] == "kg-studio"
    assert payload["limits"]["max_upload_bytes"] > 0
    strategies = {item["id"] for item in payload["catalog"]["strategies"]}
    assert {"heuristic", "ollama", "gliner", "gliner-relex"} <= strategies
    assert {item["id"] for item in payload["catalog"]["resolutions"]} >= {
        "none",
        "exact",
        "normalized",
        "fuzzy",
        "tfidf",
    }
    assert payload["presets"]
    for preset in payload["presets"]:
        assert all(item["description"] for item in preset["classes"]), preset["id"]
        assert all(item["description"] for item in preset["predicates"]), preset["id"]
    assert {sample["name"] for sample in payload["samples"]} == {
        "research",
        "contract",
        "product",
    }


def test_sample_document_can_be_opened(client: TestClient) -> None:
    response = client.post("/api/samples/research/documents")
    assert response.status_code == 201, response.text
    document = response.json()
    assert document["title"] == "The Kelp Forest Carbon Study"
    assert document["chunks"]
    assert document["text"].startswith("# The Kelp Forest Carbon Study")

    detail = client.get(f"/api/documents/{document['id']}")
    assert detail.status_code == 200
    assert detail.json()["id"] == document["id"]


def test_run_result_and_exports(client: TestClient) -> None:
    document = _create_document(client)
    response = client.post(
        "/api/runs",
        json={"document_id": document["id"], "config": generic_config()},
    )
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]

    status = _wait_for_run(client, run_id)
    assert status["status"] == "succeeded", status

    result = client.get(f"/api/runs/{run_id}/result")
    assert result.status_code == 200
    payload = result.json()
    assert payload["run_id"] == run_id
    assert payload["entities"]
    assert payload["relations"]

    exported = client.get(f"/api/runs/{run_id}/export", params={"format": "json"})
    assert exported.status_code == 200
    assert exported.headers["content-disposition"] == (f'attachment; filename="{run_id}.json"')
    assert exported.json()["run_id"] == run_id

    markdown = client.get(f"/api/runs/{run_id}/export", params={"format": "markdown"})
    assert markdown.status_code == 200
    assert "## Entities" in markdown.text

    csv_export = client.get(f"/api/runs/{run_id}/export", params={"format": "csv"})
    assert csv_export.status_code == 200
    assert csv_export.text.startswith("record_type,id,")
    assert "entity" in csv_export.text


def test_annotations_can_be_added_listed_and_removed(client: TestClient) -> None:
    text = "Alice Johnson works for Acme Corporation."
    document = _create_document(client, text)

    response = client.post(
        f"/api/documents/{document['id']}/annotations",
        json={
            "action": "add_mention",
            "name": "Alice Johnson",
            "class_id": "onto:person",
            "start": 0,
            "end": len("Alice Johnson"),
        },
    )
    assert response.status_code == 201, response.text
    annotation = response.json()["annotation"]
    assert annotation["source"] == "manual"

    listed = client.get(f"/api/documents/{document['id']}")
    assert listed.json()["annotations"][0]["id"] == annotation["id"]

    removed = client.delete(f"/api/documents/{document['id']}/annotations/{annotation['id']}")
    assert removed.status_code == 200
    assert removed.json()["annotations"] == []


def test_annotation_rejects_a_mismatched_quote(client: TestClient) -> None:
    document = _create_document(client, "Alice Johnson works for Acme Corporation.")
    response = client.post(
        f"/api/documents/{document['id']}/annotations",
        json={
            "action": "add_mention",
            "name": "Bob Smith",
            "class_id": "onto:person",
            "start": 0,
            "end": len("Bob Smith"),
        },
    )
    assert response.status_code == 400
    assert "must match" in response.json()["detail"]


def test_upload_accepts_markdown_and_rejects_invalid_utf8(client: TestClient) -> None:
    upload = client.post(
        "/api/documents/upload",
        files={"file": ("notes.md", b"# Title\n\nAlice Johnson works for Acme.", "text/markdown")},
    )
    assert upload.status_code == 201, upload.text
    assert upload.json()["media_type"] == "text/markdown"
    assert upload.json()["title"] == "notes"

    invalid = client.post(
        "/api/documents/upload",
        files={"file": ("bad.txt", b"\xff\xfe\x00broken", "text/plain")},
    )
    assert invalid.status_code == 415


def test_invalid_schema_is_rejected_before_queueing(client: TestClient) -> None:
    document = _create_document(client)
    config = generic_config()
    config["classes"] = []
    config["predicates"] = []
    response = client.post("/api/runs", json={"document_id": document["id"], "config": config})
    assert response.status_code == 422


def test_missing_resources_return_404(client: TestClient) -> None:
    assert client.get("/api/documents/doc-missing").status_code == 404
    assert client.get("/api/runs/run-missing").status_code == 404
    assert client.delete("/api/documents/doc-missing").status_code == 404
