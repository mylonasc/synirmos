"""Tests for the Simplified Workflow tab backed directly by synirmos.KnowledgeBase."""

from __future__ import annotations

import asyncio
import json
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient
from kg_onto_studio_full import simple_workflow
from kg_onto_studio_full.main import create_app
from kg_onto_studio_full.multipart import PayloadTooLargeError, parse_multipart_chunks


def _client(root):
    return TestClient(create_app(root, env={}), base_url="http://localhost")


def test_simplified_tab_ui_and_assets_are_served(tmp_path):
    with _client(tmp_path) as c:
        # Governed Studio remains accessible at /governed and links to the React KB Studio at /
        governed = c.get("/governed")
        assert governed.status_code == 200
        assert 'id="tab-governed"' in governed.text
        assert 'href="/"' in governed.text
        # Retired vanilla simple-workflow.js is removed (superseded by React SPA)
        assert c.get("/static/simple-workflow.js").status_code == 404
        # Dedicated /api/models/state endpoint exposes secret-safe providers & capabilities
        ms = c.get("/api/models/state")
        assert ms.status_code == 200
        body = ms.json()
        assert "capabilities" in body
        assert "providers" in body
        assert "settings" in body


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

    def _patched_client(config=None, *, client=None, transport=None, cache=None):
        return orig_client(
            config, client=client, transport=transport or mock_transport, cache=cache
        )

    monkeypatch.setattr(simple_workflow, "DoclingServeClient", _patched_client)

    with _client(tmp_path) as c:
        health = c.post(
            "/api/simple/docling-check",
            json={"docling_url": "http://127.0.0.1:5001"},
        )
        assert health.status_code == 200
        assert health.json()["available"] is True

        pdf_bytes = b"%PDF-1.7\n% synthetic\n%%EOF\n"
        resp = c.post(
            "/api/simple/ingest-pdf",
            files={"file": ("architecture.pdf", pdf_bytes, "application/pdf")},
            data={
                "metadata": json.dumps({"project": "Apollo"}),
                "engine": "demo",
                "run_id": "studio-pdf-resume-check",
            },
        )
        assert resp.status_code == 201, resp.text
        data = resp.json()
        assert data["document"]["source_kind"] == "pdf"
        assert data["passages"] >= 1
        assert data["batches"] == 1
        assert data["conversion_reused"] is False
        assert data["run_id"] == "studio-pdf-resume-check"

        # Re-submitting with the same run_id reuses the durable Docling conversion checkpoint.
        retry = c.post(
            "/api/simple/ingest-pdf",
            files={"file": ("architecture.pdf", pdf_bytes, "application/pdf")},
            data={
                "metadata": json.dumps({"project": "Apollo"}),
                "engine": "demo",
                "run_id": "studio-pdf-resume-check",
            },
        )
        assert retry.status_code == 201, retry.text
        assert retry.json()["conversion_reused"] is True
        assert retry.json()["batches_reused"] == 1

        cypher = c.post(
            "/api/simple/cypher",
            json={"query": "MATCH (a)-[:REQUIRES]->(b) RETURN a.name AS src, b.name AS dst"},
        )
        assert cypher.json()["rows"] == [{"src": "Gateway", "dst": "Keycloak"}]


def test_streaming_multipart_parser_bounds_and_chunk_splits(tmp_path, monkeypatch):
    boundary = "----SynirmosBoundary123"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="engine"\r\n\r\n'
        "demo\r\n"
        f"--{boundary}\r\n"
        "Content-Disposition: form-data; name=\"file\"; filename*=UTF-8''rep%C3%B3rt.pdf\r\n"
        "Content-Type: application/pdf\r\n\r\n"
        "%PDF-1.7\r\n--not-a-boundary\r\n%%EOF\r\n"
        f"\r\n--{boundary}--\r\n"
    ).encode()

    async def _tiny_chunks():
        for i in range(0, len(body), 5):
            yield body[i : i + 5]

    parsed = asyncio.run(
        parse_multipart_chunks(
            _tiny_chunks(),
            content_type=f'multipart/form-data; boundary="{boundary}"',
            max_file_bytes=4096,
        )
    )
    assert parsed.fields == {"engine": "demo"}
    assert parsed.files["file"].filename == "repórt.pdf"
    assert parsed.files["file"].data == b"%PDF-1.7\r\n--not-a-boundary\r\n%%EOF\r\n"

    # Rejects oversized files mid-stream with PayloadTooLargeError -> HTTP 413.
    with pytest.raises(PayloadTooLargeError):
        asyncio.run(
            parse_multipart_chunks(
                _tiny_chunks(),
                content_type=f"multipart/form-data; boundary={boundary}",
                max_file_bytes=10,
            )
        )

    monkeypatch.setattr(simple_workflow, "MAX_PDF_BYTES", 32)
    with _client(tmp_path) as c:
        too_big = c.post(
            "/api/simple/ingest-pdf",
            files={"file": ("huge.pdf", b"%PDF-" + b"x" * 128, "application/pdf")},
            data={"engine": "demo"},
        )
        assert too_big.status_code == 413

        wrong_ctype = c.post("/api/simple/ingest-pdf", json={"filename": "legacy.pdf"})
        assert wrong_ctype.status_code == 415

        missing_file = c.post(
            "/api/simple/ingest-pdf",
            data={"engine": "demo"},
            files={"other": ("note.txt", b"hello", "text/plain")},
        )
        assert missing_file.status_code == 400


def test_simplified_graph_viz_sources_incremental_sync_and_aurora(tmp_path):
    with _client(tmp_path) as c:
        # Multi-note Apollo + Hermes scenario with connected Service -> Component graph.
        for sample_id in ("gateway-auth", "billing-service", "hermes-telemetry"):
            sample = next(s for s in simple_workflow.SAMPLE_NOTES if s["id"] == sample_id)
            resp = c.post(
                "/api/simple/ingest",
                json={
                    "key": sample["key"],
                    "text": sample["text"],
                    "media_type": sample["media_type"],
                    "metadata": sample["metadata"],
                    "engine": "demo",
                },
            )
            assert resp.status_code == 201, resp.text

        # Domain counts exclude internal Evidence/Document/Chunk bookkeeping nodes.
        state = c.get("/api/simple/state").json()
        assert state["graph"]["entity_count"] == 7
        assert state["graph"]["relation_count"] == 5

        # Graph + Sources payload carries classes, entities, supports, byte-span evidence & mentions.
        graph = c.get("/api/simple/graph").json()
        assert len(graph["entities"]) == 7
        assert len(graph["supports"]) == 5
        assert len(graph["evidence"]) >= 5
        assert len(graph["structure"]["mentions"]) >= 7
        first_rev = graph["sources"][0]["id"]
        src = c.get(f"/api/simple/sources/{first_rev}")
        assert src.status_code == 200
        assert "Gateway depends on Keycloak" in src.json()["text"]
        assert c.get("/api/simple/sources/revision:missing").status_code == 404

        # Direct GestaltDB citation lookup returns citations + passages for any entity
        gw_entity = next(e for e in graph["entities"] if e["properties"]["name"] == "Gateway")
        cite_resp = c.get(f"/api/simple/entities/{gw_entity['entity_id']}/citations")
        assert cite_resp.status_code == 200, cite_resp.text
        cite_body = cite_resp.json()
        assert cite_body["name"] == "Gateway"
        assert len(cite_body["citations"]) >= 1
        assert len(cite_body["passages"]) >= 1
        assert any("Gateway" in p["text"] for p in cite_body["passages"])
        assert c.get("/api/simple/entities/entity:does-not-exist/citations").status_code == 404

        # Built-in Cypher presets return non-null labels/titles.
        for preset in state["cypher_presets"]:
            cypher = c.post("/api/simple/cypher", json={"query": preset["query"]})
            assert cypher.status_code == 200, cypher.text
            assert cypher.json()["count"] >= 1
            if preset["label"] == "Documents":
                assert all(row["document"] is not None for row in cypher.json()["rows"])

        # Incremental sync reuses unchanged vectors after replacing one document.
        if state["index"]["rag_available"]:
            sync1 = c.post("/api/simple/sync-index", json={}).json()
            assert sync1["embedded"] > 0
            replaced = c.post(
                "/api/simple/replace",
                json={
                    "key": "guide",
                    "replacing": first_rev,
                    "text": "Gateway depends on Vault for token signing and secrets.",
                    "metadata": {"project": "Apollo"},
                    "engine": "demo",
                },
            )
            assert replaced.status_code == 201, replaced.text
            new_rev = replaced.json()["document"]["revision_id"]
            sync2 = c.post("/api/simple/sync-index", json={}).json()
            assert sync2["mode"] == "incremental"
            assert sync2["reused"] > 0
            prune = c.post("/api/simple/prune-indexes", json={})
            assert prune.status_code == 200, prune.text
            assert isinstance(prune.json()["pruned_generations"], list)
            graph_after = c.get("/api/simple/graph").json()
            assert any(ev["span"]["revision_id"] == new_rev for ev in graph_after["evidence"])

        # Aurora 4-chapter report works offline on the research preset too.
        assert c.post("/api/simple/reset", json={}).status_code == 200
        research = simple_workflow.ONTOLOGY_PRESETS["research"]["ontology"]
        assert (
            c.post(
                "/api/simple/ontology", json={"ontology": research, "preset": "research"}
            ).status_code
            == 200
        )
        aurora = next(s for s in simple_workflow.SAMPLE_NOTES if s["id"] == "aurora-report")
        resp = c.post(
            "/api/simple/ingest",
            json={
                "key": aurora["key"],
                "text": aurora["text"],
                "media_type": aurora["media_type"],
                "metadata": aurora["metadata"],
                "engine": "demo",
            },
        )
        assert resp.status_code == 201, resp.text
        aurora_graph = c.get("/api/simple/graph").json()
        assert len(aurora_graph["entities"]) == 7
        assert len(aurora_graph["supports"]) == 12
        assert aurora_graph["page"]["total_matched_nodes"] == 7
        assert aurora_graph["page"]["truncated"] is False

        # Paginated subgraph view via cursor returns disjoint complete entity slices.
        page1 = c.get("/api/simple/graph", params={"limit": 3}).json()
        assert len(page1["entities"]) == 3
        assert page1["page"]["truncated"] is True
        assert page1["page"]["next_cursor"] is not None
        page2 = c.get(
            "/api/simple/graph",
            params={"limit": 3, "cursor": page1["page"]["next_cursor"]},
        ).json()
        assert len(page2["entities"]) == 3
        assert not (
            {e["entity_id"] for e in page1["entities"]}
            & {e["entity_id"] for e in page2["entities"]}
        )

        # Seeded neighborhood view returns only the bounded ego-graph.
        seed_id = aurora_graph["entities"][0]["entity_id"]
        ego = c.get("/api/simple/graph", params={"seed_entity_id": seed_id, "hops": 1}).json()
        assert any(e["entity_id"] == seed_id and e["is_seed"] for e in ego["entities"])


def test_react_ui_mounted_at_app_route(tmp_path):
    empty_dist = tmp_path / "empty-dist"
    with TestClient(
        create_app(tmp_path / "ws-empty", env={}, frontend_dist=empty_dist),
        base_url="http://localhost",
    ) as c:
        missing = c.get("/app")
        assert missing.status_code == 200
        assert "not built yet" in missing.text
        assert "style-src 'self' 'unsafe-inline'" in missing.headers["Content-Security-Policy"]

    built_dist = tmp_path / "built-dist"
    (built_dist / "assets").mkdir(parents=True)
    (built_dist / "index.html").write_text("<!doctype html><div id='root'>OK</div>", "utf-8")
    (built_dist / "assets" / "app.js").write_text("console.log('ok');", "utf-8")
    with TestClient(
        create_app(tmp_path / "ws-built", env={}, frontend_dist=built_dist),
        base_url="http://localhost",
    ) as c:
        promoted_root = c.get("/")
        assert promoted_root.status_code == 200
        assert "<div id='root'>OK</div>" in promoted_root.text
        assert promoted_root.headers["Cache-Control"] == "no-cache"
        assert (
            "style-src 'self' 'unsafe-inline'" in promoted_root.headers["Content-Security-Policy"]
        )

        root_resp = c.get("/app")
        assert root_resp.status_code == 200
        assert "<div id='root'>OK</div>" in root_resp.text
        assert root_resp.headers["Cache-Control"] == "no-cache"

        spa_resp = c.get("/app/ontology")
        assert spa_resp.status_code == 200
        assert "<div id='root'>OK</div>" in spa_resp.text

        asset_resp = c.get("/app/assets/app.js")
        assert asset_resp.status_code == 200
        assert "console.log('ok')" in asset_resp.text

        gov_resp = c.get("/governed")
        assert gov_resp.status_code == 200
        assert "KG Onto Studio Full" in gov_resp.text


def test_large_ontology_presets_drammar_and_biomedical(tmp_path):
    with _client(tmp_path) as c:
        state = c.get("/api/simple/state").json()
        presets = state["presets"]
        assert "drammar" in presets
        assert "biomedical" in presets

        drammar = presets["drammar"]["ontology"]
        assert len(drammar["entities"]) == 22
        assert len(drammar["relations"]) == 30
        saved_drammar = c.post(
            "/api/simple/ontology",
            json={"ontology": drammar, "preset": "drammar"},
        )
        assert saved_drammar.status_code == 200, saved_drammar.text
        assert len(saved_drammar.json()["entity_types"]) == 22
        assert len(saved_drammar.json()["relation_types"]) == 30

        biomed = presets["biomedical"]["ontology"]
        assert len(biomed["entities"]) == 18
        assert len(biomed["relations"]) == 20
        saved_biomed = c.post(
            "/api/simple/ontology",
            json={"ontology": biomed, "preset": "biomedical"},
        )
        assert saved_biomed.status_code == 200, saved_biomed.text
        assert len(saved_biomed.json()["entity_types"]) == 18
        assert len(saved_biomed.json()["relation_types"]) == 20


def test_async_pdf_ingest_runs_poll_resume_and_cancel(tmp_path, monkeypatch):
    import time

    calls = {"convert": 0}
    sample_docling = {
        "status": "success",
        "processing_time": 0.01,
        "errors": [],
        "document": {
            "filename": "async-spec.pdf",
            "md_content": "# Spec\n\nGateway depends on Keycloak for auth.",
            "json_content": {
                "pages": {"1": {"page_no": 1}},
                "texts": [
                    {
                        "self_ref": "#/texts/0",
                        "label": "section_header",
                        "text": "Spec",
                        "prov": [{"page_no": 1}],
                    },
                    {
                        "self_ref": "#/texts/1",
                        "label": "text",
                        "text": "Gateway depends on Keycloak for auth.",
                        "prov": [{"page_no": 1}],
                    },
                ],
                "tables": [],
                "pictures": [],
            },
        },
    }

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/convert/file":
            calls["convert"] += 1
            return httpx.Response(200, json=sample_docling)
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    orig_client = simple_workflow.DoclingServeClient

    class _PatchedClient(orig_client):
        def __init__(self, config, *, transport=None, cache=None):
            super().__init__(config, transport=transport or _mock_t, cache=cache)

    _mock_t = transport
    monkeypatch.setattr(simple_workflow, "DoclingServeClient", _PatchedClient)

    with _client(tmp_path) as c:
        # Wrong content-type is rejected with 415
        bad = c.post("/api/simple/ingest-pdf-async", json={"filename": "bad.pdf"})
        assert bad.status_code == 415

        started = c.post(
            "/api/simple/ingest-pdf-async",
            files={
                "file": ("async-spec.pdf", b"%PDF-1.7\n% async demo\n%%EOF\n", "application/pdf")
            },
            data={
                "key": "async-spec",
                "engine": "demo",
                "run_id": "ui2-run-1",
                "max_pages_per_batch": "5",
                "metadata": json.dumps({"project": "Apollo"}),
            },
        )
        assert started.status_code == 202, started.text
        run_id = started.json()["run_id"]
        assert run_id == "ui2-run-1"

        # Poll until completed
        deadline = time.monotonic() + 10.0
        final = None
        while time.monotonic() < deadline:
            polled = c.get(f"/api/simple/ingest-runs/{run_id}")
            assert polled.status_code == 200
            body = polled.json()
            if body["status"] in {"completed", "failed", "cancelled"}:
                final = body
                break
            time.sleep(0.05)

        assert final is not None
        assert final["status"] == "completed", final
        assert final["document"]["key"] == "async-spec"
        assert calls["convert"] == 1

        # Second upload with a brand-new run_id reuses library-level .docling-cache (0 new calls!)
        started2 = c.post(
            "/api/simple/ingest-pdf-async",
            files={
                "file": ("async-spec.pdf", b"%PDF-1.7\n% async demo\n%%EOF\n", "application/pdf")
            },
            data={
                "key": "async-spec-v2",
                "engine": "demo",
                "run_id": "ui2-run-2",
                "max_pages_per_batch": "2",
            },
        )
        assert started2.status_code == 202, started2.text
        deadline2 = time.monotonic() + 10.0
        final2 = None
        while time.monotonic() < deadline2:
            body2 = c.get("/api/simple/ingest-runs/ui2-run-2").json()
            if body2["status"] in {"completed", "failed", "cancelled"}:
                final2 = body2
                break
            time.sleep(0.05)
        assert final2 is not None
        assert final2["status"] == "completed", final2
        assert final2["progress"]["conversion_reused"] is True
        assert calls["convert"] == 1

        # Explicit bypass_docling_cache=true forces a fresh conversion call
        started3 = c.post(
            "/api/simple/ingest-pdf-async",
            files={
                "file": ("async-spec.pdf", b"%PDF-1.7\n% async demo\n%%EOF\n", "application/pdf")
            },
            data={
                "key": "async-spec-v3",
                "engine": "demo",
                "run_id": "ui2-run-3",
                "bypass_docling_cache": "true",
            },
        )
        assert started3.status_code == 202, started3.text
        deadline3 = time.monotonic() + 10.0
        final3 = None
        while time.monotonic() < deadline3:
            body3 = c.get("/api/simple/ingest-runs/ui2-run-3").json()
            if body3["status"] in {"completed", "failed", "cancelled"}:
                final3 = body3
                break
            time.sleep(0.05)
        assert final3 is not None
        assert final3["status"] == "completed", final3
        assert calls["convert"] == 2

        runs = c.get("/api/simple/ingest-runs").json()["runs"]
        assert any(r["run_id"] == "ui2-run-1" and r["status"] == "completed" for r in runs)

        # Unknown run returns 404
        assert c.get("/api/simple/ingest-runs/no-such-run").status_code == 404


def test_async_pdf_partial_conversion_surfaces_docling_errors(tmp_path, monkeypatch):
    import time

    partial_docling = {
        "status": "partial_success",
        "processing_time": 0.05,
        "errors": [
            "CUDA out of memory. Tried to allocate 100.00 MiB.",
            "CUDA out of memory. Tried to allocate 100.00 MiB.",
        ],
        "document": {
            "filename": "partial.pdf",
            "md_content": "# Section\n\nGateway depends on Keycloak.",
            "json_content": {
                "pages": {"1": {"page_no": 1}},
                "texts": [
                    {
                        "self_ref": "#/texts/0",
                        "label": "text",
                        "text": "Gateway depends on Keycloak.",
                        "prov": [{"page_no": 1}],
                    }
                ],
                "tables": [],
                "pictures": [],
            },
        },
    }

    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json=partial_docling)
        if req.url.path == "/v1/convert/file"
        else httpx.Response(404)
    )
    orig_client = simple_workflow.DoclingServeClient

    class _PatchedClient(orig_client):
        def __init__(self, config, *, transport=None, cache=None):
            super().__init__(config, transport=transport or _mock_t, cache=cache)

    _mock_t = transport
    monkeypatch.setattr(simple_workflow, "DoclingServeClient", _PatchedClient)

    finalizing = Event()
    allow_finalize = Event()
    record_document = simple_workflow._record_pdf_document

    def pause_before_recording(*args, **kwargs):
        finalizing.set()
        assert allow_finalize.wait(timeout=10), "Test did not release PDF finalization"
        return record_document(*args, **kwargs)

    monkeypatch.setattr(simple_workflow, "_record_pdf_document", pause_before_recording)

    with _client(tmp_path) as c:
        run_id = "ui2-partial-1"
        run_url = f"/api/simple/ingest-runs/{run_id}"
        started = c.post(
            "/api/simple/ingest-pdf-async",
            files={"file": ("partial.pdf", b"%PDF-1.7\n% partial\n%%EOF\n", "application/pdf")},
            data={"key": "partial-doc", "engine": "demo", "run_id": run_id},
        )
        assert started.status_code == 202

        try:
            assert finalizing.wait(timeout=10), "Worker did not reach PDF finalization"
            response = c.get(run_url)
            assert response.status_code == 200
            active = response.json()
            runs = c.get("/api/simple/ingest-runs").json()["runs"]
            listed = next(run for run in runs if run["run_id"] == run_id)
            for view in (active, listed):
                assert view["active"] is True
                assert view["status"] in {"converting", "extracting", "committing"}
                assert view["progress"]["status"] == view["status"]
        finally:
            allow_finalize.set()

        deadline = time.monotonic() + 10.0
        final = None
        while time.monotonic() < deadline:
            body = c.get(run_url).json()
            if body["status"] in {"completed", "failed", "cancelled"}:
                final = body
                break
            time.sleep(0.05)

        assert final is not None
        assert final["status"] == "completed"
        assert final["progress"]["status"] == "completed"
        assert final["document"]["key"] == "partial-doc"
        assert "docling-partial-conversion" in final["report"]["diagnostics"]
        assert final["partial_conversion"] is True
        assert final["conversion_error_count"] == 2
        assert any("CUDA out of memory" in err for err in final["conversion_errors"])


def test_simplified_large_plant_ontology_flow_end_to_end(tmp_path):
    """Exercise Plant Ontology OBO import, TBox index, search/slice, ingest & unified search."""
    with _client(tmp_path) as c:
        initial = c.get("/api/simple/state").json()
        assert "plant_ontology" in initial["presets"]
        assert initial["presets"]["plant_ontology"]["source_kind"] == "file"
        assert initial["ontology_summary"]["slice_po_available"] is True

        # 1) Import bundled 176-class Plant Ontology OBO slice
        imp = c.post(
            "/api/simple/ontology/import",
            json={"preset_key": "plant_ontology_slice"},
        )
        assert imp.status_code == 200, imp.text
        imp_body = imp.json()
        assert imp_body["ontology_summary"]["mode"] == "large"
        assert imp_body["ontology_summary"]["class_count"] == 176
        assert imp_body["ontology_summary"]["format"] == "obo"

        state = c.get("/api/simple/state").json()
        assert state["ontology_summary"]["mode"] == "large"
        assert state["ontology_summary"]["class_count"] == 176
        assert state["ontology"] == {"entities": {}, "relations": {}}

        # 2) Unindexed lexical fallback search + on-demand term card
        pre_search = c.post(
            "/api/simple/ontology/search",
            json={"query": "petal", "mode": "lexical", "preview_slice": True, "max_classes": 12},
        )
        assert pre_search.status_code == 200, pre_search.text
        pre_body = pre_search.json()
        assert pre_body["indexed"] is False
        assert any(h["external_id"] == "PO:0009032" for h in pre_body["hits"])
        assert pre_body["slice"] is not None
        assert pre_body["slice"]["class_count"] <= 12

        card = c.get("/api/simple/ontology/terms/PO:0009032")
        assert card.status_code == 200, card.text
        assert card.json()["name"] == "petal"
        assert card.json()["external_id"] == "PO:0009032"

        # 3) Build & reuse standalone TBox OntologyHybridIndex (offline hash)
        if state["ontology_index"]["rag_available"]:
            sync1 = c.post(
                "/api/simple/ontology/sync-index",
                json={"vector_search": "auto", "embedding_provider_id": "hash"},
            )
            assert sync1.status_code == 200, sync1.text
            assert sync1.json()["reused"] is False
            assert sync1.json()["total_terms"] == 182
            assert sync1.json()["ontology_index"]["ready"] is True

            sync2 = c.post(
                "/api/simple/ontology/sync-index",
                json={"vector_search": "auto", "embedding_provider_id": "hash"},
            )
            assert sync2.status_code == 200, sync2.text
            assert sync2.json()["reused"] is True

            # Hybrid TBox search with slice preview
            hsearch = c.post(
                "/api/simple/ontology/search",
                json={
                    "query": "floral meristem",
                    "mode": "hybrid",
                    "preview_slice": True,
                    "max_classes": 14,
                },
            )
            assert hsearch.status_code == 200, hsearch.text
            hbody = hsearch.json()
            assert hbody["indexed"] is True
            assert hbody["receipt_fingerprint"] is not None
            assert any(h["external_id"] == "PO:0000229" for h in hbody["hits"])
            assert hbody["slice"]["class_count"] <= 14

        # 4) Ingest a Plant Ontology botanical sample offline
        po_sample = next(s for s in state["samples"] if s["id"] == "po-arabidopsis-floral")
        ing = c.post(
            "/api/simple/ingest",
            json={
                "key": po_sample["key"],
                "text": po_sample["text"],
                "media_type": po_sample["media_type"],
                "metadata": po_sample["metadata"],
                "engine": "demo",
            },
        )
        assert ing.status_code == 201, ing.text
        assert ing.json()["graph"]["entity_count"] >= 3
        assert ing.json()["graph"]["relation_count"] >= 1

        # 5) Sync ABox index & run unified TBox + ABox retrieval with OBO CURIE filter
        if state["index"]["rag_available"]:
            abox_sync = c.post("/api/simple/sync-index", json={})
            assert abox_sync.status_code == 200, abox_sync.text

            unified = c.post(
                "/api/simple/retrieve",
                json={
                    "query": "meristem",
                    "mode": "hybrid",
                    "entity_types": ["PO:0009013"],
                    "reasoning": True,
                    "include_ontology": True,
                    "ontology_top_k": 5,
                },
            )
            assert unified.status_code == 200, unified.text
            ubody = unified.json()
            assert ubody["query_embedding_calls"] == 1
            assert len(ubody["ontology_hits"]) >= 1
            names = [e["name"].lower() for e in ubody["context"]["entities"]]
            assert any("meristem" in n for n in names)

        # 6) Multipart .obo file upload also works
        _, slice_path = simple_workflow.large_onto.resolve_plant_ontology_paths()
        assert slice_path is not None
        up = c.post(
            "/api/simple/ontology/upload",
            files={"file": ("custom_po.obo", slice_path.read_bytes(), "text/plain")},
        )
        assert up.status_code == 200, up.text
        assert up.json()["ontology_summary"]["source_name"] == "custom_po.obo"
        assert up.json()["ontology_summary"]["class_count"] == 176

        # 7) Switching back to a small dict preset restores dict mode cleanly
        back = c.post(
            "/api/simple/ontology",
            json={
                "ontology": simple_workflow.ONTOLOGY_PRESETS["architecture"]["ontology"],
                "preset": "architecture",
            },
        )
        assert back.status_code == 200
        assert back.json()["ontology_summary"]["mode"] == "dict"
