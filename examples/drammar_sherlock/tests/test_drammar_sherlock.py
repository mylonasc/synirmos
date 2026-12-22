"""Offline regression tests for the Drammar + Sherlock Holmes 0.6.1 flagship example."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

EXAMPLE_DIR = Path(__file__).resolve().parents[1]
if str(EXAMPLE_DIR) not in sys.path:
    sys.path.insert(0, str(EXAMPLE_DIR))

from pipeline import (  # noqa: E402
    NOVEL_SHA256,
    load_novel_chapters,
    run_example,
)


def test_example_uses_public_synirmos_api_with_zero_gestaltdb_imports():
    """The modernized 0.6.1 example must never bypass Synirmos into gestaltdb."""

    for path in sorted(EXAMPLE_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("gestaltdb"), (
                        f"{path.name} imports {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("gestaltdb"), (
                    f"{path.name} imports from {node.module}"
                )


def test_novel_asset_pinned_and_15_chapters():
    raw, chapters = load_novel_chapters()
    assert len(raw) == 360_867
    assert len(chapters) == 15
    assert chapters[0].number == 1
    assert chapters[0].title == "Mr. Sherlock Holmes"
    assert chapters[-1].number == 15
    assert chapters[-1].title == "A Retrospection"


def test_end_to_end_drammar_sherlock_061(tmp_path):
    html_path = tmp_path / "drammar-explorer.html"
    result = run_example(workspace_dir=tmp_path, html_output=html_path, include_ui_payload=True)

    # 1. Corpus and native Drammar ontology checks.
    assert result["novel_sha256"] == NOVEL_SHA256
    assert result["chapter_count"] == 15
    assert result["total_chunks"] > 100
    assert result["ontology_classes"] == 22
    assert result["ontology_properties"] == 33  # 30 object + 3 datatype attributes
    assert result["native_compiled_rules"] > 75
    assert "domains:onto:in_conflict_with" in result["extraction_only_constraints"]
    assert "ranges:onto:in_conflict_with" in result["extraction_only_constraints"]
    assert result["exported_files"] == ("drammar.ttl", "drammar.policy.json")

    # 2. Closed-world schema rejection + recorded merge & cross-chapter synthesis.
    assert len(result["schema_rejection_gaps"]) == 1
    assert "extraction-schema-violation" in result["schema_rejection_gaps"][0]
    assert result["merge_decision_id"] == "decision:ch13_portrait_revelation"
    assert result["synthesis_claim_id"].startswith("synthesis-claim:")

    # 3. Single-store bitemporal deduction: Ch. 12 vs. Ch. 15 (with and without EqualityPolicy).
    pre = result["pre_revelation_ch12"]
    assert pre["equality_classes"] == 0
    assert pre["stapleton_motive_facts"] == []
    assert pre["stapleton_prime_suspect_facts"] == []

    no_eq = result["post_revelation_no_equality"]
    assert no_eq["equality_classes"] == 0
    assert no_eq["stapleton_motive_facts"] == []
    assert no_eq["stapleton_prime_suspect_facts"] == []

    post = result["post_revelation_ch15"]
    assert post["equality_classes"] == 1
    assert post["gaps"] == []
    assert len(post["stapleton_motive_facts"]) == 2
    assert any("Sir Charles Baskerville" in f for f in post["stapleton_motive_facts"])
    assert any("Sir Henry Baskerville" in f for f in post["stapleton_motive_facts"])
    assert len(post["stapleton_prime_suspect_facts"]) == 2

    # Every prime-suspect deduction traces back to verbatim novel quotes across chapters.
    for proof in post["stapleton_prime_suspect_proofs"]:
        assert proof["rule_id"] == "rule-pack:drammar:prime_suspect_motive_and_means"
        assert proof["gaps"] == []
        quotes = proof["supporting_quotes"]
        assert any("Rodger Baskerville" in q for q in quotes)
        assert any("With designs upon the succession." in q for q in quotes)
        assert any("Here he kennelled it and waited" in q for q in quotes)

    # All native ontology + narrative RulePack inferences fire.
    inferred_preds = set(post["inferred_predicates"])
    assert {
        "inferred:agent_in_conflict",
        "inferred:frustrates_plan",
        "inferred:has_inheritance_motive",
        "inferred:prime_suspect_against",
        "inferred:moral_dilemma_over",
        "inferred:appraised_distress_for",
        "inferred:holds_false_belief",
        "onto:intends_plan",
        "onto:is_intended_by",
        "onto:precedes",
    } <= inferred_preds

    # 4. Graph-backed spatio-temporal alibi reasoning (Ch. 5 vs. Ch. 15 flashback).
    ch5 = result["alibi_at_ch5"]
    assert len(ch5) == 1
    assert ch5[0]["predicate"] == "inferred:alibi_clears"
    assert ch5[0]["subject"] == "Barrymore"
    assert ch5[0]["object"] == "Regent Street Shadowing"
    assert (ch5[0]["valid_start"], ch5[0]["valid_end"]) == ("1889-10-03", "1889-10-04")
    assert any("Barrymore is at the Hall" in q for q in ch5[0]["quotes"])

    ch15 = result["alibi_at_ch15"]
    assert {(row["predicate"], row["subject"], row["object"]) for row in ch15} == {
        ("inferred:alibi_clears", "Barrymore", "Regent Street Shadowing"),
        ("inferred:present_for_event", "Jack Stapleton", "Regent Street Shadowing"),
    }
    stapleton_present = next(
        row for row in ch15 if row["predicate"] == "inferred:present_for_event"
    )
    assert (stapleton_present["valid_start"], stapleton_present["valid_end"]) == (
        "1889-10-03",
        "1889-10-04",
    )
    assert any("Mexborough Private Hotel" in q for q in stapleton_present["quotes"])

    # 5. Native epistemic dramatic irony (Watson's belief vs. world refutation).
    epistemic = result["epistemic"]
    assert epistemic["watson_believes_sibling"] == "supported"
    assert any("introducing you to my sister" in q for q in epistemic["watson_quotes"])
    assert epistemic["world_sibling_status"] == "refuted"
    assert any("in reality his wife." in q for q in epistemic["world_quotes"])

    # 6. Scoped cited retrieval (include_inferred=True) with zero uncited records
    #    and zero leaked refuted/belief onto:sibling_of edges.
    for ret in (result["retrieval_hound"], result["retrieval_portrait"]):
        assert ret["status"] == "complete"
        assert ret["uncited_record_ids"] == []
        assert len(ret["citations"]) >= 1
        assert len(ret["traversed"]) >= 1
        assert all(pred != "onto:sibling_of" for _, pred, _ in ret["traversed"])

    # 7. Interactive offline HTML workbench: temporal snapshots, exact citations, QA pairs, tooltips.
    assert html_path.is_file()
    html = html_path.read_text(encoding="utf-8")
    assert "Drammar Narrative KG Explorer" in html
    assert "data-tip=" in html
    assert "http://" not in html and "https://" not in html

    payload = result["ui_payload"]
    assert [s["chapter"] for s in payload["snapshots"]] == [2, 3, 4, 5, 7, 9, 12, 13, 14, 15]
    by_ch = {s["chapter"]: s for s in payload["snapshots"]}
    assert by_ch[12]["reasoning_eq"]["equality_classes"] == []
    assert len(by_ch[13]["reasoning_eq"]["equality_classes"]) == 1
    assert len(by_ch[15]["nodes"]) > len(by_ch[2]["nodes"])

    assert len(payload["qa_pairs"]) == 7
    for qa in payload["qa_pairs"]:
        assert qa["question"] and qa["answer"] and qa["capability_tip"]
        assert qa["citations"], f"QA {qa['id']} must carry verified novel citations"
        for cite in qa["citations"]:
            ch_text = payload["chapters"][str(cite["chapter"])]["text"]
            assert ch_text[cite["char_start"] : cite["char_end"]] == cite["quote"]
