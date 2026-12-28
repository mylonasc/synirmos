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


def test_projection_excludes_bookkeeping_and_multichannel_reuses_single_query_embedding(
    graph_store, tmp_path
):
    pytest.importorskip("lancedb")
    release, mapper, unpinned = curated_graph(
        graph_store, OntologyBundleMapper(max_chunk_bytes=512), with_denials=True
    )
    scope = _pin(graph_store, unpinned, mapper.release_id(release.version))
    model = HashModel()
    owner = HybridVectorGraphStore(graph_store, tmp_path, _indexer(model))
    ledger = BudgetLedger(Budgets())
    key = owner.build(scope, ledger).generation_id

    # Ontology bundle/release/class/property records must not bloat projected items.
    with owner.open_candidates(scope, key, ledger=ledger) as candidates:
        assert not any(
            lbl.startswith("Ontology")
            for row in candidates._index.entity_metadata()
            for lbl in row.get("labels", ())
        )
        # Direct entity/relation query seeds cleanly even without chunk matches.
        model.queries.clear()
        res = retrieve_indexed(
            "Acme",
            candidates=candidates,
            ontology=GraphOntologyContextProvider(),
            mode="hybrid",
            seed_kinds=("chunk", "entity", "relation"),
        )
        assert "acme" in res["matched_entity_ids"]
        assert "works" in res["matched_relation_ids"]
        assert ("ada", "onto:works_for", "acme") in [tuple(t) for t in res["traversed"]]
        # Multi-channel hybrid search embeds the query exactly once!
        assert len(model.queries) == 1


def test_indexed_retrieval_bridges_reviewed_same_as_when_inferred(graph_store, tmp_path):
    pytest.importorskip("lancedb")
    from datetime import UTC, datetime

    from synirmos.core.graph import EntityWrite, Properties, Visibility
    from synirmos.core.supports import ReviewedSameAs
    from synirmos.core.temporal import RevisionTiming, ValidInterval
    from synirmos.storage.mappings.equality import EqualityMapper

    release, mapper, unpinned = curated_graph(graph_store)
    t = unpinned.snapshot.point.valid_time
    timing = RevisionTiming(valid=ValidInterval(start=t), observed_at=t, info_horizon=t)
    # Add alias entity "a_vale" and a ReviewedSameAs decision merging it with "ada".
    from synirmos.core.graph import ApprovalStatus, GraphWriteBatch, VersionIntent
    from synirmos.storage.document import document_profile

    alias_vis = Visibility(
        source_instance="documents:test",
        collection_ids=("documents:test:col",),
        approval=ApprovalStatus.APPROVED,
        timing=timing,
    )
    eq_mapper = EqualityMapper(source_instance="documents:test")
    decision = ReviewedSameAs(
        left_id="ada",
        right_id="a_vale",
        decision_id="rev:same-as-1",
        actor_id="reviewer",
        rationale="Verified alias",
        decided_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    eq_write = eq_mapper.project(decision, timing).model_copy(
        update={
            "visibility": alias_vis,
        }
    )
    profile = document_profile().model_copy(
        update={
            "labels": ("Chunk", "Entity", "ReviewedSameAs"),
            "predicates": ("MENTIONS", "onto:works_for"),
        }
    )
    writer = graph_store.writer(profile=profile)
    writer.write(
        GraphWriteBatch(
            context=eq_mapper.context(run_id="t", record_id="alias-and-merge").model_copy(
                update={"profile_fingerprint": profile.fingerprint, "mapping": profile.mapping}
            ),
            entities=(
                EntityWrite(
                    entity_id="a_vale",
                    labels=("Entity",),
                    visibility=alias_vis,
                    properties=Properties({"name": "A. Vale", "class_id": "onto:person"}),
                    evidence_ids=("ev",),
                    intent=VersionIntent(version_key="a_vale"),
                ),
                eq_write,
            ),
        )
    )
    graph_store.prepare_reads()
    scope = _pin(graph_store, unpinned, mapper.release_id(release.version))
    ledger = BudgetLedger(Budgets())

    # Default projection (include_equivalence=False) never consults ReviewedSameAs (#239).
    default_owner = HybridVectorGraphStore(graph_store, tmp_path / "default", _indexer(HashModel()))
    default_key = default_owner.build(scope, ledger).generation_id
    with default_owner.open_candidates(scope, default_key, ledger=ledger) as candidates:
        without_opt_in = retrieve_indexed(
            "A. Vale",
            candidates=candidates,
            ontology=GraphOntologyContextProvider(),
            mode="lexical",
            include_inferred=True,
            seed_kinds=("entity",),
        )
        assert "a_vale" in without_opt_in["entity_ids"]
        assert without_opt_in["inference"]["equivalent_entity_ids"] == []
        assert ("ada", "onto:works_for", "acme") not in [
            tuple(t) for t in without_opt_in["traversed"]
        ]

    # Opt-in equivalence projection + traversal bridges "a_vale" -> "ada" -> works_for -> "acme".
    from dataclasses import replace

    eq_indexer = replace(_indexer(HashModel()), include_equivalence=True)
    owner = HybridVectorGraphStore(graph_store, tmp_path / "equiv", eq_indexer)
    key = owner.build(scope, ledger).generation_id

    with owner.open_candidates(scope, key, ledger=ledger) as candidates:
        direct = retrieve_indexed(
            "A. Vale",
            candidates=candidates,
            ontology=GraphOntologyContextProvider(),
            mode="lexical",
            include_inferred=False,
            include_equivalence=True,
            seed_kinds=("entity",),
        )
        assert "a_vale" in direct["entity_ids"]
        assert ("ada", "onto:works_for", "acme") not in [tuple(t) for t in direct["traversed"]]

        inferred = retrieve_indexed(
            "A. Vale",
            candidates=candidates,
            ontology=GraphOntologyContextProvider(),
            mode="lexical",
            include_inferred=True,
            include_equivalence=True,
            seed_kinds=("entity",),
        )
        assert "a_vale" in inferred["entity_ids"]
        assert "ada" in inferred["inference"]["equivalent_entity_ids"]
        assert ("ada", "onto:works_for", "acme") in [tuple(t) for t in inferred["traversed"]]
        assert inferred["ranked_results"]
        scores = [item["score"] for item in inferred["ranked_results"]]
        assert scores == sorted(scores, reverse=True)


def test_humanized_relation_query_ranks_direct_corroborated_fact_first(graph_store, tmp_path):
    pytest.importorskip("lancedb")
    from synirmos.retrieval.ranking import humanize_term, normalize_channel_score

    assert humanize_term("onto:works_for") == "works for"
    assert humanize_term("https://example.org/onto#ValidatedIn") == "validated in"
    assert 0.0 < normalize_channel_score(3.0, mode="lexical") < 1.0
    assert normalize_channel_score(2.0 / 61.0, mode="hybrid") == pytest.approx(1.0)
    assert normalize_channel_score(0.85, mode="vector") == pytest.approx(0.85)

    release, mapper, unpinned = curated_graph(graph_store)
    scope = _pin(graph_store, unpinned, mapper.release_id(release.version))
    owner = HybridVectorGraphStore(graph_store, tmp_path, _indexer(HashModel()))
    ledger = BudgetLedger(Budgets())
    key = owner.build(scope, ledger).generation_id

    with owner.open_candidates(scope, key, ledger=ledger) as candidates:
        res = retrieve_indexed(
            "ada works for acme",
            candidates=candidates,
            ontology=GraphOntologyContextProvider(),
            mode="lexical",
            include_inferred=True,
        )
        ranked = res["ranked_results"]
        assert ranked
        assert ranked[0]["kind"] == "relation"
        assert ranked[0]["record_id"] == "works"
        assert ranked[0]["hop"] == 0
        assert ranked[0]["corroborated"] is True
        assert ranked[0]["title"] == "ada — works for → acme"
        assert [item["score"] for item in ranked] == sorted(
            (item["score"] for item in ranked), reverse=True
        )
