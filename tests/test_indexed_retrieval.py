import pytest

from synirmos.core.budgets import BudgetLedger
from synirmos.core.models import Budgets
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.retrieval.indexed import IndexedRetrievalError, retrieve_indexed
from synirmos.storage.hybrid import HybridVectorGraphStore
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.mappings.ontology_bundle import OntologyBundleMapper
from synirmos.storage.readers import GestaltReadSessionFactory, GestaltScopedReader
from tests.test_graph_hybrid import HashModel, _indexer
from tests.test_graph_hybrid import graph_store as graph_store_fixture
from tests.test_retrieval_policy import BODY, T2, curated_graph, write

graph_store = graph_store_fixture


def _pin(graph, scope, activation):
    return scope.model_copy(
        update={
            "snapshot": GestaltReadSessionFactory(graph).pin(
                point=scope.snapshot.point,
                graph_profile_fingerprint=scope.snapshot.graph_profile_fingerprint,
                ontology_release=activation,
            )
        }
    )


@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize("bundle", [False, True])
def test_indexed_retrieval_loads_only_selected_ids_and_cites_old_pin(
    graph_store, tmp_path, monkeypatch, flip, bundle
):
    pytest.importorskip("lancedb")
    release, mapper, unpinned = curated_graph(
        graph_store,
        OntologyBundleMapper(max_chunk_bytes=512) if bundle else None,
        with_denials=True,
    )
    old = _pin(graph_store, unpinned, mapper.release_id(release.version))
    owner = HybridVectorGraphStore(graph_store, tmp_path, _indexer(HashModel()))
    ledger = BudgetLedger(Budgets())
    old_key = owner.build(old, ledger).generation_id
    registry = OntologyRegistry(
        classes=release.classes,
        properties=tuple(
            prop.model_copy(update={"contextualizing": False}) for prop in release.properties
        ),
        updated_at=T2,
    )
    updated = registry.release("v2", at=T2, created_by="test", supersedes="v1")
    write(graph_store, updated, mapper)
    new = _pin(graph_store, unpinned, mapper.release_id(updated.version))
    key = owner.build(new, ledger).generation_id if flip else old_key
    scope = new if flip else old

    original = GestaltScopedReader._collect_relationships
    seen = []

    def selected(self, edge_ids, request, entities):
        assert request.query.entity_ids is not None
        assert request.query.relationship_ids is not None
        seen.extend(edge_ids)
        return original(self, edge_ids, request, entities)

    def no_full_scan(self, *args, **kwargs):
        raise AssertionError("indexed retrieval must not run a full-scope winner scan")

    monkeypatch.setattr(GestaltScopedReader, "_collect_relationships", selected)
    monkeypatch.setattr(GestaltScopedReader, "_node_winner_maps", no_full_scan)
    monkeypatch.setattr(GestaltScopedReader, "_edge_winner_map", no_full_scan)
    with owner.open_candidates(scope, key, ledger=ledger) as candidates:
        result = retrieve_indexed(
            "Ada",
            candidates=candidates,
            ontology=GraphOntologyContextProvider(),
            mode="lexical",
            max_fanout=1,
        )
        assert result["chunk_ids"] == ["chunk"] and result["entity_ids"] == ["ada"]
        assert result["status"] == "complete" and not result["gaps"]
        assert result["citations"][0]["quote"].encode() == BODY
        assert result["ontology_release_id"] == scope.snapshot.ontology_release
        assert result["traversed"] == ([] if flip else [("ada", "onto:works_for", "acme")])
        assert ("works" in seen) is not flip
        assert not any(edge.startswith("a:denied:") for edge in seen)
        assert result["metrics"]["candidates"] is None
        assert not retrieve_indexed(
            "Ada",
            candidates=candidates,
            ontology=GraphOntologyContextProvider(),
            metadata_filter=lambda _: False,
        )["chunk_ids"]

        original_search = candidates.search

        def wrong_version(*args, **kwargs):
            from dataclasses import replace

            return tuple(replace(hit, version_id="bad") for hit in original_search(*args, **kwargs))

        monkeypatch.setattr(candidates, "search", wrong_version)
        with pytest.raises(IndexedRetrievalError, match="pinned graph record"):
            retrieve_indexed(
                "Ada",
                candidates=candidates,
                ontology=GraphOntologyContextProvider(),
                mode="lexical",
            )
