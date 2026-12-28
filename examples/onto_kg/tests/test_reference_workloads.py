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
    enriched = workload.repository_ast(result)
    file, version, klass = enriched.entities
    of_file, definition = enriched.relations
    assert (version.label, of_file.predicate, file.label) == ("FileVersion", "OF_FILE", "File")
    assert (version.label, definition.predicate, klass.label) == ("FileVersion", "DEFINES", "Class")
    assert (definition.source, definition.target) == (version.id, klass.id)
    [docstring] = enriched.passages
    assert docstring.owner == klass.id
    assert (
        docstring.span.extract(result["source"].encode()) == b'"""Gateway depends on Keycloak."""'
    )


def test_two_parents_and_diffs_emit_composable_graph_facts(workload, tmp_path):
    result = workload.repository(tmp_path / "repo")
    assert [c["comparison"] for c in result["changes"]] == ["first-parent", "other-parent"]
    batch = workload.repository_changes(result)
    assert batch == workload.repository_changes(result)
    source = {e.id: e for e in batch.entities}
    change_ids = {e.id for e in batch.entities if e.label == "Change"}
    assert len(change_ids) == 2
    comparisons = [
        source[e.target].key for e in batch.relations if e.predicate == "COMPARED_AGAINST"
    ]
    assert comparisons == result["parents"]
    [renamed] = [e for e in batch.relations if e.predicate == "MODIFIES"]
    [new_version] = [e for e in batch.relations if e.predicate == "NEW_VERSION"]
    [deleted] = [e for e in batch.relations if e.predicate == "DELETES"]
    assert source[deleted.target].key == "docs/legacy.md"
    assert not any(
        e.source == deleted.source and e.predicate == "NEW_VERSION" for e in batch.relations
    )
    ast_entities = workload.repository_ast(result).entities
    assert renamed.target == ast_entities[0].id
    assert new_version.target == ast_entities[1].id


def test_scoping_before_top_one_and_citation(workload, tmp_path):
    pytest.importorskip("lancedb")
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


def test_governed_append_does_not_imply_replacement(workload, history):
    for key in ("after", "replayed"):
        assert workload.quotes(history[key]) == [workload.ALIAS]


def test_local_replacement_retires_the_exact_prior_occurrence(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    from examples.onto_kg.replace_note import run

    current = run(tmp_path / "local")
    assert current == ["John Smith withdrew the previous alias."]
