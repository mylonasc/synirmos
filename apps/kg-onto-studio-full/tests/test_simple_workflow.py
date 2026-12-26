"""Tests for the Simplified Workflow tab backed directly by synirmos.KnowledgeBase."""

from __future__ import annotations

import base64

import httpx
from fastapi.testclient import TestClient
from kg_onto_studio_full import simple_workflow
from kg_onto_studio_full.main import create_app


def _client(root):
    return TestClient(create_app(root, env={}), base_url="http://localhost")


def test_simplified_tab_ui_and_assets_are_served(tmp_path):
    with _client(tmp_path) as c:
        html = c.get("/").text
        assert 'id="tab-governed"' in html
        assert 'id="tab-simple"' in html
        assert 'id="simple-workspace"' in html
        js = c.get("/static/simple-workflow.js")
        assert js.status_code == 200
        assert "initSimpleWorkflow" in js.text


def test_simplified_ingest_replace_sync_retrieve_and_cypher(tmp_path):
    with _client(tmp_path) as c:
        state = c.get("/api/simple/state").json()
        assert state["preset"] == "architecture"
        assert state["graph"]["entity_count"] == 0
        assert any(e["id"] == "demo" for e in state["engines"])

        # Direct ingest without any ontology release, staging journal, or approval step.
        ingested = c.post(
            "/api/simple/ingest",
            json={
                "key": "guide",
                "text": "Gateway depends on Keycloak for OIDC authentication.",
                "metadata": {"project": "Apollo"},
                "engine": "demo",
            },
        )
        assert ingested.status_code == 201, ingested.text
        first_rev = ingested.json()["document"]["revision_id"]
        assert ingested.json()["graph"]["relation_count"] >= 1

        # Governed workspace stays completely untouched and isolated.
        governed = c.get("/api/state").json()
        assert governed["releases"] == []
        assert governed["sources"] == []
        assert governed["proposals"] == []

        # Graph retrieval with subclass selection (Service ⊑ Component) and inverse reasoning.
        retrieved = c.post(
            "/api/simple/retrieve",
            json={
                "query": "Gateway",
                "mode": "graph",
                "filters": {"project": "Apollo"},
                "entity_types": ["Component"],
                "reasoning": True,
            },
        )
        assert retrieved.status_code == 200, retrieved.text
        body = retrieved.json()
        assert "Gateway" in body["markdown"]
        inferred_preds = {item["predicate"] for item in body["context"]["inferences"]}
        assert "SUPPORTS" in inferred_preds

        # Direct Cypher query against GestaltDB.
        cypher = c.post(
            "/api/simple/cypher",
            json={"query": "MATCH (a)-[:REQUIRES]->(b) RETURN a.name AS src, b.name AS dst"},
        )
        assert cypher.status_code == 200, cypher.text
        assert cypher.json()["rows"] == [{"src": "Gateway", "dst": "Keycloak"}]

        # Incremental LanceDB hybrid index sync & hybrid retrieval when lancedb is installed.
        if state["index"]["rag_available"]:
            synced = c.post("/api/simple/sync-index", json={})
            assert synced.status_code == 200, synced.text
            assert synced.json()["index"]["ready"] is True

            hybrid = c.post(
                "/api/simple/retrieve",
                json={
                    "query": "Gateway OIDC",
                    "mode": "hybrid",
                    "filters": {"project": "Apollo"},
                    "reasoning": True,
                },
            )
            assert hybrid.status_code == 200, hybrid.text
            assert "Keycloak" in hybrid.json()["markdown"]

        # Replace text in one step (no review ceremony); history preserved, current graph updated.
        replaced = c.post(
            "/api/simple/replace",
            json={
                "key": "guide",
                "replacing": first_rev,
                "text": "Gateway depends on Vault for token signing.",
                "metadata": {"project": "Apollo"},
                "engine": "demo",
            },
        )
        assert replaced.status_code == 201, replaced.text
        cypher_after = c.post(
            "/api/simple/cypher",
            json={"query": "MATCH (a)-[:REQUIRES]->(b) RETURN a.name AS src, b.name AS dst"},
        )
        assert cypher_after.json()["rows"] == [{"src": "Gateway", "dst": "Vault"}]


def test_simplified_ontology_update_validation_and_reset_isolation(tmp_path):
    with _client(tmp_path) as c:
        # Invalid ontology fails with HTTP 400.
        bad = c.post(
            "/api/simple/ontology",
            json={"ontology": {"entities": {}, "relations": {"BAD": {"domain": "Missing"}}}},
        )
        assert bad.status_code == 400

        # Apply research ontology preset directly.
        research = simple_workflow.ONTOLOGY_PRESETS["research"]["ontology"]
        ok = c.post("/api/simple/ontology", json={"ontology": research, "preset": "research"})
        assert ok.status_code == 200
        assert "Person" in ok.json()["entity_types"]

        # Ingest Markdown with research extractor.
        res = c.post(
            "/api/simple/ingest",
            json={
                "key": "observatory",
                "media_type": "text/markdown",
                "text": "Ada Vale works for North Observatory.\nAurora is evaluated on BioBench.",
                "engine": "demo",
            },
        )
        assert res.status_code == 201, res.text
        cypher = c.post(
            "/api/simple/cypher",
            json={
                "query": "MATCH (a)-[r:WORKS_FOR|EVALUATED_ON]->(b) RETURN type(r) AS rel ORDER BY rel"
            },
        )
        assert [row["rel"] for row in cypher.json()["rows"]] == ["EVALUATED_ON", "WORKS_FOR"]

        # Live LLM engine without consent is rejected.
        no_consent = c.post(
            "/api/simple/ingest",
            json={
                "key": "note",
                "text": "Ada Vale works for North Observatory.",
                "engine": "llm:openai",
                "consent": False,
            },
        )
        assert no_consent.status_code == 400
        assert "consent" in no_consent.json()["detail"].lower()

        # Reset simplified KB clears only simple_kb without failing when governed is empty.
        reset = c.post("/api/simple/reset", json={})
        assert reset.status_code == 200
        after = c.get("/api/simple/state").json()
        assert after["documents"] == []
        assert after["graph"]["entity_count"] == 0


def test_simplified_docling_pdf_ingestion_offline(tmp_path, monkeypatch):
    def _mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "healthy"})
        if request.url.path == "/v1/convert/file":
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "processing_time": 0.1,
                    "errors": [],
                    "document": {
                        "filename": "architecture.pdf",
                        "md_content": "# Gateway\n\nGateway depends on Keycloak.",
                        "json_content": {
                            "pages": {"1": {"page_no": 1}},
                            "texts": [
                                {
                                    "self_ref": "#/texts/0",
                                    "label": "title",
                                    "text": "Gateway",
                                    "prov": [
                                        {
                                            "page_no": 1,
                                            "bbox": {"l": 10, "t": 100, "r": 200, "b": 80},
                                        }
                                    ],
                                },
                                {
                                    "self_ref": "#/texts/1",
                                    "label": "text",
                                    "text": "Gateway depends on Keycloak.",
                                    "prov": [
                                        {
                                            "page_no": 1,
                                            "bbox": {"l": 10, "t": 70, "r": 200, "b": 50},
                                        }
                                    ],
                                },
                            ],
                            "tables": [],
                            "pictures": [],
                        },
                    },
                },
            )
        return httpx.Response(404)

    mock_transport = httpx.MockTransport(_mock_handler)
    orig_client = simple_workflow.DoclingServeClient

    def _patched_client(config=None, *, client=None, transport=None):
        return orig_client(config, client=client, transport=transport or mock_transport)

    monkeypatch.setattr(simple_workflow, "DoclingServeClient", _patched_client)

    with _client(tmp_path) as c:
        health = c.post(
            "/api/simple/docling-check",
            json={"docling_url": "http://127.0.0.1:5001"},
        )
        assert health.status_code == 200
        assert health.json()["available"] is True

        pdf_b64 = base64.b64encode(b"%PDF-1.7\n% synthetic\n%%EOF\n").decode("ascii")
        resp = c.post(
            "/api/simple/ingest-pdf",
            json={
                "filename": "architecture.pdf",
                "content_base64": pdf_b64,
                "metadata": {"project": "Apollo"},
                "engine": "demo",
            },
        )
        assert resp.status_code == 201, resp.text
        data = resp.json()
        assert data["document"]["source_kind"] == "pdf"
        assert data["passages"] >= 1

        cypher = c.post(
            "/api/simple/cypher",
            json={"query": "MATCH (a)-[:REQUIRES]->(b) RETURN a.name AS src, b.name AS dst"},
        )
        assert cypher.json()["rows"] == [{"src": "Gateway", "dst": "Keycloak"}]
