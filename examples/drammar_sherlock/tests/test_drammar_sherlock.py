"""Offline regression tests for the Drammar + Sherlock Holmes 0.6.1 flagship example."""

from __future__ import annotations

import ast
import os
import sys
from pathlib import Path

import pytest

EXAMPLE_DIR = Path(__file__).resolve().parents[1]
if str(EXAMPLE_DIR) not in sys.path:
    sys.path.insert(0, str(EXAMPLE_DIR))

import pipeline  # noqa: E402
from pipeline import (  # noqa: E402
    NOVEL_SHA256,
    GlinerOptions,
    load_novel_chapters,
    run_example,
)

from synirmos.extraction.gliner import CPU_TEST_MODEL_ID  # noqa: E402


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
    result = run_example(
        workspace_dir=tmp_path, html_output=html_path, include_ui_payload=True, gliner=None
    )
    assert result["extraction_flow"] == "fixture"
    assert "gliner" not in result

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


class _StubSchemaBuilder:
    def __init__(self) -> None:
        self.entity_labels: set[str] = set()
        self.relation_labels: set[str] = set()

    def entities(self, described):
        self.entity_labels = set(described)
        return self

    def relations(self, labels):
        self.relation_labels = set(labels)
        return self


class _NarrativeStubBackend:
    """GLiNER2-shaped offline stand-in with deterministic grounded mentions.

    Emits only schema-requested labels: agent surface forms actually present in
    the chunk, plus one ``protects`` relation over the closest grounded pair.
    Labels arrive as the Drammar release names projected to natural phrases
    (``Agent`` -> ``agent``, Refs #149), so schema interrogation is
    case-insensitive and the caseful payload labels round-trip through the
    adapter's collision-checked casefold map. This drives the real adapter
    translation -> validation -> publication path without torch or a
    checkpoint download; it asserts plumbing, not model extraction quality.
    """

    AGENT_SURFACES = ("Holmes", "Sir Henry", "Watson")
    MAX_RELATION_COVER = 380

    def __init__(self) -> None:
        self.extract_calls = 0

    def create_schema(self) -> _StubSchemaBuilder:
        return _StubSchemaBuilder()

    def extract(self, text, schema, **kwargs):
        self.extract_calls += 1
        items = []
        entity_labels = {label.casefold() for label in schema.entity_labels}
        relation_labels = {label.casefold() for label in schema.relation_labels}
        if "agent" in entity_labels:
            for surface in self.AGENT_SURFACES:
                position = text.find(surface)
                if position >= 0:
                    items.append(
                        {
                            "text": surface,
                            "start": position,
                            "end": position + len(surface),
                            "confidence": 0.92,
                        }
                    )
        relations = []
        if "protects" in relation_labels and len(items) >= 2:
            best = None
            for left_index, left in enumerate(items):
                for right in items[left_index + 1 :]:
                    lo = min(left["start"], right["start"])
                    hi = max(left["end"], right["end"])
                    if hi - lo <= self.MAX_RELATION_COVER and (best is None or hi - lo < best[0]):
                        best = (hi - lo, left, right)
            if best is not None:
                relations.append({"head": best[1], "tail": best[2], "confidence": 0.9})
        return {
            "entities": {"Agent": items} if items else {},
            "relation_extraction": {"protects": relations} if relations else {},
        }


def test_gliner_cpu_default_flow_over_same_seam_offline_stub(tmp_path):
    """The default real-model flow runs end-to-end with a stub backend.

    Counts below are deterministic over the pinned novel asset, chunker settings
    and the 14 curated scene chunks, so they pin the full propose -> validate ->
    review -> publish -> retrieve route for ``GlinerExtractor(device="cpu")``.
    The pure model flow never carries the hard-coded showcase keys.
    """

    backend = _NarrativeStubBackend()
    result = run_example(workspace_dir=tmp_path, gliner=GlinerOptions(backend=backend))

    # Pure model flow: the curated showcase belongs to the --fixture override only.
    assert result["extraction_flow"] == "gliner-cpu"
    for fixture_key in ("schema_rejection_gaps", "post_revelation_ch15", "epistemic"):
        assert fixture_key not in result

    gliner = result["gliner"]
    assert gliner["model_id"] == CPU_TEST_MODEL_ID
    assert gliner["device"] == "cpu"
    assert gliner["scenes_proposed"] == 14
    assert gliner["scenes_with_candidates"] == 11
    assert gliner["entities_published"] == 21
    assert gliner["relations_published"] == 4
    assert gliner["by_class"] == {"onto:agent": 21}
    assert gliner["by_predicate"] == {"onto:protects": 4}
    assert gliner["gap_codes"] == []
    totals = gliner["report_totals"]
    assert totals["backend_calls"] == 14 == backend.extract_calls
    assert totals["entities_seen"] == 21
    assert totals["relations_seen"] >= 4
    assert totals["dropped_low_confidence"] == 0

    # Published model claims are citable under the same scoped retrieval contract.
    assert gliner["retrieval_status"] == "complete"
    assert gliner["retrieval_citations"] >= 1
    assert gliner["uncited_record_ids"] == []


def test_gliner_default_flow_requires_extra_or_backend(tmp_path, monkeypatch):
    """Without the gliner extra (and without an injected backend) the default fails fast."""

    monkeypatch.setattr(pipeline, "_gliner_extra_installed", lambda: False)
    with pytest.raises(RuntimeError, match=r"--fixture"):
        run_example(workspace_dir=tmp_path, gliner=GlinerOptions())
    assert not (tmp_path / "drammar_sherlock_lmdb").exists()


def test_fixture_flow_rejects_explorer_with_model(tmp_path):
    """The explorer options belong to the hard-coded flow, not the model flow."""

    with pytest.raises(ValueError, match="hard-coded flow"):
        run_example(workspace_dir=tmp_path, include_ui_payload=True)


@pytest.mark.model
@pytest.mark.skipif(
    os.environ.get("SYNIRMOS_MODEL_TESTS") != "1",
    reason="opt-in: SYNIRMOS_MODEL_TESTS=1 downloads the 74M small checkpoint (CPU)",
)
def test_gliner_cpu_real_checkpoint(tmp_path, monkeypatch):
    """Opt-in real GLiNER 2.5 checkpoint run of the default flow over the 14 scene chunks."""

    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    result = run_example(workspace_dir=tmp_path)
    assert result["extraction_flow"] == "gliner-cpu"
    gliner = result["gliner"]
    assert gliner["model_id"] == CPU_TEST_MODEL_ID
    assert gliner["device"] == "cpu"
    assert gliner["report_totals"]["backend_calls"] == 14
    assert gliner["entities_published"] >= 1
    assert gliner["retrieval_status"] == "complete"
