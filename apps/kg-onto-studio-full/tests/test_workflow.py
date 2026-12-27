import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import sleep

import pytest
from fastapi.testclient import TestClient
from kg_onto_studio_full import workflow as workflow_module
from kg_onto_studio_full.main import create_app


def client(root, *, env=None):
    return TestClient(create_app(root, env={} if env is None else env), base_url="http://localhost")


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


def wait_job(c, job_id, *, timeout=60.0, terminals=("stopped", "completed", "failed")):
    """Poll a job until it leaves the queued/running/stopping states."""

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = get(c, f"/api/jobs/{job_id}")
        if job["status"] in terminals:
            return job
        sleep(0.05)
    raise AssertionError(f"job {job_id} never reached a terminal state: {job['status']}")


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
        assert graph["structure"]["mentions"]
        assert {item["id"]: item["name"] for item in graph["classes"]}["onto:person"] == "Person"
        assert any(item["id"] == "onto:develops" for item in graph["predicates"])
        viz_asset = c.get("/static/graph-viz.js")
        assert viz_asset.status_code == 200 and "mountGraphSourcesViz" in viz_asset.text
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


def test_identity_revision_targets_the_current_decision_version(tmp_path):
    with client(tmp_path) as c:
        author(c)
        approve(c, propose(c, "roster"))
        approve(c, propose(c, "alias"))
        names = {e["properties"]["name"]: e["entity_id"] for e in get(c, "/api/graph")["entities"]}
        merge = {
            "left": names["Ada Vale"],
            "right": names["A. Vale"],
            "rationale": "Directory alias verified",
        }
        same = post(
            c,
            "/api/identity/merge",
            {**merge, "left": names["Ada Vale"], "right": names["Ada Vale"]},
            expected=400,
        )
        assert "two different individuals" in same["detail"]

        post(c, "/api/identity/merge", merge)
        (first,) = get(c, "/api/graph")["identity_decisions"]

        # Repeating the merge is never a replay: the caller must name the current
        # decision version, and the rejection says exactly which one it replaced.
        repeated = post(c, "/api/identity/merge", merge, expected=400)
        assert "already has an approved identity decision" in repeated["detail"]
        assert first["version_id"][-10:] in repeated["detail"]

        wrong_pair = post(
            c,
            "/api/identity/merge",
            {
                **merge,
                "revision": {
                    "entity_id": "identity:some-other-pair",
                    "version_id": first["version_id"],
                },
            },
            expected=400,
        )
        assert "different identity decision" in wrong_pair["detail"]
        stale = post(
            c,
            "/api/identity/merge",
            {**merge, "revision": {"entity_id": first["entity_id"], "version_id": "version:stale"}},
            expected=400,
        )
        assert "older decision version" in stale["detail"]
        head = get(c, "/api/graph")
        (current,) = head["identity_decisions"]
        assert (current["entity_id"], current["version_id"]) == (
            first["entity_id"],
            first["version_id"],
        )
        assert len(head["supports"]) == 2

        revised = post(
            c,
            "/api/identity/merge",
            {
                **merge,
                "revision": {
                    "entity_id": current["entity_id"],
                    "version_id": current["version_id"],
                },
            },
        )
        assert revised["revised"] is True
        (second,) = get(c, "/api/graph")["identity_decisions"]
        assert second["entity_id"] == first["entity_id"]
        assert second["version_id"] != first["version_id"]
        (support,) = get(c, "/api/reason")["equality"]["supports"]
        assert (support["record_id"], support["version_id"]) == (
            second["entity_id"],
            second["version_id"],
        )
        (identity_class,) = get(c, "/api/reason")["equality"]["classes"]
        assert set(identity_class["members"]) == {merge["left"], merge["right"]}

        post(
            c,
            f"/api/identity/{second['entity_id']}/unmerge",
            {"version_id": second["version_id"], "rationale": "Separate the alias again"},
        )
        assert not get(c, "/api/graph")["identity_decisions"]
        orphan = post(
            c,
            "/api/identity/merge",
            {
                **merge,
                "revision": {"entity_id": second["entity_id"], "version_id": second["version_id"]},
            },
            expected=400,
        )
        assert "no current approved decision" in orphan["detail"]
        fresh = post(c, "/api/identity/merge", merge)
        assert fresh["revised"] is False
        (third,) = get(c, "/api/graph")["identity_decisions"]
        assert third["version_id"] not in {first["version_id"], second["version_id"]}


def test_extraction_job_is_bounded_and_keeps_every_chunk_separate(tmp_path, local_chat_server):
    port, requests, _ = local_chat_server
    with client(tmp_path) as c:
        template = get(c, "/api/state")["turtle_template"]
        post(c, "/api/ontology/turtle", {**template, "version": "batch-v1"})
        source = post(c, "/api/samples/field-report")
        jobs = "/api/jobs"
        base = {"source_id": source["id"], "engine": "jere"}
        post(c, jobs + "/extract", {**base, "chunks": []}, expected=400)
        post(c, jobs + "/extract", {**base, "chunks": list(range(66))}, expected=422)
        post(c, jobs + "/extract", {**base, "chunks": [0, 9]}, expected=400)
        post(
            c,
            jobs + "/extract",
            {**base, "chunks": [0], "source_id": "revision:missing"},
            expected=404,
        )
        post(c, jobs + "/extract", {**base, "budget": 0}, expected=422)
        post(c, jobs + "/extract", {**base, "budget": 66}, expected=422)
        assert c.get(f"{jobs}/missing-job").status_code == 404
        assert c.post(f"{jobs}/missing-job/resume", json={}).status_code == 404

        # Consent is required before any job passage reaches the local model.
        post(
            c,
            "/api/models",
            {
                "ollama_port": port,
                "ollama_model": "studio-test",
                "ollama": {"temperature": 0.2, "num_predict": 512},
            },
        )
        refused = post(
            c, jobs + "/extract", {"source_id": source["id"], "engine": "ollama"}, expected=400
        )
        assert "passages" in refused["detail"]
        assert not requests

        run = post(c, jobs + "/extract", {**base, "chunks": [0, 1, 2, 3]})
        assert run["status"] in {"queued", "running"}
        done = wait_job(c, run["id"])
        assert (done["status"], done["staged"], done["empty"], done["failed"]) == (
            "completed",
            4,
            0,
            0,
        )
        assert done["chunks"] == [0, 1, 2, 3]
        assert done["pending"] == []
        for index, row in enumerate(done["results"]):
            assert row["chunk"] == index and row["chunk_index"] == index and row["id"]
            assert row["subject_span"] == source["chunks"][index]["span"]
            assert row["relations"], row["entities"]
            # Explicit review mode stages nothing published; chunks cannot reuse each other's individuals.
            assert not any(item.get("reuse_entity_id") for item in row["entities"])
        assert not get(c, "/api/graph")["entities"]
        assert not get(c, "/api/graph")["supports"]
        staged = [row["id"] for row in done["results"]]
        assert len(set(staged)) == 4
        for handle in staged:
            post(c, f"/api/proposals/{handle}/publish", expected=400)

        approve(c, done["results"][0])
        assert len(get(c, "/api/graph")["supports"]) == 4
        views = {row["id"]: row for row in get(c, "/api/state")["proposals"]}
        assert views[staged[0]]["published"]
        assert not any(views[handle]["published"] for handle in staged[1:])
        assert not requests
        assert [row["status"] for row in get(c, jobs)["jobs"]] == ["completed"]
        assert get(c, "/api/state")["jobs"]["live"] is False


def test_extraction_job_reports_per_chunk_failures_without_losing_earlier_work(
    tmp_path, monkeypatch
):
    original = workflow_module._script

    def flaky(sample, schema, known, text):
        if "Chapter 2" in text:
            raise ValueError("simulated proposer outage")
        return original(sample, schema, known, text)

    monkeypatch.setattr(workflow_module, "_script", flaky)
    with client(tmp_path) as c:
        template = get(c, "/api/state")["turtle_template"]
        post(c, "/api/ontology/turtle", {**template, "version": "flaky-v1"})
        source = post(c, "/api/samples/field-report")
        run = post(
            c,
            "/api/jobs/extract",
            {"source_id": source["id"], "engine": "jere", "chunks": [0, 1, 2, 3]},
        )
        done = wait_job(c, run["id"])
        # The outage stays a per-passage gap: the run processed the selection and kept earlier work.
        assert done["status"] == "stopped"
        assert "failed or interrupted" in done["note"]
        assert (done["staged"], done["empty"], done["failed"]) == (3, 0, 1)
        failed = done["results"][1]
        assert failed["chunk"] == 1 and not failed["id"] and failed["failed"]
        assert "Extraction failed" in failed["report"]["reason"]
        assert done["pending"] == []
        # A failed passage is a retryable gap: resume re-attempts it (still failing here).
        post(c, f"/api/jobs/{run['id']}/resume", {})
        retried = wait_job(c, run["id"])
        assert retried["status"] == "stopped" and retried["failed"] == 1
        events = get(c, f"/api/jobs/{run['id']}/events", limit=256)["events"]
        assert [
            e["attempt"] for e in events if e["task_id"] == "passage:1" and e["kind"] == "failed"
        ] == [1, 2]
        staged = {row["chunk_index"]: row["id"] for row in done["results"] if row["id"]}
        assert set(staged) == {0, 2, 3}
        views = {row["id"]: row for row in get(c, "/api/state")["proposals"]}
        for index, handle in staged.items():
            assert views[handle]["chunk_index"] == index
            assert views[handle]["subject_span"] == source["chunks"][index]["span"]
        assert not get(c, "/api/graph")["entities"]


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
        index = c.get("/governed")
        assert "KG Onto Studio Full" in index.text
        assert 'src="/static/studio.js?v=' in index.text
        assert 'id="turtle-draft"' in index.text
        assert index.headers["Cache-Control"] == "no-cache"
        for path in (
            "/static/studio.css?v=6",
            "/static/studio.js?v=7",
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
        # Short passage with no graph context omits redundant subject-window tools (#186).
        assert not requests[0].get("tools") and not requests[1].get("tools")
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


@pytest.fixture
def local_openai_server():
    secret = "sk-strata-secret-token"
    records = {"auth": [], "models": 0, "chat": [], "embeddings": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def _reply(self, payload, status=200):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _check_auth(self):
            header = self.headers.get("Authorization")
            records["auth"].append(header)
            if header != f"Bearer {secret}":
                self._reply({"error": {"message": "Unauthorized"}}, status=401)
                return False
            return True

        def do_GET(self):
            if not self._check_auth():
                return
            if self.path.endswith("/models"):
                records["models"] += 1
                self._reply(
                    {
                        "object": "list",
                        "data": [
                            {"id": "strata-chat", "object": "model"},
                            {"id": "strata-embed", "object": "model"},
                        ],
                    }
                )
            else:
                self.send_error(404)

        def do_POST(self):
            if not self._check_auth():
                return
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path.endswith("/embeddings"):
                records["embeddings"].append(request)
                dim = int(request.get("dimensions", 8))
                raw_input = request["input"]
                inputs = [raw_input] if isinstance(raw_input, str) else list(raw_input)
                self._reply(
                    {
                        "object": "list",
                        "data": [
                            {
                                "object": "embedding",
                                "index": idx,
                                "embedding": [1.0] + [0.0] * (dim - 1),
                            }
                            for idx in range(len(inputs))
                        ],
                        "model": request["model"],
                        "usage": {"prompt_tokens": len(inputs), "total_tokens": len(inputs)},
                    }
                )
                return
            if self.path.endswith("/chat/completions"):
                records["chat"].append(request)
                if request.get("response_format", {}).get("type") == "json_object":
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
                    message = {"role": "assistant", "content": json.dumps(payload)}
                    finish_reason = "stop"
                elif request.get("tools") and not any(
                    m.get("role") == "tool" for m in request.get("messages", [])
                ):
                    message = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_strata_1",
                                "type": "function",
                                "function": {
                                    "name": "search_subject_text",
                                    "arguments": json.dumps({"query": "Mira Chen"}),
                                },
                            }
                        ],
                    }
                    finish_reason = "tool_calls"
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
                    message = {"role": "assistant", "content": json.dumps(payload)}
                    finish_reason = "stop"
                self._reply(
                    {
                        "id": f"chatcmpl-strata-{len(records['chat'])}",
                        "object": "chat.completion",
                        "created": 1700000000,
                        "model": request["model"],
                        "choices": [
                            {"index": 0, "message": message, "finish_reason": finish_reason}
                        ],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
                    }
                )
                return
            self.send_error(404)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        runner = Thread(target=server.serve_forever, daemon=True)
        runner.start()
        try:
            yield server.server_port, secret, records
        finally:
            server.shutdown()
            runner.join()


def test_configured_openai_provider_strata_jere_induction_and_indexing(
    tmp_path, local_openai_server
):
    pytest.importorskip("langchain_openai")
    pytest.importorskip("lancedb")
    port, secret, records = local_openai_server
    base_url = f"http://127.0.0.1:{port}/v1"

    with client(tmp_path) as c:
        author(c)
        # Probe available models from the form BEFORE saving the provider.
        post(
            c,
            "/api/models/providers/catalog",
            {"kind": "openai", "base_url": base_url, "api_key": "wrong-key"},
            expected=400,
        )
        probed = post(
            c,
            "/api/models/providers/catalog",
            {"kind": "openai", "base_url": base_url, "api_key": secret},
        )
        assert [m["name"] for m in probed["models"]] == ["strata-chat", "strata-embed"]
        assert secret not in json.dumps(probed)
        assert records["models"] == 1

        saved = post(
            c,
            "/api/models/providers",
            {
                "id": "strata",
                "name": "Strata",
                "kind": "openai",
                "base_url": base_url,
                "api_key": secret,
                "chat_model": "strata-chat",
                "embedding_model": "strata-embed",
                "supports_chat": True,
                "supports_embeddings": True,
                "check_embedding_ctx_length": False,
            },
        )
        assert saved["id"] == "strata" and saved["has_api_key"] is True
        assert "api_key" not in saved
        state = get(c, "/api/state")
        assert secret not in json.dumps(state)
        assert state["models"]["providers"][0]["has_api_key"] is True

        # Editing probe reuses the stored API key via provider_id without re-sending it.
        reprobed = post(
            c,
            "/api/models/providers/catalog",
            {"kind": "openai", "base_url": base_url, "provider_id": "strata"},
        )
        assert [m["name"] for m in reprobed["models"]] == ["strata-chat", "strata-embed"]
        assert records["models"] == 2

        # Editing without passing api_key preserves the saved secret.
        updated = post(
            c,
            "/api/models/providers",
            {
                "id": "strata",
                "name": "Strata Local",
                "kind": "openai",
                "base_url": base_url,
                "chat_model": "strata-chat",
                "embedding_model": "strata-embed",
                "supports_chat": True,
                "supports_embeddings": True,
                "check_embedding_ctx_length": False,
            },
        )
        assert updated["name"] == "Strata Local" and updated["has_api_key"] is True

        catalog = post(c, "/api/models/providers/strata/catalog", {})
        assert [m["name"] for m in catalog["models"]] == ["strata-chat", "strata-embed"]
        assert records["models"] == 3

        source = post(
            c,
            "/api/sources",
            {"title": "Strata field note", "text": "Mira Chen visited the polar station."},
        )
        # JERE via configured OpenAI-compatible provider requires consent.
        post(
            c,
            "/api/proposals",
            {"source_id": source["id"], "engine": "llm", "provider_id": "strata"},
            expected=400,
        )
        assert not records["chat"]
        proposal = post(
            c,
            "/api/proposals",
            {
                "source_id": source["id"],
                "engine": "llm",
                "provider_id": "strata",
                "consent": True,
            },
        )
        assert proposal["report"]["provider_id"] == "strata"
        assert proposal["report"]["provider_kind"] == "openai"
        assert proposal["report"]["model"] == "strata-chat"
        assert proposal["report"]["tool_steps"] == 0
        assert proposal["entities"][0]["name"] == "Mira Chen"
        assert secret not in json.dumps(proposal)
        approve(c, proposal)

        # Ontology induction via Strata requires consent and grounds proposals.
        post(
            c,
            f"/api/induction/{source['id']}",
            {"engine": "llm", "provider_id": "strata"},
            expected=400,
        )
        staged = post(
            c,
            f"/api/induction/{source['id']}",
            {"engine": "llm", "provider_id": "strata", "consent": True, "chunks": [0]},
        )
        assert staged["stage"]["run"]["proposals"][0]["name"] == "Station"

        # LanceDB index build + search via Strata OpenAI-compatible embeddings.
        pin = post(c, "/api/pins", {"label": "Strata indexed"})["id"]
        recipe = {
            "provider": "openai",
            "provider_id": "strata",
            "model": "strata-embed",
            "dimension": 8,
        }
        post(c, f"/api/pins/{pin}/index", recipe, expected=422)
        built = post(c, f"/api/pins/{pin}/index", {**recipe, "consent": True})
        assert built["recipe"]["provider"] == "openai"
        assert built["recipe"]["provider_id"] == "strata"
        assert secret not in json.dumps(built)
        for manifest in (tmp_path / "index").rglob("generation.json"):
            assert secret not in manifest.read_text(encoding="utf-8")

        embed_calls = len(records["embeddings"])
        assert embed_calls > 0
        search_params = {"query": "polar station", "pin": pin, "generation": built["generation"]}
        post(c, "/api/retrieve", {**search_params, "mode": "hybrid"}, expected=400)
        assert post(c, "/api/retrieve", {**search_params, "mode": "lexical"})["chunk_ids"]
        assert len(records["embeddings"]) == embed_calls
        result = post(c, "/api/retrieve", {**search_params, "mode": "hybrid", "consent": True})
        assert result["chunk_ids"]
        assert len(records["embeddings"]) == embed_calls + 1
        assert records["auth"][0] == "Bearer wrong-key"
        assert all(auth == f"Bearer {secret}" for auth in records["auth"][1:])

        # Clearing API key and deleting provider removes credentials cleanly.
        cleared = post(
            c,
            "/api/models/providers",
            {
                "id": "strata",
                "name": "Strata Local",
                "kind": "openai",
                "base_url": base_url,
                "supports_chat": True,
                "supports_embeddings": False,
                "clear_api_key": True,
            },
        )
        assert cleared["has_api_key"] is False
        deleted = post(c, "/api/models/providers/strata/delete", {})
        assert deleted == {"deleted": "strata"}
        assert get(c, "/api/state")["models"]["providers"] == []


def test_configured_ollama_provider_for_jere_and_indexing(tmp_path, local_chat_server):
    pytest.importorskip("langchain_ollama")
    pytest.importorskip("lancedb")
    port, chat_requests, embeddings = local_chat_server

    with client(tmp_path) as c:
        author(c)
        post(
            c,
            "/api/models/providers",
            {
                "id": "ollama-cpu",
                "name": "Local Ollama CPU",
                "kind": "ollama",
                "base_url": f"http://127.0.0.1:{port}",
                "chat_model": "studio-test",
                "embedding_model": "studio-embed",
                "supports_chat": True,
                "supports_embeddings": True,
                "num_gpu": 0,
                "keep_alive": 0,
            },
        )
        catalog = post(c, "/api/models/providers/ollama-cpu/catalog", {})
        assert any(m["name"] == "studio-test:latest" for m in catalog["models"])

        source = post(
            c,
            "/api/sources",
            {"title": "Ollama note", "text": "Mira Chen visited the polar station."},
        )
        proposal = post(
            c,
            "/api/proposals",
            {
                "source_id": source["id"],
                "engine": "llm",
                "provider_id": "ollama-cpu",
                "consent": True,
            },
        )
        assert proposal["report"]["provider_id"] == "ollama-cpu"
        assert proposal["entities"][0]["name"] == "Mira Chen"
        assert len(chat_requests) == 1
        approve(c, proposal)

        pin = post(c, "/api/pins", {"label": "Ollama provider pin"})["id"]
        built = post(
            c,
            f"/api/pins/{pin}/index",
            {
                "provider": "ollama",
                "provider_id": "ollama-cpu",
                "dimension": 8,
                "consent": True,
            },
        )
        assert built["recipe"]["provider_id"] == "ollama-cpu"
        assert built["recipe"]["model"] == "studio-embed:latest"
        assert built["recipe"]["digest"] == embeddings["digest"]
        result = post(
            c,
            "/api/retrieve",
            {
                "query": "polar station",
                "pin": pin,
                "generation": built["generation"],
                "mode": "hybrid",
                "consent": True,
            },
        )
        assert result["chunk_ids"]


def test_startup_auto_configures_openai_from_env(tmp_path, local_openai_server):
    pytest.importorskip("langchain_openai")
    pytest.importorskip("lancedb")
    port, secret, records = local_openai_server
    base_url = f"http://127.0.0.1:{port}/v1"

    # 1. Default hosted OpenAI endpoint when only OPENAI_API_KEY is present in env.
    hosted_root = tmp_path / "hosted"
    with client(hosted_root, env={"OPENAI_API_KEY": secret}) as c:
        providers = get(c, "/api/state")["models"]["providers"]
        assert len(providers) == 1
        oa = providers[0]
        assert oa["id"] == "openai"
        assert oa["name"] == "OpenAI"
        assert oa["base_url"] == "https://api.openai.com/v1"
        assert oa["chat_model"] == "gpt-4.1-mini"
        assert oa["embedding_model"] == "text-embedding-3-small"
        assert oa["supports_chat"] is True and oa["supports_embeddings"] is True
        assert oa["has_api_key"] is True and oa["api_key_source"] == "environment"
        assert secret not in json.dumps(providers)
    # Environment secret is never written into workspace SQLite.
    assert secret.encode("utf-8") not in (hosted_root / "catalog.sqlite3").read_bytes()

    # 2. Custom OpenAI-compatible endpoint + key at startup enables catalog, JERE, and LanceDB.
    env = {
        "OPENAI_API_KEY": secret,
        "OPENAI_BASE_URL": base_url,
        "OPENAI_CHAT_MODEL": "strata-chat",
        "OPENAI_EMBEDDING_MODEL": "strata-embed",
    }
    local_root = tmp_path / "local-env"
    with client(local_root, env=env) as c:
        author(c)
        providers = get(c, "/api/state")["models"]["providers"]
        assert len(providers) == 1 and providers[0]["id"] == "openai"
        assert providers[0]["base_url"] == base_url
        assert providers[0]["api_key_source"] == "environment"
        assert not records["auth"]  # Startup never probes the endpoint.

        catalog = post(c, "/api/models/providers/openai/catalog", {})
        assert [m["name"] for m in catalog["models"]] == ["strata-chat", "strata-embed"]

        source = post(
            c,
            "/api/sources",
            {"title": "Env note", "text": "Mira Chen visited the polar station."},
        )
        proposal = post(
            c,
            "/api/proposals",
            {"source_id": source["id"], "engine": "llm", "provider_id": "openai", "consent": True},
        )
        assert proposal["entities"][0]["name"] == "Mira Chen"
        approve(c, proposal)

        pin = post(c, "/api/pins", {"label": "Env indexed"})["id"]
        built = post(
            c,
            f"/api/pins/{pin}/index",
            {"provider": "openai", "provider_id": "openai", "dimension": 8, "consent": True},
        )
        assert built["recipe"]["provider_id"] == "openai"
        assert built["recipe"]["model"] == "strata-embed"
        result = post(
            c,
            "/api/retrieve",
            {
                "query": "polar station",
                "pin": pin,
                "generation": built["generation"],
                "mode": "hybrid",
                "consent": True,
            },
        )
        assert result["chunk_ids"]
        assert all(auth == f"Bearer {secret}" for auth in records["auth"])
        assert secret.encode("utf-8") not in (local_root / "catalog.sqlite3").read_bytes()

        # Deleting the auto-configured provider persists dismissal across restarts.
        post(c, "/api/models/providers/openai/delete", {})
        assert get(c, "/api/state")["models"]["providers"] == []

    with client(local_root, env=env) as reopened:
        assert get(reopened, "/api/state")["models"]["providers"] == []


def test_structure_kinds_deduplicated_captures_and_full_reset(tmp_path):
    with client(tmp_path) as c:
        author(c)
        # Configure a provider and custom settings that must survive full reset.
        post(
            c,
            "/api/models/providers",
            {
                "id": "strata",
                "name": "Strata",
                "kind": "openai",
                "base_url": "http://127.0.0.1:8080/v1",
                "api_key": "sk-keep-me",
                "chat_model": "strata-chat",
                "supports_chat": True,
                "supports_embeddings": False,
            },
        )
        post(c, "/api/models", {"gliner_threshold": 0.42})

        # Capturing identical text twice reuses the same revision and never duplicates chunks.
        s1 = post(c, "/api/samples/roster")
        s2 = post(
            c,
            "/api/sources",
            {"title": s1["title"], "text": s1["text"], "media_type": s1["media_type"]},
        )
        assert s1["id"] == s2["id"]
        approve(c, propose(c, "roster"))

        graph = get(c, "/api/graph")
        kinds = [node["kind"] for node in graph["structure"]["nodes"]]
        assert kinds.count("Document") == 1
        assert kinds.count("Section") == 1
        assert kinds.count("Chunk") == 1
        assert "text" not in kinds
        doc = next(n for n in graph["structure"]["nodes"] if n["kind"] == "Document")
        sec = next(n for n in graph["structure"]["nodes"] if n["kind"] == "Section")
        assert doc["document_kind"] == "text"
        assert sec["revision_id"] == s1["id"]

        # Reset requires explicit confirmation.
        post(c, "/api/workspace/reset", {"confirm": False}, expected=400)
        assert len(get(c, "/api/graph")["entities"]) == 2

        # Full reset wipes entities, relations, proposals, sources, releases, and cache
        # while keeping configured LLM providers, saved API keys, and model settings.
        result = post(c, "/api/workspace/reset", {"confirm": True})
        assert result["reset"] is True
        assert not (tmp_path / "staging.jsonl").exists()
        assert not (tmp_path / "agent-cache.json").exists()
        state = get(c, "/api/state")
        assert state["releases"] == []
        assert state["sources"] == []
        assert state["proposals"] == []
        assert state["pins"] == []
        assert state["indexes"] == []
        assert state["models"]["settings"]["gliner_threshold"] == 0.42
        assert len(state["models"]["providers"]) == 1
        assert state["models"]["providers"][0]["id"] == "strata"
        assert state["models"]["providers"][0]["has_api_key"] is True

        # Starting fresh works cleanly after full reset.
        author(c)
        assert get(c, "/api/graph")["entities"] == []
        assert get(c, "/api/graph")["supports"] == []


def test_backend_logs_api_stage_filtering_env_level_and_jere_defaults(tmp_path):
    with client(tmp_path, env={"SYNIRMOS_LOG_LEVEL": "DEBUG"}) as c:
        state = get(c, "/api/state")
        jere_settings = state["models"]["settings"]["jere"]
        assert jere_settings["max_tool_steps"] == 10
        assert jere_settings["request_timeout_seconds"] == 30.0

        initial_logs = get(c, "/api/logs")
        assert initial_logs["level"] == "DEBUG"
        assert initial_logs["env_var"] == "SYNIRMOS_LOG_LEVEL"
        assert any(entry["stage"] == "studio.startup" for entry in initial_logs["entries"])

        author(c)
        # Save a provider with a secret and ensure it never appears in backend logs.
        secret = "sk-log-redaction-secret-999"
        post(
            c,
            "/api/models/providers",
            {
                "id": "strata",
                "name": "Strata",
                "kind": "openai",
                "base_url": "http://127.0.0.1:8080/v1",
                "api_key": secret,
                "chat_model": "strata-chat",
                "supports_chat": True,
                "supports_embeddings": False,
            },
        )
        proposal = propose(c, "roster")
        approve(c, proposal)

        all_logs = get(c, "/api/logs", limit=250)
        assert secret not in json.dumps(all_logs)
        stages = set(all_logs["stages"])
        assert "studio.propose" in stages
        assert any(s.startswith("studio.propose.extraction") for s in stages)
        assert "studio.publish" in stages

        filtered = get(c, "/api/logs", stage="studio.propose")
        assert filtered["entries"]
        assert all(
            e["stage"] == "studio.propose" or e["stage"].startswith("studio.propose.")
            for e in filtered["entries"]
        )

        # Update backend log level via API and clear buffer.
        updated = post(c, "/api/logs/level", {"level": "WARNING"})
        assert updated == {"level": "WARNING"}
        assert get(c, "/api/logs")["level"] == "WARNING"

        cleared = post(c, "/api/logs/clear", {})
        assert cleared["cleared"] > 0
        assert get(c, "/api/logs")["entries"] == []


def test_pipeline_entity_linking_auto_links_exact_and_allows_review_overrides(
    tmp_path, local_openai_server
):
    pytest.importorskip("langchain_openai")
    port, secret, _ = local_openai_server
    base_url = f"http://127.0.0.1:{port}/v1"

    with client(tmp_path) as c:
        author(c)
        post(
            c,
            "/api/models/providers",
            {
                "id": "strata",
                "name": "Strata",
                "kind": "openai",
                "base_url": base_url,
                "api_key": secret,
                "chat_model": "strata-chat",
                "supports_chat": True,
                "supports_embeddings": False,
            },
        )
        # 1. Capture a 2-chapter document mentioning Mira Chen in both chapters.
        doc = post(
            c,
            "/api/sources",
            {
                "title": "Expedition diary",
                "text": (
                    "# Chapter 1\n\nMira Chen arrived at the polar station.\n\n"
                    "# Chapter 2\n\nMira Chen reviewed the polar station telemetry.\n"
                ),
                "media_type": "text/markdown",
            },
        )
        assert len(doc["chunks"]) == 2

        # Extract Chapter 1 via Strata (share_context=False; LLM never sets reuse_entity_id).
        p1 = post(
            c,
            "/api/proposals",
            {
                "source_id": doc["id"],
                "chunk": 0,
                "engine": "llm",
                "provider_id": "strata",
                "consent": True,
                "share_context": False,
            },
        )
        assert len(p1["entities"]) == 1 and p1["entities"][0]["reuse_entity_id"] is None
        approve(c, p1)
        graph_after_ch1 = get(c, "/api/graph")
        assert len(graph_after_ch1["entities"]) == 1
        mira_id = graph_after_ch1["entities"][0]["entity_id"]

        # 2. Extract Chapter 2 via Strata with share_context=False:
        # Even though the LLM didn't see graph context or return "reuse",
        # the pipeline EntityLinker automatically links Chapter 2's Mira Chen -> Chapter 1!
        p2 = post(
            c,
            "/api/proposals",
            {
                "source_id": doc["id"],
                "chunk": 1,
                "engine": "llm",
                "provider_id": "strata",
                "consent": True,
                "share_context": False,
            },
        )
        assert p2["entities"][0]["reuse_entity_id"] == mira_id
        lp2 = p2["report"]["linking"]["proposals"][0]
        assert lp2["status"] == "linked"
        assert lp2["strategy"] == "exact_name"
        assert lp2["target_entity_id"] == mira_id
        approve(c, p2)

        # Graph STILL has only 1 canonical Mira Chen, now linked across both chapters!
        graph_after_ch2 = get(c, "/api/graph")
        assert len(graph_after_ch2["entities"]) == 1
        cross = next(
            row
            for row in graph_after_ch2["structure"]["cross_chapter"]
            if row["entity_id"] == mira_id
        )
        assert len(cross["sections"]) == 2

        # 3. Publish roster ("Ada Vale"), then propose alias ("A. Vale"):
        # Fuzzy linker surfaces Ada Vale as AMBIGUOUS (not silently auto-merged),
        # and reviewer accepts the link via POST /api/proposals/{id}/links.
        approve(c, propose(c, "roster"))
        ada_id = next(
            e["entity_id"]
            for e in get(c, "/api/graph")["entities"]
            if e["properties"]["name"] == "Ada Vale"
        )
        alias_prop = propose(c, "alias")
        a_vale_cand = next(e for e in alias_prop["entities"] if e["name"] == "A. Vale")
        assert a_vale_cand["reuse_entity_id"] is None
        a_vale_link = next(
            lp
            for lp in alias_prop["report"]["linking"]["proposals"]
            if lp["local_key"] == a_vale_cand["local_key"]
        )
        assert a_vale_link["status"] == "ambiguous"
        assert a_vale_link["candidates"][0]["entity_id"] == ada_id

        linked_prop = post(
            c,
            f"/api/proposals/{alias_prop['id']}/links",
            {"links": {a_vale_cand["local_key"]: ada_id}},
        )
        updated_cand = next(
            e for e in linked_prop["entities"] if e["local_key"] == a_vale_cand["local_key"]
        )
        assert updated_cand["reuse_entity_id"] == ada_id
        approve(c, linked_prop)

        # No duplicate "A. Vale" entity created; total entities stay 3 (Mira, Ada, North Obs).
        graph_final = get(c, "/api/graph")
        assert len(graph_final["entities"]) == 3


def test_index_build_auto_detects_native_dimension_and_reports_mismatch_clearly(
    tmp_path, local_openai_server
):
    pytest.importorskip("langchain_openai")
    pytest.importorskip("lancedb")
    port, secret, records = local_openai_server
    base_url = f"http://127.0.0.1:{port}/v1"

    with client(tmp_path) as c:
        author(c)
        post(
            c,
            "/api/models/providers",
            {
                "id": "strata",
                "name": "Strata",
                "kind": "openai",
                "base_url": base_url,
                "api_key": secret,
                "chat_model": "strata-chat",
                "embedding_model": "strata-embed",
                "supports_chat": True,
                "supports_embeddings": True,
                "check_embedding_ctx_length": False,
            },
        )
        approve(c, propose(c, "roster"))
        pin = post(c, "/api/pins", {"label": "Auto-dim pin"})["id"]

        # Omit `dimension` -> Studio probes native dimension (8 from fixture) without sending dimensions=.
        built = post(
            c,
            f"/api/pins/{pin}/index",
            {
                "provider": "openai",
                "provider_id": "strata",
                "model": "strata-embed",
                "consent": True,
            },
        )
        assert built["recipe"]["dimension"] == 8
        assert built["recipe"]["native_dimension"] is True
        assert "dimensions" not in records["embeddings"][-1]

        # Hybrid search embeds the query only ONCE across chunk + entity + relation channels.
        before_calls = len(records["embeddings"])
        found = post(
            c,
            "/api/retrieve",
            {
                "query": "Ada Vale",
                "pin": pin,
                "generation": built["generation"],
                "mode": "hybrid",
                "consent": True,
            },
        )
        assert found["chunk_ids"]
        assert found["matched_entity_ids"]
        assert len(records["embeddings"]) == before_calls + 1


def test_job_auto_approve_feeds_progressive_context_across_chapters(tmp_path):
    """Auto-approve jobs run sequentially so each chapter sees earlier published entities."""
    with client(tmp_path) as c:
        author(c)
        report = post(c, "/api/samples/field-report", {})
        assert len(report["chunks"]) == 4

        run = post(
            c,
            "/api/jobs/extract",
            {
                "source_id": report["id"],
                "chunks": [0, 1, 2, 3],
                "engine": "jere",
                "auto_approve": True,
            },
        )
        done = wait_job(c, run["id"])
        assert done["status"] == "completed"
        assert done["auto_approve"] is True
        assert done["staged"] == 4
        assert done["published"] == 4
        assert done["failed"] == 0
        assert all(row["published"] for row in done["results"])

        # Chapter 1 has no prior entities; Chapters 2-4 progressively receive and link earlier entities!
        def linked_count(row):
            return sum(
                1
                for item in row["report"]["linking"]["proposals"]
                if item["status"] in {"linked", "preserved"}
            )

        assert linked_count(done["results"][0]) == 0
        assert linked_count(done["results"][1]) >= 2
        assert linked_count(done["results"][2]) >= 4
        assert linked_count(done["results"][3]) >= 4

        graph = get(c, "/api/graph")
        assert len(graph["entities"]) == 7
        assert len(graph["supports"]) == 12
        by_kind = {
            k: sum(1 for n in graph["structure"]["nodes"] if n["kind"] == k)
            for k in ("Document", "Section", "Chunk")
        }
        assert by_kind == {"Document": 1, "Section": 4, "Chunk": 4}
        assert len({chunk_id for chunk_id, _ in graph["structure"]["mentions"]}) == 4
        assert len(graph["structure"]["cross_chapter"]) == 7

        # Every linked entity must carry ALL chapters' mention evidence (not only the latest
        # chapter's publication) and every entity/support/MENTIONS evidence_id must exist in
        # graph["evidence"] so the Source Evidence Reader stays 1-to-1 with the graph.
        ev_by_id = {ev["evidence_id"]: ev for ev in graph["evidence"]}
        mention_ev = graph["structure"]["mention_evidence"]
        assert len(mention_ev) == len(graph["structure"]["mentions"])
        for eids in mention_ev.values():
            assert eids
            assert all(eid in ev_by_id for eid in eids)
        for sup in graph["supports"]:
            assert sup["evidence_ids"]
            assert all(eid in ev_by_id for eid in sup["evidence_ids"])

        by_name = {e["properties"]["name"]: e for e in graph["entities"]}
        # Ada Vale appears in Ch1 (2x), Ch2 (1x), Ch4 (1x) -> 4 distinct spans across 3 chapters.
        ada_spans = {
            (ev_by_id[eid]["span"]["start"], ev_by_id[eid]["span"]["end"])
            for eid in by_name["Ada Vale"]["evidence_ids"]
        }
        assert len(ada_spans) == 4
        # Aurora method appears in Ch2 (3x), Ch3 (1x), Ch4 (1x) -> 5 distinct spans across 3 chapters.
        aurora_spans = {
            (ev_by_id[eid]["span"]["start"], ev_by_id[eid]["span"]["end"])
            for eid in by_name["Aurora method"]["evidence_ids"]
        }
        assert len(aurora_spans) == 5
        # Every single entity must have spans from at least 2 distinct chapters.
        for name, entity in by_name.items():
            spans = {
                (ev_by_id[eid]["span"]["start"], ev_by_id[eid]["span"]["end"])
                for eid in entity["evidence_ids"]
            }
            assert len(spans) >= 2, f"Expected multi-chapter spans for {name}, got {spans}"

        # Single-chunk auto-approve also publishes immediately.
        roster = post(c, "/api/samples/roster", {})
        single = post(
            c,
            "/api/proposals",
            {"source_id": roster["id"], "chunk": 0, "engine": "jere", "auto_approve": True},
        )
        assert single["published"] is True
        assert len(get(c, "/api/graph")["supports"]) == 13
