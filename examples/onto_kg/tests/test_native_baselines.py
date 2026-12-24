"""S0B probes: what can the native engines do without a new Synirmos facade?"""

from pathlib import Path

import pytest
from gestaltdb.graphdb import Edge, GraphDB, Node
from gestaltdb.ontology import TYPE_PREDICATE
from gestaltdb.reasoning.engine import DatalogEngine, ReasoningLimits
from gestaltdb.reasoning.model import Fact


def test_reference_search_quality_and_work(tmp_path, monkeypatch):
    pytest.importorskip("lancedb")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    from examples.onto_kg.measure_reference import measure

    data = measure(tmp_path)
    assert data["correct_quotes"] == data["hits_at_one"] == 6
    assert data["build"]["embedded_rows"] == 2
    assert data["repeat_build"].get("embedded_rows", 0) == 0
    queries = [data[f"query{i}"] for i in range(6)]
    assert sum(q.get("embedded_queries", 0) for q in queries) == 1
    assert all(0 < q["returned_records"] < data["build"]["returned_records"] for q in queries)


def test_cypher_and_explicit_ontology_evaluation(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    from examples.onto_kg.reference_workloads import AT, ontology

    program = ontology().compile(at=AT, created_by="s0").native.program
    with GraphDB.create(tmp_path / "native", backend="lmdb") as graph:
        graph.put_nodes(
            [
                Node("gw", labels=["Service"], properties={"name": "Gateway"}),
                Node("keycloak", labels=["Component"], properties={"name": "Keycloak"}),
            ]
        )
        graph.put_edges_bulk([Edge("r", "gw", "keycloak", {"type": "REQUIRES"})])
        query = (
            "MATCH (s:Service)-[:REQUIRES]->(p:Component) "
            "WHERE s.name = $name RETURN s.id AS service, p.id AS component"
        )
        assert not graph.query(query, {"name": "Missing"}).records
        [row] = graph.query(query, {"name": "Gateway"}).records
        # Explicit mapping, no automatic association between property labels and ontology IDs.
        observed = Fact(row["service"], "onto:requires", row["component"])
        # Independent subject so domain inference cannot satisfy the subclass check.
        service = Fact("other", TYPE_PREDICATE, "onto:service")
        result = DatalogEngine().evaluate(program, [observed, service], limits=ReasoningLimits())
        assert Fact("keycloak", "onto:supports", "gw") in result.facts
        assert Fact("other", TYPE_PREDICATE, "onto:component") in result.facts
        assert not graph.query("MATCH (a)-[:SUPPORTS]->(b) RETURN a.id").records


def test_lance_project_filter_precedes_top_one_in_both_channels(tmp_path):
    db = pytest.importorskip("lancedb").connect(tmp_path)
    table = db.create_table(
        "technical",
        data=[
            {"project": "apollo", "text": "Gateway supports integration", "vector": [0.9, 0.1]},
            {"project": "hermes", "text": "Gateway Gateway", "vector": [1.0, 0.0]},
        ],
    )
    table.create_fts_index("text")
    for mode, query in (("vector", [1.0, 0.0]), ("fts", "Gateway")):
        broad = table.search(query, query_type=mode).limit(1).to_list()
        assert broad[0]["project"] == "hermes"
        narrow = table.search(query, query_type=mode).where("project = 'apollo'", prefilter=True)
        assert narrow.limit(1).to_list()[0]["project"] == "apollo"
