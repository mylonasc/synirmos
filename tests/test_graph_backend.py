"""Source-free ownership/readiness; all application writes use the neutral port."""

import subprocess
import sys
from datetime import UTC, datetime

import pytest
from gestaltdb.graphdb import Edge, GraphDB, Node
from gestaltdb.versioning import EdgeVersionWrite, NodeVersionWrite

from synirmos.core.models import GraphSettings
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.errors import GraphClosedError, IndexNotReadyError

NOW = datetime(2026, 11, 28, tzinfo=UTC)


def test_backend_import_does_not_load_sources_or_model_frameworks():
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
from synirmos.storage.batches import iter_write_batches
from synirmos.storage.profiles import compose_profiles
from synirmos.storage.repository import repository_profile
assert "synirmos.storage.graph" not in sys.modules
assert repository_profile().labels
"""
    subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, text=True)


def test_explicit_barrier_never_repairs_on_reads_and_indexes_are_not_repository_defaults(
    tmp_path, monkeypatch
):
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "graph")),
        run_id="docs",
        node_indexes=("title",),
        edge_indexes=("weight",),
    ) as store:
        db = store._db
        with db.transaction() as tx:
            node = Node("document:one", labels=("Document",), properties={"title": "Notes"})
            edge = Edge(
                "relation:one",
                "document:one",
                "document:one",
                {"type": "https://example/ref", "weight": 1},
            )
            tx.temporal.commit_versions(
                [
                    NodeVersionWrite.assertion(node, (NOW, None)),
                    EdgeVersionWrite.assertion(edge, (NOW, None)),
                ],
                index_mode="defer",
            )
            tx.put_node(node)
            tx.put_edge(edge)
        stale = store.stale_indexes()
        assert stale
        with monkeypatch.context() as guard:
            guard.setattr(store, "rebuild_deferred", lambda: pytest.fail("hidden read repair"))
            for read in (
                store.check_ready,
                lambda: store.current_node("document:one"),
                lambda: store.node_as_of("document:one", NOW),
                lambda: store.edge_as_of("relation:one", NOW),
                lambda: store.node_history("document:one"),
                lambda: store.edge_history("relation:one"),
                lambda: store.find_nodes("Document", "title", "Notes"),
                lambda: store.neighbors("document:one", "https://example/ref"),
                lambda: store.label_counts(("Document",)),
                lambda: store.edge_counts(("https://example/ref",)),
            ):
                with pytest.raises(IndexNotReadyError):
                    read()
            assert store.stale_indexes() == stale
        store.prepare_reads()
        store.prepare_reads()
        assert store.stale_indexes() == ()
        assert store.find_nodes("Document", "title", "Notes")
        assert store.neighbors("document:one", "https://example/ref") == ["document:one"]
        assert store.edge_as_of("relation:one", NOW)["weight"] == 1
        assert store.node_as_of("document:one", NOW)["title"] == "Notes"
        assert store.node_history("document:one")[0].node.properties["title"] == "Notes"
        assert store.edge_history("relation:one")[0].edge.target == "document:one"
        assert store.edge_counts(("https://example/ref",)) == {"https://example/ref": 1}
        stats = db.index_statistics()
        assert stats["indexed_node_properties"] == ("title",)
        assert stats["indexed_edge_properties"] == ("weight",)
        with pytest.raises(IndexNotReadyError, match="No declared"):
            store.find_nodes("Document", "missing", "Notes")
    store.close()
    assert store.is_closed
    with pytest.raises(GraphClosedError):
        store.current_node("document:one")


def test_missing_declared_indexes_require_explicit_writer_registration(tmp_path):
    with GestaltGraphStore(
        GraphDB.create(tmp_path / "graph", backend="lmdb"),
        run_id="docs",
        node_indexes=("title",),
        edge_indexes=("weight",),
    ) as store:
        with pytest.raises(IndexNotReadyError, match="title.*weight"):
            store.check_ready()
        store.prepare_reads()
        store.check_ready()


@pytest.mark.parametrize("method", ["create", "open"])
def test_failed_startup_closes_owned_handle(tmp_path, monkeypatch, method):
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
        getattr(GestaltGraphStore, method)(settings, run_id="test")
    assert closed == [True]
