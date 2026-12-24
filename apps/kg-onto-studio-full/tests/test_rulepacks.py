"""RulePack publishing, validation and pinned point reasoning through the demo API."""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient
from kg_onto_studio_full import workflow as workflow_module
from kg_onto_studio_full.main import create_app
from kg_onto_studio_full.rules import PRESETS

REPO_ROOT = Path(__file__).resolve().parents[3]

CLASSES = (
    "onto:agent",
    "onto:plan",
    "onto:action",
    "onto:situation",
    "onto:goal",
    "onto:asset",
    "onto:value",
    "onto:instrument",
    "onto:belief",
    "onto:state",
    "onto:location",
    "onto:territory",
    "onto:event",
)
PROPERTIES = (
    ("onto:intends_plan", "onto:agent", "onto:plan"),
    ("onto:in_conflict_with", "onto:plan", "onto:plan"),
    ("onto:has_plan_step", "onto:plan", "onto:action"),
    ("onto:has_effect", "onto:action", "onto:situation"),
    ("onto:frustrates_goal", "onto:situation", "onto:goal"),
    ("onto:motivates_plan", "onto:goal", "onto:plan"),
    ("onto:has_goal", "onto:agent", "onto:goal"),
    ("onto:next_heir_of", "onto:agent", "onto:asset"),
    ("onto:holds_asset", "onto:agent", "onto:asset"),
    ("onto:targets_asset", "onto:plan", "onto:asset"),
    ("onto:engages_value", "onto:agent", "onto:value"),
    ("onto:bound_to", "onto:agent", "onto:agent"),
    ("onto:threatens_value", "onto:plan", "onto:value"),
    ("onto:controls_instrument", "onto:plan", "onto:instrument"),
    ("onto:holds_belief", "onto:agent", "onto:belief"),
    ("onto:contradicts_state", "onto:belief", "onto:state"),
    ("onto:located_at", "onto:agent", "onto:location"),
    ("onto:region", "onto:location", "onto:territory"),
    ("onto:takes_place_at", "onto:event", "onto:location"),
)


def client(root):
    return TestClient(create_app(root, env={}), base_url="http://localhost")


def get(c, path, **params):
    response = c.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def post(c, path, body=None, expected=None):
    response = c.post(path, json={} if body is None else body)
    assert response.status_code in ((expected,) if expected else (200, 201)), response.text
    return response.json()


def drammar_release(c):
    """A Drammar-shaped fixture release declaring every preset rule predicate."""

    return post(
        c,
        "/api/ontology",
        {
            "version": "drammar-v1",
            "classes": [
                {"class_id": cid, "name": cid.split(":", 1)[1].replace("_", " ")} for cid in CLASSES
            ],
            "properties": [
                {
                    "property_id": pid,
                    "name": pid.split(":", 1)[1].replace("_", " "),
                    "domains": [domain],
                    "ranges": [rng],
                }
                for pid, domain, rng in PROPERTIES
            ],
        },
    )


def drammar_script(sample, schema, known, text):
    """A scripted JERE reply publishing narrative edges over the field report."""

    records = [
        {
            "key": "ada",
            "name": "Ada Vale",
            "class_id": "onto:agent",
            "evidence_quotes": ["Ada Vale"],
        },
        {
            "key": "mira",
            "name": "Mira Chen",
            "class_id": "onto:agent",
            "evidence_quotes": ["Mira Chen"],
        },
        {
            "key": "p1",
            "name": "Northern plan",
            "class_id": "onto:plan",
            "evidence_quotes": ["North Observatory"],
        },
        {
            "key": "p2",
            "name": "Coastal plan",
            "class_id": "onto:plan",
            "evidence_quotes": ["Coastal Institute"],
        },
    ]
    edges = [
        {
            "source": "ada",
            "target": "p1",
            "predicate_id": "onto:intends_plan",
            "evidence_quotes": ["Ada Vale works for North Observatory."],
        },
        {
            "source": "mira",
            "target": "p2",
            "predicate_id": "onto:intends_plan",
            "evidence_quotes": ["Mira Chen works for Coastal Institute."],
        },
        {
            "source": "p1",
            "target": "p2",
            "predicate_id": "onto:in_conflict_with",
            "evidence_quotes": ["Ada Vale collaborates with Mira Chen."],
        },
    ]
    tool = workflow_module.FakeToolCall(
        name="get_subject_excerpt", args={"start": 0, "length": 100}
    )
    return (
        workflow_module.FakeChatMessage(tool_calls=(tool,)),
        workflow_module.FakeChatMessage(
            content=json.dumps({"entities": records, "relations": edges})
        ),
    )


def publish_field_report_chapter1(c):
    source = post(c, "/api/samples/field-report")
    proposal = post(c, "/api/proposals", {"source_id": source["id"], "chunk": 0})
    assert len(proposal["relations"]) == 3 and len(proposal["entities"]) == 4
    handle = proposal["id"]
    post(
        c, f"/api/proposals/{handle}/review", {"status": "approved", "rationale": "Checked quotes"}
    )
    post(c, f"/api/proposals/{handle}/publish")
    return source


def test_presets_are_listed_and_publishing_is_validated(tmp_path):
    with client(tmp_path) as c:
        listing = get(c, "/api/rules")
        assert [p["id"] for p in listing["presets"]] == [
            "drammar-alibi-rules-v1",
            "drammar-narrative-rules-v1",
        ]
        assert len(listing["presets"][1]["rules"]) == 7 and len(listing["presets"][0]["rules"]) == 2
        assert listing["packs"] == []

        unknown_preset = post(c, "/api/rules", {"preset": "nope-v1"}, expected=400)
        assert "Unknown rule preset" in unknown_preset["detail"]

        release = drammar_release(c)
        narrative = post(c, "/api/rules", {"preset": "drammar-narrative-rules-v1"})
        assert narrative["version"] == "drammar-narrative-rules-v1"
        assert narrative["activation"] == release["id"]
        assert narrative["release_version"] == "drammar-v1"
        assert narrative["preset"] == "drammar-narrative-rules-v1"
        assert len(narrative["rules"]) == 7

        replay = post(c, "/api/rules", {"preset": "drammar-narrative-rules-v1"}, expected=400)
        assert "new immutable rule pack version" in replay["detail"]

        bad = post(
            c,
            "/api/rules",
            {
                "version": "bad-v1",
                "rules": [
                    {
                        "rule_id": "demo:bad",
                        "body": [
                            {
                                "subject": {"variable": "a"},
                                "predicate": "onto:mystery",
                                "object": {"variable": "b"},
                            }
                        ],
                        "head": {
                            "subject": {"variable": "a"},
                            "predicate": "inferred:mystery",
                            "object": {"variable": "b"},
                        },
                    }
                ],
            },
            expected=400,
        )
        assert "unknown: onto:mystery" in bad["detail"]

        alibi = post(c, "/api/rules", {"preset": "drammar-alibi-rules-v1"})
        typed = post(c, f"/api/rules/{alibi['id']}/evaluate", expected=400)
        assert "typed rules" in typed["detail"]
        assert len(get(c, "/api/rules")["packs"]) == 2


def test_preset_reasoning_proves_facts_with_verbatim_citations(tmp_path, monkeypatch):
    monkeypatch.setattr(workflow_module, "_script", drammar_script)
    with client(tmp_path) as c:
        release = drammar_release(c)
        source = publish_field_report_chapter1(c)
        pack = post(c, "/api/rules", {"preset": "drammar-narrative-rules-v1"})

        graph = get(c, "/api/graph")
        by_name = {e["properties"]["name"]: e["entity_id"] for e in graph["entities"]}
        ada, mira = by_name["Ada Vale"], by_name["Mira Chen"]

        report = post(c, f"/api/rules/{pack['id']}/evaluate?predicate=inferred:agent_in_conflict")
        assert report["release"] == "drammar-v1"
        assert report["ontology_activation"] == release["id"]
        assert report["rule_pack_fingerprint"] == pack["fingerprint"]
        assert report["complete"] and report["gaps"] == []
        facts = [
            (f["fact"]["subject"], f["fact"]["predicate"], f["fact"]["object"])
            for f in report["inferred"]
        ]
        assert facts == [(ada, "inferred:agent_in_conflict", mira)]
        (conflict,) = report["inferred"]

        # One rule step over the three published supports, each cited to source bytes.
        (step,) = conflict["steps"]
        assert step["rule_id"] == "rule-pack:drammar:agent_conflict_from_plans"
        assert {(p["subject"], p["predicate"], p["object"]) for p in step["premises"]} == {
            (ada, "onto:intends_plan", by_name["Northern plan"]),
            (mira, "onto:intends_plan", by_name["Coastal plan"]),
            (by_name["Northern plan"], "onto:in_conflict_with", by_name["Coastal plan"]),
        }
        assert len(conflict["leaves"]) == 3
        quotes = {cite["quote"] for leaf in conflict["leaves"] for cite in leaf["citations"]}
        assert quotes == {
            "Ada Vale works for North Observatory.",
            "Mira Chen works for Coastal Institute.",
            "Ada Vale collaborates with Mira Chen.",
        }
        raw = source["text"].encode("utf-8")
        for leaf in conflict["leaves"]:
            assert leaf["record_id"] and leaf["version_id"]
            for cite in leaf["citations"]:
                assert cite["span"]["revision_id"] == source["id"]
                assert raw[cite["span"]["start"] : cite["span"]["end"]].decode() == cite["quote"]
        assert report["uncited"] == 0
        # Derived facts stay read-time: the published graph is untouched.
        assert len(get(c, "/api/graph")["supports"]) == 3

        # A hand-authored pack publishes and evaluates the same way.
        rivals = post(
            c,
            "/api/rules",
            {
                "version": "demo-plans-v1",
                "rules": [
                    {
                        "rule_id": "demo:plan_holder",
                        "body": [
                            {
                                "subject": {"variable": "a"},
                                "predicate": "onto:intends_plan",
                                "object": {"variable": "p"},
                            }
                        ],
                        "head": {
                            "subject": {"variable": "a"},
                            "predicate": "inferred:intends_something",
                            "object": {"variable": "p"},
                        },
                    }
                ],
            },
        )
        derived = post(
            c, f"/api/rules/{rivals['id']}/evaluate?predicate=inferred:intends_something"
        )
        assert {(f["fact"]["subject"], f["fact"]["object"]) for f in derived["inferred"]} == {
            (ada, by_name["Northern plan"]),
            (mira, by_name["Coastal plan"]),
        }

        # Reviewed identity becomes an explicit read-time equality report.
        post(
            c,
            "/api/identity/merge",
            {
                "left": by_name["Northern plan"],
                "right": by_name["Coastal plan"],
                "rationale": "Same scheme",
            },
        )
        merged = post(c, f"/api/rules/{pack['id']}/evaluate?equality=on")
        (group,) = merged["equality"]["classes"]
        assert set(group["members"]) == {by_name["Northern plan"], by_name["Coastal plan"]}
        (support,) = merged["equality"]["supports"]
        assert support["decision"]["rationale"] == "Same scheme"
        # Equality stays read-time: the same derived fact still proves from published supports.
        assert (ada, "inferred:agent_in_conflict", mira) in {
            (f["fact"]["subject"], f["fact"]["predicate"], f["fact"]["object"])
            for f in merged["inferred"]
        }
        assert all(
            f["steps"]
            and f["leaves"]
            and any(cite["quote"] for leaf in f["leaves"] for cite in leaf["citations"])
            for f in merged["inferred"]
        )
        without = post(c, f"/api/rules/{pack['id']}/evaluate")
        assert without.get("equality") is None

        # A saved pin replays the same derived facts at its exact read point.
        saved = post(c, "/api/pins", {"label": "Rules active"})
        pin = saved["id"]
        # A later commit must not change the authenticated history prefix.
        post(c, "/api/sources", {"title": "Later source", "text": "Not visible at the pin."})
        replayed = post(c, f"/api/rules/{pack['id']}/evaluate?pin={pin}")
        assert replayed["complete"]
        original = saved["scope"]["snapshot"]
        for field in ("commit_horizon", "point", "provenance_fingerprint", "ontology_release"):
            assert replayed["snapshot"][field] == original[field]
        assert replayed["snapshot"]["rule_pack_id"] == pack["id"]
        with_equality = post(c, f"/api/rules/{pack['id']}/evaluate?pin={pin}&equality=on")
        assert with_equality["snapshot"] == replayed["snapshot"]
        assert with_equality["equality"]["classes"] == merged["equality"]["classes"]
        assert (ada, "inferred:agent_in_conflict", mira) in {
            (f["fact"]["subject"], f["fact"]["predicate"], f["fact"]["object"])
            for f in replayed["inferred"]
        }

        # A pack published after that pin is not silently visible there.
        stale = post(c, "/api/rules", {"version": "late-v1", "rules": rivals["rules"]})
        too_early = post(c, f"/api/rules/{stale['id']}/evaluate?pin={pin}", expected=400)
        assert "published after the selected read point" in too_early["detail"]
        post(c, "/api/ontology", get(c, "/api/state")["template"])
        other_pin = post(c, "/api/pins", {"label": "Other release"})["id"]
        wrong_release = post(c, f"/api/rules/{pack['id']}/evaluate?pin={other_pin}", expected=400)
        assert "ontology release" in wrong_release["detail"]


def _strip_contract_versions(value):
    if isinstance(value, dict):
        return {k: _strip_contract_versions(v) for k, v in value.items() if k != "schema_version"}
    if isinstance(value, list):
        return [_strip_contract_versions(v) for v in value]
    return value


def test_presets_match_the_example_builders(tmp_path):
    """The static preset assets stay byte-identical to examples/drammar_sherlock."""

    sys.path.insert(0, str(REPO_ROOT / "examples" / "drammar_sherlock"))
    try:
        from drammar_ontology import build_alibi_rule_pack, build_narrative_rule_pack
    finally:
        sys.path.pop(0)
    builders = {
        "drammar-narrative-rules-v1": build_narrative_rule_pack,
        "drammar-alibi-rules-v1": build_alibi_rule_pack,
    }
    for stem, build in builders.items():
        pack = build(
            ontology_activation="urn:synirmos:placeholder-activation",
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        data = _strip_contract_versions(pack.model_dump(mode="json"))
        data.pop("ontology_activation")
        data.pop("created_at")
        asset = json.loads((PRESETS / f"{stem}.json").read_text(encoding="utf-8"))
        assert data == asset
        assert pack.version == stem
