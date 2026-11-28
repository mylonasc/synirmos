"""D1 extraction: source-free persistence, explicit readiness, legacy goldens."""

from __future__ import annotations

import hashlib
import subprocess
import sys
from datetime import UTC, datetime

import pytest
from gestaltdb.graphdb import GraphDB
from gestaltdb.temporal import TemporalInstant

from synirmos.core.models import GraphSettings
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.errors import GraphClosedError, IndexNotReadyError
from synirmos.storage.graph import GraphSink
from synirmos.storage.records import EntityWrite, RelationshipWrite

NOW = datetime(2026, 11, 28, tzinfo=UTC)


def document(**updates):
    return EntityWrite(
        **(
            dict(
                logical_id="document:notes",
                labels=("Document",),
                properties={"title": "Notes"},
                valid_from=NOW,
                origin="text",
                origin_id="notes",
                event_id="event:notes",
                run_id="run:docs",
                info_horizon=NOW,
            )
            | updates
        )
    )


def test_backend_import_does_not_load_sources_or_models():
    code = """
import importlib.abc
import sys
class BlockSources(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith(("synirmos.sources", "synirmos.storage.mappings",
                                "pygit2", "langchain", "httpx")):
            raise AssertionError(f"generic persistence imported {fullname}")
sys.meta_path.insert(0, BlockSources())
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.backends.gestaltdb_writes import GestaltGraphWriter
from synirmos.storage.profiles import compose_profiles
assert "synirmos.storage.graph" not in sys.modules
assert "synirmos.storage.repository" not in sys.modules
"""
    subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, text=True)


def test_arbitrary_document_vocabulary_without_repository_defaults(tmp_path):
    settings = GraphSettings(path=str(tmp_path / "graph"))
    with GestaltGraphStore.create(
        settings, run_id="run:docs", node_indexes=("title",), edge_indexes=("weight",)
    ) as store:
        assert store.run_id == "run:docs"
        assert store.write_entities([document()], analysis_run_id="run:docs").entities_written == 1
        relationship = RelationshipWrite(
            edge_id="relation:notes",
            edge_type="https://example.test/refersTo",
            source="document:notes",
            target="document:notes",
            properties={"weight": 1},
            valid_from=NOW,
            origin="text",
            origin_id="notes",
            event_id="event:relation",
            run_id="run:docs",
            info_horizon=NOW,
        )
        store.write_relationships([relationship], analysis_run_id="run:docs")
        assert store.label_counts(("Document",)) == {"Document": 1}
        assert store.edge_counts((relationship.edge_type,)) == {relationship.edge_type: 1}
        assert store.find_nodes("Document", "title", "Notes")[0]["title"] == "Notes"
        assert store.neighbors("document:notes", relationship.edge_type) == ["document:notes"]
        assert store.edge_as_of(relationship.edge_id, NOW)["type"] == relationship.edge_type
        assert len(store.edge_history(relationship.edge_id)) == 1
        statistics = store._db.index_statistics()
        assert statistics["indexed_node_properties"] == ("title",)
        assert statistics["indexed_edge_properties"] == ("weight",)
    assert store.is_closed
    store.close()
    with pytest.raises(GraphClosedError):
        store.check_ready()
    with GestaltGraphStore.open(settings, run_id="resume", node_indexes=("title",)) as reopened:
        assert reopened.current_node("document:notes")["title"] == "Notes"
        assert reopened.node_as_of("document:notes", NOW)["prov_info_horizon"] == NOW.isoformat()


def test_explicit_barrier_and_unindexed_lookup_never_silently_return_empty(tmp_path, monkeypatch):
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "graph")), run_id="run:docs", node_indexes=("title",)
    ) as store:
        store.write_entities([document()], analysis_run_id="run:docs", defer_indexes=True)
        stale = store.stale_indexes()
        assert stale
        with monkeypatch.context() as guard:
            guard.setattr(
                store, "rebuild_deferred", lambda: pytest.fail("read attempted hidden repair")
            )
            reads = (
                lambda: store.check_ready(),
                lambda: store.node_as_of("document:notes", NOW),
                lambda: store.node_history("document:notes"),
                lambda: store.edge_as_of("missing", NOW),
                lambda: store.edge_history("missing"),
                lambda: store.find_nodes("Document", "title", "Notes"),
                lambda: store.neighbors("document:notes", "link"),
                lambda: store.label_counts(("Document",)),
                lambda: store.edge_counts(("link",)),
            )
            for read in reads:
                with pytest.raises(IndexNotReadyError, match="prepare_reads"):
                    read()
            assert store.stale_indexes() == stale
        store.prepare_reads()
        assert store.stale_indexes() == ()
        store.prepare_reads()  # repeatable without a rebuild
        assert store.find_nodes("Document", "title", "Notes")
        with pytest.raises(IndexNotReadyError, match="No declared"):
            store.find_nodes("Document", "undeclared", "Notes")


def test_missing_declared_indexes_are_detected_and_explicitly_registered(tmp_path):
    database = GraphDB.create(tmp_path / "graph", backend="lmdb")
    with GestaltGraphStore(
        database, run_id="run:docs", node_indexes=("title",), edge_indexes=("weight",)
    ) as store:
        with pytest.raises(IndexNotReadyError, match="title.*weight"):
            store.check_ready()
        store.prepare_reads()
        store.check_ready()


@pytest.mark.parametrize("factory", [GestaltGraphStore, GraphSink])
@pytest.mark.parametrize("method", ["create", "open"])
def test_failed_startup_index_declaration_closes_owned_handle(
    tmp_path, monkeypatch, factory, method
):
    settings = GraphSettings(path=str(tmp_path / "graph"))
    database = GraphDB.create(settings.path, backend="lmdb")
    closed = []
    close = database.close

    def close_and_record():
        closed.append(True)
        close()

    def fail():
        raise RuntimeError("index declaration failed")

    monkeypatch.setattr(database, "close", close_and_record)
    monkeypatch.setattr(database, "index_statistics", fail)
    monkeypatch.setattr(GraphDB, method, lambda *args, **kwargs: database)
    with pytest.raises(RuntimeError, match="index declaration failed"):
        getattr(factory, method)(settings, run_id="test")
    assert closed == [True]


def test_legacy_values_keep_native_property_types_and_compatibility_exports(tmp_path):
    from synirmos.storage import graph, records
    from synirmos.storage.mappings.repository import map_discovery, map_git_index

    for name in ("EntityWrite", "RelationshipWrite", "MappedGraph", "VersionRecord", "WriteReport"):
        assert getattr(graph, name) is getattr(records, name)
    assert graph.map_discovery is map_discovery
    assert graph.map_git_index is map_git_index
    write = document(properties={"timestamp": NOW, "raw": b"bytes"})
    assert write.properties["timestamp"] is NOW
    assert write.properties["raw"] == b"bytes"
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "graph")), run_id="run:docs"
    ) as store:
        # Existing default JSON serialization rejects Python datetime/bytes;
        # extraction must not silently stringify them to satisfy neutral values.
        with pytest.raises(TypeError, match="not JSON serializable"):
            store.write_entities([write], analysis_run_id="run:docs")
        assert store.current_node(write.logical_id) is None
        instant = TemporalInstant.from_datetime(NOW)
        tagged = document(properties={"timestamp": instant})
        store.write_entities([tagged], analysis_run_id="run:docs")
        assert store.current_node(tagged.logical_id)["timestamp"] == instant
        assert store.node_history(tagged.logical_id)[0].properties["timestamp"] == instant


def test_pre_extraction_repository_mapping_and_version_goldens(tmp_path):
    # Recorded against 25e50c7 before persistence/mappings moved, not regenerated.
    from tests.test_graph import (
        DAY_ONE,
        RUN_ID,
        T0,
        commit,
        discovery,
        git_index,
        ids,
        map_discovery,
        map_git_index,
        selection,
        work_item,
    )

    boundary = commit("b" * 40, committed_at=T0)
    tip = commit("c" * 40, parents=(boundary.sha,), committed_at=DAY_ONE)
    mapped = map_git_index(git_index(selection((tip,), (boundary,))), ids(), run_id=RUN_ID)
    assert hashlib.sha256(mapped.model_dump_json().encode()).hexdigest() == (
        "9c198e4798796e5f45839b4de014137aaadcd0849040f31146de2ed1d76cbf23"
    )
    items = map_discovery(discovery(work_items=(work_item(10),)), ids(), run_id=RUN_ID)
    assert hashlib.sha256(items.model_dump_json().encode()).hexdigest() == (
        "b6e410722ede6bb75377a4e3550e64b312c9d4289c5a7c0edc5c93d3eae704e1"
    )
    with GraphSink.create(GraphSettings(path=str(tmp_path / "graph")), run_id=RUN_ID) as sink:
        sink.write_entities(mapped.entities, analysis_run_id=RUN_ID)
        assert sink.node_history(ids().commit(tip.sha))[0].version_id == (
            "1531c896-ceb9-5617-bcbc-32fdc2f01a66"
        )
        # Preserve the legacy unindexed lookup behavior, not the new fail-closed default.
        assert sink.find_nodes("Commit", "undeclared", "absent") == []
