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
        assert "KG Onto Studio Full" in c.get("/").text
        assert c.get("/static/studio.css").status_code == 200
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


def test_index_binds_saved_pin_and_reopens(tmp_path):
    pytest.importorskip("lancedb")
    with client(tmp_path) as c:
        author(c)
        approve(c, propose(c, "roster"))
        pin = post(c, "/api/pins", {"label": "Indexed view"})["id"]
        post(c, "/api/retrieve", {"query": "Observatory", "mode": "lexical"}, expected=400)
        generation = post(c, f"/api/pins/{pin}/index")["generation"]
        assert generation == post(c, f"/api/pins/{pin}/index")["generation"]
        approve(c, propose(c, "alias"))
        newer = post(c, "/api/pins", {"label": "Unindexed view"})["id"]
        post(
            c,
            "/api/retrieve",
            {"query": "Observatory", "mode": "lexical", "pin": newer},
            expected=404,
        )
    with client(tmp_path) as reopened:
        for mode in ("lexical", "hybrid"):
            result = post(
                reopened,
                "/api/retrieve",
                {"query": "Observatory", "mode": mode, "pin": pin, "include_inferred": True},
            )
            assert result["generation"] == generation
            assert result["status"] == "complete"
            assert result["derived"]
            quotes = [row["quote"] for row in result["citations"]]
            assert "Ada Vale works for North Observatory." in quotes
            assert not any("A. Vale" in quote for quote in quotes)
