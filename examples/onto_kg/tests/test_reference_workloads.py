"""S0 acceptance oracles, including explicit gaps in today's facade."""

import ast
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def workload():
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
        from examples.onto_kg import reference_workloads

        yield reference_workloads


def test_merge_has_two_distinct_comparisons_and_a_grounded_symbol(workload, tmp_path):
    result = workload.repository(tmp_path / "repo")
    assert result == workload.repository(tmp_path / "second")
    deletion, rename = result["changes"]
    assert [deletion["parent_sha"], rename["parent_sha"]] == result["parents"]
    assert deletion["commit_sha"] == rename["commit_sha"] == result["merge"]
    assert (deletion["status"], deletion["path"]) == ("deleted", "docs/legacy.md")
    assert (rename["status"], rename["old_path"], rename["path"]) == (
        "renamed",
        "src/auth/login.py",
        "src/auth/gateway.py",
    )
    symbol = ast.parse(result["source"]).body[0]
    assert symbol.name == "Gateway"
    assert ast.get_docstring(symbol) == "Gateway depends on Keycloak."


@pytest.mark.xfail(strict=True, reason="S2 #157: explicit second parent mislabeled first-parent")
def test_second_parent_label(workload, tmp_path):
    assert workload.repository(tmp_path / "repo")["changes"][1]["comparison"] != "first-parent"


def test_scoping_before_top_one_and_citation(workload, tmp_path):
    result = workload.technical(tmp_path / "graph")
    assert result["apollo"]["status"] == "complete"
    assert "no longer" in workload.quotes(result["both"])[0]
    assert workload.quotes(result["apollo"]) == [workload.GUIDE]
    assert not result["apollo"]["uncited_record_ids"]
    assert set(result["both"]["chunk_ids"]).isdisjoint(result["apollo"]["chunk_ids"])


@pytest.fixture(scope="module")
def history(workload, tmp_path_factory):
    return workload.growing(tmp_path_factory.mktemp("s0") / "graph")


def test_timing_owners_and_replay(workload, history):
    assert not history["early"]["chunk_ids"]
    future, duplicate = history["duplicate_ids"]
    assert future != duplicate
    assert history["one_owner"]["chunk_ids"] == [duplicate]
    initial, revised, replay = history["revision_ids"]
    assert initial != revised == replay
    assert workload.quotes(history["replacement"]) == [workload.CORRECTION]
    for key in ("before", "historical"):
        assert workload.quotes(history[key]) == [workload.ALIAS]


@pytest.mark.xfail(strict=True, reason="S3 #158: same-key ingest alone does not retire old text")
def test_prior_alias_is_not_a_current_hit(history):
    assert all(not history[key]["chunk_ids"] for key in ("after", "replayed"))
