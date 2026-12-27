"""Acceptance tests for the S8B migrated S0 reference workloads."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def migrated():
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
        from examples.onto_kg import s0_migrated

        yield s0_migrated


def test_migrated_repository_workload(migrated, tmp_path):
    outcome = migrated.repository(tmp_path)
    assert outcome["merge_to_symbol"] == [
        {"old_path": "src/auth/login.py", "path": "src/auth/gateway.py", "symbol": "Gateway"}
    ]
    assert outcome["service_dependencies"] == [{"service": "Gateway", "dependency": "Keycloak"}]
    assert outcome["deleted"] == [{"path": "docs/legacy.md", "comparison": "first-parent"}]


@pytest.mark.skipif(importlib.util.find_spec("lancedb") is None, reason="rag extra not installed")
def test_migrated_technical_workload(migrated, tmp_path):
    outcome = migrated.technical(tmp_path)
    assert outcome["status"] == "complete"
    assert any("Gateway (GW) depends on Keycloak" in q for q in outcome["quotes"])
    assert not any("no longer" in q for q in outcome["quotes"])
    assert "Gateway" in outcome["entities"]
    assert any(
        inf["predicate"] == "SUPPORTS" and "inverse" in inf["derivation"] and inf["citations"]
        for inf in outcome["inferences"]
    )
    assert outcome["people"] == ["Jane Smith", "John Smith"]


@pytest.mark.skipif(importlib.util.find_spec("lancedb") is None, reason="rag extra not installed")
def test_migrated_growing_workload(migrated, tmp_path):
    outcome = migrated.growing(tmp_path)
    assert outcome["batch_b_context"] == "hybrid"
    assert any(link["decision"] == "candidate" for link in outcome["batch_b_links"])
    assert any("JSmith" in q for q in outcome["before_quotes"])
    assert outcome["ready_before_sync"] is False
    assert outcome["after_jsmith_quotes"] == []
    assert any("withdrew" in q for q in outcome["correction_quotes"])
    assert outcome["historical_revision_id"] == outcome["initial_revision_id"]
    assert outcome["current_revision_id"] == outcome["replaced_revision_id"]
    assert outcome["replaced_revision_id"] == outcome["replayed_revision_id"]
    assert outcome["replay_embedded_rows"] == 0
