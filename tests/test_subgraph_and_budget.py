"""Tests for S5 scoped/paginated subgraph reads and high-hub RetrievalContext budget balancing."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from synirmos import KnowledgeBase, Pipeline, StaleSubgraphCursorError, SubgraphPage
from synirmos.retrieval.context import (
    RetrievedCitation,
    RetrievedEntity,
    RetrievedPassage,
    RetrievedRelation,
    assemble_context,
)

_SCRIPTS_DIR = str(Path(__file__).resolve().parents[1] / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import stress_scale  # noqa: E402


def test_subgraph_document_metadata_neighborhood_and_query_scoping(tmp_path):
    """Verify all 4 subgraph scope modes + JSON contract + honest truncation markers."""
    ontology = stress_scale._architecture_ontology()
    pipeline = Pipeline(extractor=stress_scale._architecture_extractor, context="none")

    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology) as kb:
        r1 = kb.ingest_text(
            "ApolloGateway depends on SharedAuth and ApolloGateway depends on BillingDB.",
            key="apollo-doc",
            metadata={"project": "Apollo"},
            pipeline=pipeline,
        )
        kb.ingest_text(
            "HermesCollector depends on SharedAuth and HermesCollector depends on MetricsDB.",
            key="hermes-doc",
            metadata={"project": "Hermes"},
            pipeline=pipeline,
        )

        # 1) Document / revision scoped subgraph with covering structure + evidence.
        by_doc = kb.subgraph(document_id=r1.document.document_id, include_structure=True)
        assert isinstance(by_doc, SubgraphPage)
        doc_names = {n.name for n in by_doc.nodes}
        assert {"ApolloGateway", "SharedAuth", "BillingDB"}.issubset(doc_names)
        assert "HermesCollector" not in doc_names
        assert any(sn["kind"] == "Document" for sn in by_doc.structure_nodes)
        assert len(by_doc.evidence) >= 1

        by_rev = kb.subgraph(revision_id=r1.document.revision_id)
        assert {n.id for n in by_rev.nodes} == {n.id for n in by_doc.nodes}

        # 2) Metadata + entity_type subclass filtering (Component includes Service).
        apollo_only = kb.subgraph(filters={"project": "Apollo"}, entity_types=["Component"])
        apollo_names = {n.name for n in apollo_only.nodes}
        assert "ApolloGateway" in apollo_names
        assert "HermesCollector" not in apollo_names
        payload = apollo_only.to_dict()
        assert "nodes" in payload and "edges" in payload and "page" in payload
        assert payload["page"]["scope"]["entity_types"] == ["Component"]

        # 3) Bounded ego-neighborhood with fanout truncation marker.
        hub_id = next(n.id for n in by_doc.nodes if n.name == "SharedAuth")
        ego = kb.subgraph(seed_entity_ids=[hub_id], hops=1, fanout=1)
        assert ego.truncated is True
        assert "hop-fanout-limit" in ego.truncation_reasons
        assert ego.returned_edges == 1
        assert any(n.id == hub_id and n.is_seed for n in ego.nodes)

        # 4) Retrieval-seeded subgraph.
        seeded = kb.subgraph(
            query="HermesCollector",
            query_mode="graph",
            filters={"project": "Hermes"},
            hops=1,
        )
        assert any(n.name == "HermesCollector" and n.is_seed for n in seeded.nodes)
        assert "ApolloGateway" not in {n.name for n in seeded.nodes}


def test_subgraph_pagination_determinism_and_stale_cursor_rejection(tmp_path):
    """Pagination walks disjoint slices deterministically and fails closed on stale/mismatched cursors."""
    ontology = stress_scale._architecture_ontology()
    pipeline = Pipeline(extractor=stress_scale._architecture_extractor, context="none")

    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology) as kb:
        for i in range(6):
            kb.ingest_text(
                f"NodeSvc{i} depends on SharedAuth for auth.",
                key=f"doc-{i}",
                metadata={"project": "Apollo"},
                pipeline=pipeline,
            )

        collected: list[str] = []
        cursor = None
        pages = 0
        while True:
            page = kb.subgraph(limit=2, max_edges=1, cursor=cursor)
            pages += 1
            collected.extend(n.id for n in page.nodes)
            if page.next_cursor is not None:
                assert page.truncated is True
                assert "node-page-limit" in page.truncation_reasons
            cursor = page.next_cursor
            if cursor is None:
                total = page.total_matched_nodes
                break

        assert pages >= 3
        assert len(collected) == total
        assert len(set(collected)) == total

        # Mismatched query parameters with an existing cursor fail closed.
        p1 = kb.subgraph(limit=2)
        assert p1.next_cursor is not None
        with pytest.raises(StaleSubgraphCursorError, match="does not match"):
            kb.subgraph(limit=3, cursor=p1.next_cursor)

        # Malformed cursor fails closed.
        with pytest.raises(StaleSubgraphCursorError, match="Malformed"):
            kb.subgraph(limit=2, cursor="!!!not-base64!!!")

        # Mutating the KB advances commit_horizon -> prior cursor fails closed as stale.
        kb.ingest_text(
            "FreshSvc depends on SharedAuth for tokens.",
            key="doc-fresh",
            metadata={"project": "Apollo"},
            pipeline=pipeline,
        )
        with pytest.raises(StaleSubgraphCursorError, match="stale"):
            kb.subgraph(limit=2, cursor=p1.next_cursor)


def test_subgraph_historical_as_of_never_falls_back_to_current(tmp_path):
    """Historical as_of subgraph queries read from an authenticated temporal view only."""
    ontology = stress_scale._architecture_ontology()
    pipeline = Pipeline(extractor=stress_scale._architecture_extractor, context="none")
    t1 = datetime.now(UTC) - timedelta(hours=2)
    t2 = datetime.now(UTC) - timedelta(hours=1)

    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology) as kb:
        kb.ingest_text(
            "EarlyGateway depends on EarlyAuth for login.",
            key="early-doc",
            valid_from=t1,
            metadata={"project": "Apollo"},
            pipeline=pipeline,
        )
        kb.ingest_text(
            "LateGateway depends on LateAuth for login.",
            key="late-doc",
            valid_from=t2,
            metadata={"project": "Apollo"},
            pipeline=pipeline,
        )
        # Note: kb.ingest_text sets info_horizon=now, so test historical before now vs current:
        # At a valid_time before t1, neither document is valid yet!
        before_all = kb.subgraph(valid_time=t1 - timedelta(minutes=10))
        assert before_all.returned_nodes == 0
        assert before_all.scope_summary["historical"] is True

        # At valid_time between t1 and t2, EarlyGateway is valid and LateGateway is NOT!
        mid = kb.subgraph(valid_time=t1 + timedelta(minutes=10), info_horizon=datetime.now(UTC))
        mid_names = {n.name for n in mid.nodes}
        assert "EarlyGateway" in mid_names
        assert "LateGateway" not in mid_names

        # Validation guards.
        with pytest.raises(ValueError, match="limit"):
            kb.subgraph(limit=0)
        with pytest.raises(ValueError, match="max_edges"):
            kb.subgraph(max_edges=0)
        with pytest.raises(ValueError, match="hops"):
            kb.subgraph(hops=5)
        with pytest.raises(ValueError, match="fanout"):
            kb.subgraph(fanout=0)


def test_high_hub_retrieval_budget_preserves_passages_and_spillover():
    """Dense hub relations cannot starve grounding passages when max_tokens is tight."""
    hub = RetrievedEntity("hub", ("Character",), "Holmes", 1.0, "seed", "proposed", ("ev:0",), {})
    entities = [hub]
    relations = []
    citations = {
        "ev:0": RetrievedCitation(
            "ev:0", "v0", "Holmes investigated the Baskerville case.", "p:0", None, "book", "native"
        )
    }
    for i in range(1, 25):
        eid = f"n:{i}"
        cid = f"ev:{i}"
        entities.append(
            RetrievedEntity(
                eid, ("Character",), f"Witness{i}", 0.8, "hop-1", "proposed", (cid,), {}
            )
        )
        relations.append(
            RetrievedRelation(
                f"r:{i}",
                "hub",
                "ASSOCIATED_WITH",
                eid,
                0.7,
                1,
                "hop-1",
                "proposed",
                (cid,),
                {},
            )
        )
        citations[cid] = RetrievedCitation(
            cid,
            f"v{i}",
            f"Holmes spoke with Witness{i} near Baskerville Hall about the hound.",
            f"p:{i}",
            None,
            "book",
            "native",
        )

    passages = [
        RetrievedPassage(
            f"chk:{i}",
            f"Passage {i}: Sherlock Holmes and Dr. Watson examined the footprints on the moor. "
            * 3,
            "hub",
            0.9 - i * 0.05,
            "lexical hit",
            "proposed",
            f"doc:ch{i}",
            ("ev:0",),
            {},
        )
        for i in range(1, 5)
    ]

    # Balanced default (passage_budget_ratio=0.35): preserves BOTH relations AND grounding passages!
    balanced = assemble_context(
        query="Holmes",
        mode="hybrid",
        valid_time="2026-01-01T00:00:00+00:00",
        info_horizon="2026-01-01T00:00:00+00:00",
        passages=passages,
        entities=entities,
        relations=relations,
        inferences=[],
        citations_by_id=citations,
        uncited_record_ids=set(),
        max_tokens=700,
        metadata_scans=25,
        hydrated_records=30,
        embed_calls=1,
    )
    assert len(balanced.passages) >= 2
    assert len(balanced.relations) >= 5
    assert balanced.diagnostics.estimated_tokens <= 700
    assert balanced.diagnostics.truncated is True

    # Explicit ratio=0.0 reproduces greedy relation-first allocation (starves passages).
    greedy = assemble_context(
        query="Holmes",
        mode="hybrid",
        valid_time="2026-01-01T00:00:00+00:00",
        info_horizon="2026-01-01T00:00:00+00:00",
        passages=passages,
        entities=entities,
        relations=relations,
        inferences=[],
        citations_by_id=citations,
        uncited_record_ids=set(),
        max_tokens=700,
        metadata_scans=25,
        hydrated_records=30,
        embed_calls=1,
        passage_budget_ratio=0.0,
    )
    assert len(greedy.passages) == 0
    assert len(greedy.relations) > len(balanced.relations)

    with pytest.raises(ValueError, match="passage_budget_ratio"):
        assemble_context(
            query="Holmes",
            mode="hybrid",
            valid_time="2026-01-01T00:00:00+00:00",
            info_horizon="2026-01-01T00:00:00+00:00",
            passages=passages,
            entities=entities,
            relations=relations,
            inferences=[],
            citations_by_id=citations,
            uncited_record_ids=set(),
            max_tokens=700,
            metadata_scans=0,
            hydrated_records=0,
            embed_calls=0,
            passage_budget_ratio=0.95,
        )


def test_stress_subgraph_read_smoke(tmp_path):
    """End-to-end S5 stress harness verifies subgraph latency, pagination, and hub retrieval."""
    outcome = stress_scale.run_subgraph_read("smoke", tmp_path / "subgraph-smoke")
    assert outcome.ok, outcome
    assert outcome.checks["doc_subgraph_scoped"] is True
    assert outcome.checks["metadata_pagination_complete"] is True
    assert outcome.checks["ego_hub_bounded_and_honest"] is True
    assert outcome.checks["query_seeded_subgraph_ok"] is True
    assert outcome.checks["hub_retrieve_preserves_passages_and_relations"] is True


def test_subgraph_document_scope_walks_docling_sections_and_hides_table_figure_nodes(tmp_path):
    """Docling PDFs anchor Sections/Tables/Figures via HAS_SECTION/HAS_TABLE/HAS_FIGURE;
    kb.subgraph(document_id=...) must return domain entities extracted from those sections
    while keeping Table and Figure structural containers out of domain nodes."""
    from datetime import UTC, datetime

    from synirmos import KnowledgeBase, Pipeline
    from synirmos.enrichment import Enricher

    ontology = stress_scale._architecture_ontology()
    out = Enricher("simple:pdf", "rev:pdf-1")
    doc = out.entity("Document", key="document:pdf-123", evidence="docling:root")
    sec = out.entity("Section", key="document:pdf-123:sec:0", evidence="docling:sec:0")
    tbl = out.entity("Table", key="document:pdf-123:tbl:0", evidence="docling:tbl:0")
    fig = out.entity("Figure", key="document:pdf-123:fig:0", evidence="docling:fig:0")
    out.relate(doc, "HAS_SECTION", sec, evidence="docling:sec:0")
    out.relate(doc, "HAS_TABLE", tbl, evidence="docling:tbl:0")
    out.relate(doc, "HAS_FIGURE", fig, evidence="docling:fig:0")
    out.native_passage(
        "TitansMemory depends on AttentionCore for test-time memorization.",
        owner=sec,
        locator="docling:#/texts/1",
    )
    batch = out.finish()

    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology) as kb:
        kb.ingest(
            batch,
            observed_at=datetime.now(UTC),
            pipeline=Pipeline(extractor=stress_scale._architecture_extractor, context="none"),
        )
        all_page = kb.subgraph(include_structure=True)
        labels = {lbl for n in all_page.nodes for lbl in n.labels}
        assert "Table" not in labels and "Figure" not in labels
        assert {n.name for n in all_page.nodes} == {"TitansMemory", "AttentionCore"}
        # Default (all-documents) view must also include Docling structure + passage text
        assert any(
            s.get("kind") == "Section"
            and "TitansMemory depends on AttentionCore" in str(s.get("text") or "")
            for s in all_page.structure_nodes
        )

        doc_page = kb.subgraph(document_id="document:pdf-123", include_structure=True)
        assert {n.name for n in doc_page.nodes} == {"TitansMemory", "AttentionCore"}
        assert doc_page.returned_edges == 1
        struct_kinds = {s["kind"] for s in doc_page.structure_nodes}
        assert {"Document", "Section", "Table", "Figure", "Chunk"} <= struct_kinds
        assert any(rel == "HAS_SECTION" for _, rel, _ in doc_page.structure_edges)
        assert len(doc_page.structure_mentions) >= 2

        # Structure-only document (0 domain entities) still returns structural nodes when requested.
        out2 = Enricher("simple:pdf", "rev:pdf-struct-only")
        doc2 = out2.entity("Document", key="document:pdf-struct-only", evidence="docling:root")
        sec2 = out2.entity("Section", key="document:pdf-struct-only:sec:0", evidence="docling:sec")
        out2.relate(doc2, "HAS_SECTION", sec2, evidence="docling:sec")
        out2.native_passage("Unmatched prose with no domain facts.", owner=sec2, locator="p:0")
        kb.ingest(out2.finish(), observed_at=datetime.now(UTC))
        struct_only = kb.subgraph(document_id="document:pdf-struct-only", include_structure=True)
        assert struct_only.returned_nodes == 0
        assert {s["kind"] for s in struct_only.structure_nodes} >= {"Document", "Section", "Chunk"}
