import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from fastapi.testclient import TestClient
from kg_onto_studio_full.main import create_app


def client(root):
    return TestClient(create_app(root), base_url="http://localhost")


def get(c, path, **params):
    response = c.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def post(c, path, body=None, expected=None):
    response = c.post(path, json={} if body is None else body)
    assert response.status_code in ((expected,) if expected else (200, 201)), response.text
    return response.json()


def author(c):
    return post(c, "/api/ontology", get(c, "/api/state")["template"])


def propose(c, sample):
    source = post(c, f"/api/samples/{sample}")
    p = post(c, "/api/proposals", {"source_id": source["id"]})
    assert p["report"]["tool_steps"] == 1
    return p


def approve(c, proposal):
    path = f"/api/proposals/{proposal['id']}"
    post(c, path + "/review", {"status": "approved", "rationale": "Verified the source evidence"})
    return post(c, path + "/publish")


def test_field_report_combines_structure_extraction_and_cross_chapter_reuse(tmp_path):
    with client(tmp_path) as c:
        template = get(c, "/api/state")["turtle_template"]
        post(c, "/api/ontology/turtle", {**template, "version": "report-v1"})
        source = post(c, "/api/samples/field-report")
        assert source == post(c, "/api/samples/field-report")
        assert source == get(c, f"/api/sources/{source['id']}")
        sections, passages = source["sections"], source["passages"]
        assert source["media_type"] == "text/markdown" and len(sections) == len(passages) == 4
        raw = source["text"].encode("utf-8")
        for section, passage, chunk in zip(sections, passages, source["chunks"], strict=True):
            assert passage["section_id"] == section["id"]
            assert (section["start"], section["end"]) == (
                chunk["span"]["start"],
                chunk["span"]["end"],
            )
            assert raw[section["start"] : section["end"]].decode() == chunk["text"]
        old = post(c, "/api/pins", {"label": "Structure only"})["id"]
        initial = get(c, "/api/graph", pin=old)
        edges = initial["structure"]["edges"]
        assert not initial["entities"] and not initial["supports"]
        for i, p in enumerate(passages):
            assert p["previous"] == (passages[i - 1]["id"] if i else None)
            assert [p["id"], "PART_OF", sections[i]["id"]] in edges
            if p["next"]:
                assert [p["id"], "NEXT_CHUNK", passages[i + 1]["id"]] in edges
            proposal = post(c, "/api/proposals", {"source_id": source["id"], "chunk": i})
            assert len(proposal["relations"]) == (4, 3, 3, 2)[i] and not proposal["gaps"]
            assert proposal["subject_span"] == source["chunks"][i]["span"]
            current = get(c, "/api/graph")
            assert len(current["supports"]) == sum((4, 3, 3, 2)[:i])
            post(c, f"/api/proposals/{proposal['id']}/publish", expected=400)
            approve(c, proposal)
        graph = get(c, "/api/graph")
        assert graph["status"] == "complete", graph["gaps"]
        assert len(graph["entities"]) == 7 and len(graph["supports"]) == 12
        assert graph["structure"]["edges"] == edges
        by_name = {e["properties"]["name"]: e["entity_id"] for e in graph["entities"]}
        links = {row["entity_id"]: row["sections"] for row in graph["structure"]["cross_chapter"]}
        assert set(links[by_name["Aurora method"]]) == {section["id"] for section in sections[1:]}
        assert set(links[by_name["Ada Vale"]]) == {sections[i]["id"] for i in (0, 1, 3)}
        result = post(c, "/api/retrieve", {"query": "first field season"})
        assert result["chunk_ids"] == [passages[0]["id"]]
        assert any(
            row["quote"] == "Ada Vale develops the Aurora method."
            and sections[1]["start"] <= row["span"]["start"] < sections[1]["end"]
            for row in result["citations"]
        )
        assert get(c, "/api/graph", pin=old) == initial


def test_publication_identity_and_old_pin_survive_restart(tmp_path):
    with client(tmp_path) as c:
        v1 = author(c)
        roster = propose(c, "roster")
        roster_publish = f"/api/proposals/{roster['id']}/publish"
        post(c, roster_publish, expected=400)
        assert not get(c, "/api/graph")["supports"]
        first = approve(c, roster)
        assert first == post(c, roster_publish)

        bad = propose(c, "gap")
        assert not bad["relations"]
        assert [gap["code"] for gap in bad["gaps"]] == ["extraction-schema-violation"]
        post(
            c,
            f"/api/proposals/{bad['id']}/review",
            {"status": "rejected", "rationale": "Reversed endpoints"},
        )
        post(c, f"/api/proposals/{bad['id']}/publish", expected=400)

        bulletin = propose(c, "bulletin")
        assert all(item["reuse_entity_id"] for item in bulletin["entities"])
        approve(c, bulletin)
        approve(c, propose(c, "alias"))
        before = get(c, "/api/graph")
        supports = before["supports"]
        assert len(supports) == 3
        statements = [x["properties"]["statement_id"] for x in supports]
        assert len(set(statements)) == 2
        repeated = next(
            x for x in supports if statements.count(x["properties"]["statement_id"]) == 2
        )
        pin = post(c, "/api/pins", {"label": "Before review"})["id"]
        search = {"pin": pin, "query": "Ada Vale works for", "include_inferred": True}
        old = post(c, "/api/retrieve", search)
        assert old["status"] == "complete" and old["derived"]
        assert any(
            item["quote"] == "Ada Vale works for North Observatory." for item in old["citations"]
        )

        names = {item["properties"]["name"]: item["entity_id"] for item in before["entities"]}
        post(
            c,
            "/api/identity/merge",
            {
                "left": names["Ada Vale"],
                "right": names["A. Vale"],
                "rationale": "Directory alias verified",
            },
        )
        merged = get(c, "/api/graph")
        (decision,) = merged["identity_decisions"]
        assert len(get(c, "/api/reason")["equality"]["classes"]) == 1
        assert len(merged["supports"]) == 3
        post(
            c,
            f"/api/identity/{decision['entity_id']}/unmerge",
            {"version_id": decision["version_id"], "rationale": "Reverse alias decision"},
        )
        assert not get(c, "/api/reason")["equality"]["classes"]
        retract_url = f"/api/supports/{repeated['relationship_id']}/retract"
        post(c, retract_url, {"version_id": "wrong-version", "rationale": "Stale UI"}, expected=400)
        post(
            c,
            retract_url,
            {"version_id": repeated["version_id"], "rationale": "Withdraw one independent support"},
        )
        head = get(c, "/api/graph")
        assert len(head["supports"]) == 2
        assert repeated["properties"]["statement_id"] in {
            r["properties"]["statement_id"] for r in head["supports"]
        }

    with client(tmp_path) as reopened:
        saved = get(reopened, "/api/graph", pin=pin)
        assert saved["supports"] == supports
        assert saved["snapshot"]["ontology_release"] == v1["id"]
        assert post(reopened, "/api/retrieve", search) == old
        assert len(get(reopened, "/api/graph")["supports"]) == 2
        assert first == post(reopened, roster_publish)
        assert len(get(reopened, "/api/graph")["supports"]) == 2


def test_induction_is_grounded_reviewed_and_pinned(tmp_path):
    with client(tmp_path) as c:
        v1 = author(c)
        source = post(c, "/api/samples/method")
        p1 = post(c, "/api/proposals", {"source_id": source["id"]})
        assert not p1["relations"]
        pin = post(c, "/api/pins", {"label": "Before growth"})["id"]
        staged = post(c, f"/api/induction/{source['id']}")
        terms = staged["stage"]["run"]["proposals"]
        assert terms[0]["evidence"][0]["quote"] == "2020"
        assert len(get(c, "/api/state")["releases"]) == 1
        target = f"/api/induction/{staged['id']}/release"
        decisions = [
            {"proposal": i, "outcome": "approve", "rationale": "Verified in Research note"}
            for i in range(len(terms))
        ]
        post(c, target, {"version": "v2", "decisions": decisions[:1]}, expected=400)
        v2 = post(c, target, {"version": "v2", "decisions": decisions})
        assert v2["supersedes"] == "v1"
        assert c.get(f"/api/ontology/{v2['id']}/artifact/review").status_code == 200
        p2 = post(c, "/api/proposals", {"source_id": source["id"]})
        assert p2["release_id"] == v2["id"]
        assert p2["relations"][0]["predicate_id"] == "onto:proposed_in"
        old = get(c, "/api/graph", pin=pin)
        assert old["snapshot"]["ontology_release"] == v1["id"]
        assert "onto:date" not in get(c, f"/api/ontology/{v1['id']}")["schema"]["allowed_classes"]


def test_local_http_and_source_bytes(tmp_path):
    with client(tmp_path) as c:
        index = c.get("/")
        assert "KG Onto Studio Full" in index.text
        assert 'src="/static/studio.js?v=' in index.text
        assert 'id="turtle-draft"' in index.text
        assert index.headers["Cache-Control"] == "no-cache"
        for path in (
            "/static/studio.css?v=5",
            "/static/studio.js?v=6",
            "/static/turtle-editor.js",
            "/static/workflow-map.js?v=5",
        ):
            asset = c.get(path)
            assert asset.status_code == 200
            assert asset.headers["Cache-Control"] == "no-cache"
        assert c.get("/api/state", headers={"Host": "elsewhere.test"}).status_code == 400
        assert c.post("/api/samples/alias", data={"x": "y"}).status_code == 415
        assert (
            c.post(
                "/api/samples/alias", json={}, headers={"Origin": "https://elsewhere.test"}
            ).status_code
            == 403
        )
        text = "# Étude\r\n\r\nAda Vale met Zoë.\r\n"
        source = post(
            c, "/api/sources", {"title": "Unicode", "text": text, "media_type": "text/markdown"}
        )
        assert source["chunks"]
        for chunk in source["chunks"]:
            span = chunk["span"]
            assert text.encode()[span["start"] : span["end"]].decode() == chunk["text"]
        assert get(c, f"/api/sources/{source['id']}")["text"] == text


def test_turtle_preview_publish_and_exact_manifest(tmp_path):
    with client(tmp_path) as c:
        template = get(c, "/api/state")["turtle_template"]
        data = {**template, "version": "rdf-v1"}
        preview = post(c, "/api/ontology/turtle/preview", data)
        assert preview["schema"]["domains"]["onto:works_for"] == ["onto:person"]
        assert not get(c, "/api/state")["releases"]
        release = post(c, "/api/ontology/turtle", data)
        path = f"/api/ontology/{release['id']}/artifact"
        copied = {
            "base_iri": template["base_iri"],
            "version": "rdf-v2",
            "supersedes": release["id"],
            "text": c.get(path + "/ttl").text,
            "manifest": get(c, path + "/policy"),
        }
        restored = post(c, "/api/ontology/turtle/preview", copied)
        assert restored["report"]["manifest_restored"]
        assert any(p["contextualizing"] for p in restored["draft"]["properties"])
        invalid = {**copied, "text": copied["text"].replace('"Person"', '"Employee"')}
        post(c, "/api/ontology/turtle", invalid, expected=400)
        post(c, "/api/ontology/turtle", {**data, "text": "not turtle"}, expected=400)
        assert post(c, "/api/ontology/turtle", copied)["supersedes"] == "rdf-v1"


def test_sample_response_stays_stable_when_switching(tmp_path):
    with client(tmp_path) as c:
        for key, quote in (("roster", "Ada Vale"), ("alias", "A. Vale"), ("roster", "Ada Vale")):
            source = post(c, f"/api/samples/{key}")
            assert source == get(c, f"/api/sources/{source['id']}")
            assert quote in source["text"]
            assert source["chunks"]
        assert len(get(c, "/api/state")["sources"]) == 2


def test_candidate_selection_is_separately_reviewed(tmp_path):
    with client(tmp_path) as c:
        author(c)
        original = propose(c, "roster")
        path = f"/api/proposals/{original['id']}/selection"
        picked = {"entity_keys": ["person"], "relation_keys": []}
        post(
            c,
            path,
            {**picked, "relation_keys": [original["relations"][0]["local_key"]]},
            expected=400,
        )
        selected = post(c, path, picked)
        assert selected["id"] != original["id"] and not selected["reviews"]
        assert selected["report"]["selected_from"] == original["id"]
        approve(c, selected)
        assert not get(c, "/api/graph")["supports"]
        post(c, f"/api/proposals/{original['id']}/publish", expected=400)


@pytest.fixture
def local_chat_server():
    requests = []
    tag = "studio-test:latest"
    embeddings = {"digest": "b" * 64, "requests": []}

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, payload):
            body = json.dumps(payload).encode() + b"\n"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/api/tags":
                self._reply(
                    {
                        "models": [
                            {"name": tag, "digest": "a" * 64},
                            {
                                "name": "studio-embed:latest",
                                "digest": embeddings["digest"],
                                "capabilities": ["embedding"],
                            },
                        ]
                    }
                )
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path == "/api/embed":
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                embeddings["requests"].append(request)
                dim = request["dimensions"]
                self._reply(
                    {
                        "model": "studio-embed:latest",
                        "embeddings": [[1.0] + [0.0] * (dim - 1) for _ in request["input"]],
                    }
                )
                return
            if self.path != "/api/chat":
                self.send_error(404)
                return
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(request)
            if request.get("format") == "json":
                payload = {
                    "proposals": [
                        {
                            "kind": "class",
                            "name": "Station",
                            "definition": "An observing location.",
                            "citations": [{"passage": 0, "quote": "polar station"}],
                        }
                    ]
                }
            else:
                payload = {
                    "entities": [
                        {
                            "key": "p",
                            "name": "Mira Chen",
                            "class_id": "onto:person",
                            "evidence_quotes": ["Mira Chen"],
                        }
                    ],
                    "relations": [],
                }
            self._reply(
                {
                    "model": tag,
                    "message": {"role": "assistant", "content": json.dumps(payload)},
                    "done": True,
                    "done_reason": "stop",
                }
            )

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        runner = Thread(target=server.serve_forever, daemon=True)
        runner.start()
        try:
            yield server.server_port, requests, embeddings
        finally:
            server.shutdown()
            runner.join()


def test_ollama_real_transport_for_custom_source_and_induction(tmp_path, local_chat_server):
    pytest.importorskip("langchain_ollama")
    port, requests, _ = local_chat_server
    with client(tmp_path) as c:
        template = get(c, "/api/state")["turtle_template"]
        base = "https://vocabulary.example/#"
        v1 = post(
            c,
            "/api/ontology/turtle",
            {
                **template,
                "version": "live-v1",
                "base_iri": base,
                "text": template["text"].replace(template["base_iri"], base),
            },
        )
        post(
            c,
            "/api/models",
            {
                "ollama_port": port,
                "ollama_model": "studio-test",
                "ollama": {"temperature": 0.2, "num_predict": 512},
                "jere": {"max_tool_steps": 2},
            },
        )
        assert post(c, "/api/models/ollama/catalog")["models"][0]["name"] == "studio-test:latest"
        source = post(
            c,
            "/api/sources",
            {"title": "Field note", "text": "Mira Chen visited the polar station."},
        )
        params = {"source_id": source["id"], "engine": "ollama"}
        post(c, "/api/proposals", params, expected=400)
        path = f"/api/induction/{source['id']}"
        post(c, path, {"engine": "ollama"}, expected=400)
        assert not requests
        proposal = post(c, "/api/proposals", {**params, "consent": True})
        assert proposal["report"]["model"] == "studio-test:latest"
        assert proposal["report"]["jere"]["max_tool_steps"] == 2
        assert proposal["report"]["exposed_entities"] == []
        assert proposal["entities"][0]["name"] == "Mira Chen"
        assert not get(c, "/api/graph")["entities"]
        approve(c, proposal)
        staged = post(c, path, {"engine": "ollama", "consent": True, "chunks": [0]})
        terms = staged["stage"]["run"]["proposals"]
        assert terms[0]["evidence"][0]["quote"] == "polar station"
        v2 = post(
            c,
            f"/api/induction/{staged['id']}/release",
            {
                "version": "live-v2",
                "decisions": [
                    {"proposal": 0, "outcome": "approve", "rationale": "Supported by the note"}
                ],
            },
        )
        assert v2["base_iri"] == v1["base_iri"] == base
        assert base in c.get(f"/api/ontology/{v2['id']}/artifact/ttl").text
        assert len(requests) == 2 and all(r["options"]["num_gpu"] == 0 for r in requests)
        assert requests[0]["tools"] and not requests[1].get("tools")
        assert all(
            r["options"]["temperature"] == 0.2 and r["options"]["num_predict"] == 512
            for r in requests
        )


def test_index_binds_saved_pin_and_reopens(tmp_path):
    pytest.importorskip("lancedb")
    with client(tmp_path) as c:
        author(c)
        approve(c, propose(c, "roster"))
        pin = post(c, "/api/pins", {"label": "Indexed view"})["id"]
        post(c, "/api/retrieve", {"query": "Observatory", "mode": "lexical"}, expected=400)
        generation = post(c, f"/api/pins/{pin}/index")["generation"]
        assert generation == post(c, f"/api/pins/{pin}/index")["generation"]
        ann = post(c, f"/api/pins/{pin}/index", {"vector_search": "ann", "dimension": 48})
        assert ann["generation"] != generation
        approve(c, propose(c, "alias"))
        newer = post(c, "/api/pins", {"label": "Unindexed view"})["id"]
        post(
            c,
            "/api/retrieve",
            {"query": "Observatory", "mode": "lexical", "pin": newer},
            expected=404,
        )
        post(
            c,
            "/api/retrieve",
            {
                "query": "Observatory",
                "mode": "vector",
                "pin": newer,
                "generation": ann["generation"],
            },
            expected=404,
        )
    with client(tmp_path) as reopened:
        for mode in ("lexical", "vector", "hybrid"):
            selected = ann["generation"] if mode == "vector" else generation
            result = post(
                reopened,
                "/api/retrieve",
                {
                    "query": "Observatory",
                    "mode": mode,
                    "pin": pin,
                    "include_inferred": True,
                    "generation": selected,
                    **({"top_k": 1, "candidate_k": 2} if mode == "hybrid" else {}),
                },
            )
            assert result["generation"] == selected
            assert result["status"] == "complete"
            quotes = [row["quote"] for row in result["citations"]]
            if mode != "vector":
                assert result["derived"]
                assert "Ada Vale works for North Observatory." in quotes
            else:
                # Approximate vector filtering can miss a chunk; it must not fall back.
                assert result["recipe"]["vector_search"] == "ann"
            assert not any("A. Vale" in quote for quote in quotes)
        post(
            reopened,
            "/api/retrieve",
            {"query": "Observatory", "mode": "hybrid", "pin": pin, "top_k": 3, "candidate_k": 2},
            expected=400,
        )


def test_ollama_index_consent_and_digest(tmp_path, local_chat_server):
    pytest.importorskip("lancedb")
    pytest.importorskip("langchain_ollama")
    port, _, embeddings = local_chat_server
    with client(tmp_path) as c:
        author(c)
        approve(c, propose(c, "roster"))
        pin = post(c, "/api/pins", {"label": "Indexed view"})["id"]
        recipe = {"provider": "ollama", "port": port, "model": "studio-embed", "dimension": 8}
        post(c, f"/api/pins/{pin}/index", recipe, expected=422)
        assert not embeddings["requests"]
        built = post(c, f"/api/pins/{pin}/index", {**recipe, "consent": True})
        assert built["recipe"]["digest"] == "b" * 64 and "consent" not in built["recipe"]
        call_count = len(embeddings["requests"])
        assert call_count > 0
        params = {"query": "Observatory", "pin": pin, "generation": built["generation"]}
        post(c, "/api/retrieve", {**params, "mode": "hybrid"}, expected=400)
        assert post(c, "/api/retrieve", {**params, "mode": "lexical"})["chunk_ids"]
        assert len(embeddings["requests"]) == call_count
        assert post(c, "/api/retrieve", {**params, "mode": "hybrid", "consent": True})["chunk_ids"]
        assert len(embeddings["requests"]) == call_count + 1
        assert all(request["options"]["num_gpu"] == 0 for request in embeddings["requests"])
        embeddings["digest"] = "c" * 64
        post(c, "/api/retrieve", {**params, "mode": "vector", "consent": True}, expected=400)
        assert len(embeddings["requests"]) == call_count + 1
