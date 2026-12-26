"""S4 tests: unified lexical/vector/hybrid/graph retrieval, pins, and bounded agent context."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from synirmos import KnowledgeBase, Ontology, Pipeline, RetrievalContext
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.parsing.enrichment import Enricher
from synirmos.parsing.python import enrich_python
from synirmos.retrieval.context import (
    RetrievedCitation,
    RetrievedEntity,
    RetrievedPassage,
    RetrievedRelation,
    assemble_context,
    estimate_tokens,
)
from synirmos.retrieval.indexed import IndexedRetrievalError
from synirmos.sources.text_document import capture_text
from synirmos.storage.hybrid import ScopedGraphCandidates, StaleIndexError

T1 = datetime(2025, 1, 10, tzinfo=UTC)
T2 = datetime(2025, 6, 15, tzinfo=UTC)
T3 = datetime(2025, 9, 20, tzinfo=UTC)


class CountingEmbeddings:
    """Wrapper counting document and query embedding invocations."""

    provider = "test.counting"
    model = "counting-hash"
    model_revision = "1"

    def __init__(self, *, dimension: int = 32, salt: str = "a") -> None:
        self.dimension = dimension
        self.salt = salt
        self._inner = HashEmbeddings(dimension=dimension)
        self.doc_calls = 0
        self.query_calls = 0

    def embed_documents(self, texts: list[str], /) -> list[list[float]]:
        self.doc_calls += 1
        return self._inner.embed_documents([f"{self.salt}:{t}" for t in texts])

    def embed_query(self, text: str, /) -> list[float]:
        self.query_calls += 1
        return self._inner.embed_query(f"{self.salt}:{text}")


def _service_ontology() -> Ontology:
    return Ontology.compose(
        Ontology.structural(),
        Ontology.from_dict(
            {
                "entities": ["Service", "Protocol"],
                "relations": {
                    "DEPENDS_ON": {"domain": "Service", "range": "Service"},
                    "USES_PROTOCOL": {"domain": "Service", "range": "Protocol"},
                },
            }
        ),
    )


def _service_extractor(passage, schema, context=None):
    text = passage.text
    entities = []
    relations = []
    if "Gateway" in text and "Keycloak" in text:
        entities.extend(
            [
                {"key": "svc:gateway", "name": "Gateway", "label": "Service", "quote": "Gateway"},
                {
                    "key": "svc:keycloak",
                    "name": "Keycloak",
                    "label": "Service",
                    "quote": "Keycloak",
                },
            ]
        )
        relations.append(
            {
                "subject": "svc:gateway",
                "predicate": "DEPENDS_ON",
                "object": "svc:keycloak",
                "quote": "Gateway depends on Keycloak",
            }
        )
    if "Keycloak" in text and "OIDC" in text:
        if not any(e["key"] == "svc:keycloak" for e in entities):
            entities.append(
                {
                    "key": "svc:keycloak",
                    "name": "Keycloak",
                    "label": "Service",
                    "quote": "Keycloak",
                }
            )
        entities.append({"key": "proto:oidc", "name": "OIDC", "label": "Protocol", "quote": "OIDC"})
        relations.append(
            {
                "subject": "svc:keycloak",
                "predicate": "USES_PROTOCOL",
                "object": "proto:oidc",
                "quote": "Keycloak validates OIDC",
            }
        )
    return {"entities": entities, "relations": relations}


def _seed_workspace(root: Path, embedder: CountingEmbeddings) -> None:
    doc = capture_text(
        'class Gateway:\n    """Gateway depends on Keycloak. Keycloak validates OIDC tokens."""\n',
        document=TextDocument(key=SourceKey(source_instance="repo:apollo", native_key="src/gw.py")),
        timing=RevisionTiming(valid=ValidInterval(start=T1), observed_at=T1, info_horizon=T1),
    )
    with KnowledgeBase.open(root, ontology=_service_ontology(), embeddings=embedder) as kb:
        kb.ingest(
            doc,
            parser=enrich_python,
            pipeline=Pipeline(extractor=_service_extractor, context="structural"),
        )
        kb.sync_index()


def test_open_never_embeds_and_all_four_modes_share_context_assembly(tmp_path):
    embedder = CountingEmbeddings(dimension=32)
    root = tmp_path / "kb"
    with KnowledgeBase.open(root, ontology=_service_ontology(), embeddings=embedder) as kb:
        assert embedder.doc_calls == 0
        assert embedder.query_calls == 0
        # Empty workspace graph mode returns empty cleanly.
        empty = kb.retrieve("nonexistent", mode="graph")
        assert isinstance(empty, RetrievalContext)
        assert empty.status == "empty"
        assert empty.diagnostics.embed_calls == 0

    _seed_workspace(root, embedder)
    embedder.query_calls = 0

    with KnowledgeBase.open(root, ontology=_service_ontology(), embeddings=embedder) as kb:
        # 1. Hybrid mode: reuses ONE query embedding across chunk, entity, and relation channels.
        hybrid = kb.retrieve("Gateway Keycloak", mode="hybrid", top_k=3, hops=1)
        assert hybrid.status == "complete"
        assert hybrid.mode == "hybrid"
        assert embedder.query_calls == 1
        assert hybrid.diagnostics.embed_calls == 1
        assert hybrid.diagnostics.generation_id is not None
        assert hybrid.passages
        assert any(e.name == "Gateway" for e in hybrid.entities)
        assert any(r.predicate == "DEPENDS_ON" for r in hybrid.relations)
        assert hybrid.citations
        assert all(p.status == "proposed" for p in hybrid.passages)

        # Deterministic output across repeated queries.
        hybrid_repeat = kb.retrieve("Gateway Keycloak", mode="hybrid", top_k=3, hops=1)
        assert hybrid_repeat.to_dict()["entities"] == hybrid.to_dict()["entities"]
        assert hybrid_repeat.to_dict()["relations"] == hybrid.to_dict()["relations"]
        assert hybrid_repeat.to_dict()["passages"] == hybrid.to_dict()["passages"]

        # 2. Vector mode: 1 embedding call, cosine score provenance.
        before = embedder.query_calls
        vec = kb.retrieve("Gateway Keycloak", mode="vector", top_k=3, hops=0)
        assert embedder.query_calls == before + 1
        assert vec.diagnostics.embed_calls == 1
        assert any("cosine #" in e.why for e in vec.entities)

        # 3. Lexical (BM25) mode: 0 embedding calls, bm25 score provenance.
        before = embedder.query_calls
        lex = kb.retrieve("Gateway Keycloak", mode="lexical", top_k=3, hops=0)
        assert embedder.query_calls == before
        assert lex.diagnostics.embed_calls == 0
        assert any("bm25 #" in p.why for p in lex.passages)

        # 4. Graph mode: 0 embedding calls, works via labels, predicates, entity_ids, relationship_ids.
        by_label = kb.retrieve(mode="graph", labels=("Service",), hops=1)
        assert by_label.diagnostics.embed_calls == 0
        assert by_label.diagnostics.generation_id is None
        assert any(e.name == "Gateway" for e in by_label.entities)
        assert any(r.predicate == "DEPENDS_ON" for r in by_label.relations)

        gw_id = next(
            e.id for e in by_label.entities if e.name == "Gateway" and "Service" in e.labels
        )
        dep_id = next(r.id for r in by_label.relations if r.predicate == "DEPENDS_ON")

        direct_ent = kb.retrieve(mode="graph", entity_ids=(gw_id,), hops=0)
        assert direct_ent.diagnostics.metadata_scans == 0
        assert [e.id for e in direct_ent.entities] == [gw_id]
        assert direct_ent.relations == ()

        direct_rel = kb.retrieve(mode="graph", relationship_ids=(dep_id,), hops=0)
        assert direct_rel.diagnostics.hydrated_records == 3
        assert [r.id for r in direct_rel.relations] == [dep_id]
        assert len(direct_rel.entities) == 2

        by_pred = kb.retrieve(mode="graph", predicates=("USES_PROTOCOL",), hops=0)
        assert any(r.predicate == "USES_PROTOCOL" for r in by_pred.relations)

        # JSON & Markdown renderers
        parsed_json = json.loads(hybrid.to_json(indent=2))
        assert parsed_json["mode"] == "hybrid"
        assert parsed_json["citations"]
        md = hybrid.to_markdown()
        assert "# Context (hybrid, status: complete)" in md
        assert "## Relations" in md
        assert "## Passages" in md
        assert "## Citations" in md
        assert "[1]" in md

    # Reopen WITHOUT embeddings: lexical BM25 and graph modes still work with 0 embed calls!
    with KnowledgeBase.open(root, ontology=_service_ontology()) as kb_no_embed:
        lex_no_embed = kb_no_embed.retrieve("Keycloak OIDC", mode="lexical", top_k=2, hops=0)
        assert lex_no_embed.status == "complete"
        assert lex_no_embed.diagnostics.embed_calls == 0
        graph_no_embed = kb_no_embed.retrieve("Keycloak", mode="graph", hops=1)
        assert graph_no_embed.status == "complete"
        assert graph_no_embed.diagnostics.embed_calls == 0


def test_seed_kinds_hops_fanout_and_no_full_hydration(tmp_path):
    embedder = CountingEmbeddings(dimension=32)
    root = tmp_path / "kb"

    def parse_catalog(count: int, out: Enricher) -> None:
        svc_a = out.entity(
            "Service", key="svc:alpha", evidence="alpha", metadata={"name": "AlphaGateway"}
        )
        svc_b = out.entity(
            "Service", key="svc:beta", evidence="beta", metadata={"name": "BetaAuth"}
        )
        svc_c = out.entity(
            "Service", key="svc:gamma", evidence="gamma", metadata={"name": "GammaVault"}
        )
        out.relate(svc_a, "DEPENDS_ON", svc_b, evidence="a->b")
        out.relate(svc_b, "DEPENDS_ON", svc_c, evidence="b->c")
        out.native_passage(
            "AlphaGateway calls BetaAuth for tokens.", owner=svc_a, locator="doc:alpha"
        )
        for idx in range(count):
            decoy = out.entity(
                "Service",
                key=f"svc:decoy-{idx:02d}",
                evidence=f"decoy:{idx}",
                metadata={"name": f"DecoyService{idx:02d}"},
            )
            out.native_passage(
                f"Unrelated catalog entry number {idx:02d}.",
                owner=decoy,
                locator=f"doc:decoy-{idx:02d}",
            )

    with KnowledgeBase.open(root, embeddings=embedder) as kb:
        kb.ingest(
            24,
            parser=parse_catalog,
            source_instance="catalog:main",
            revision_id="rev:1",
            observed_at=T1,
        )
        kb.sync_index()

        # Entity-only, hops=0: hydrates only top_k=1 entity, NEVER full 27+ entity graph!
        ent_only = kb.retrieve(
            "AlphaGateway",
            mode="lexical",
            seed_kinds=("entity",),
            top_k=1,
            hops=0,
        )
        assert ent_only.passages == ()
        assert ent_only.relations == ()
        assert len(ent_only.entities) == 1
        assert ent_only.entities[0].name == "AlphaGateway"
        assert ent_only.diagnostics.hydrated_records == 1
        assert ent_only.diagnostics.metadata_scans == 0

        # Chunk-only, hops=0: retrieves passage + passage owner, no relations.
        chunk_only = kb.retrieve(
            "AlphaGateway tokens",
            mode="lexical",
            seed_kinds=("chunk",),
            top_k=1,
            hops=0,
        )
        assert len(chunk_only.passages) == 1
        assert chunk_only.relations == ()
        assert any(e.name == "AlphaGateway" for e in chunk_only.entities)
        # Native passage has honest span=None and native locator.
        assert any(c.span is None and c.locator == "doc:alpha" for c in chunk_only.citations)

        # Relation-only, hops=0: retrieves matching relation + its two endpoints.
        rel_only = kb.retrieve(
            "AlphaGateway depends on BetaAuth",
            mode="lexical",
            seed_kinds=("relation",),
            top_k=1,
            hops=0,
        )
        assert rel_only.passages == ()
        assert len(rel_only.relations) == 1
        assert rel_only.relations[0].hop == 0
        assert {e.name for e in rel_only.entities} == {"AlphaGateway", "BetaAuth"}
        assert rel_only.diagnostics.metadata_scans == 0
        assert rel_only.diagnostics.hydrated_records <= 3

        # Hops=1 vs hops=2 expansion from AlphaGateway
        hop1 = kb.retrieve("AlphaGateway", mode="lexical", seed_kinds=("entity",), top_k=1, hops=1)
        assert {e.name for e in hop1.entities} == {"AlphaGateway", "BetaAuth"}
        assert hop1.diagnostics.metadata_scans > 0
        assert hop1.diagnostics.hydrated_records < 10

        hop2 = kb.retrieve("AlphaGateway", mode="lexical", seed_kinds=("entity",), top_k=1, hops=2)
        assert {e.name for e in hop2.entities} == {"AlphaGateway", "BetaAuth", "GammaVault"}

        # Fanout bound check (BetaAuth has 2 incident edges; fanout=1 limits each direction)
        bounded = kb.retrieve(
            "BetaAuth",
            mode="hybrid",
            seed_kinds=("entity",),
            top_k=1,
            hops=1,
            fanout=1,
            candidate_k=2,
        )
        assert bounded.status == "complete"
        assert bounded.diagnostics.embed_calls == 1


def test_same_pin_historical_context_and_no_current_fallback(tmp_path):
    embedder = CountingEmbeddings(dimension=32)
    root = tmp_path / "kb"

    def parse_item(payload: tuple[str, str], out: Enricher) -> None:
        key, text = payload
        node = out.entity("Service", key=key, evidence=f"ev:{key}", metadata={"name": key})
        out.native_passage(text, owner=node, locator=f"note:{key}")

    with KnowledgeBase.open(root, embeddings=embedder) as kb:
        # T1 fact
        kb.ingest(
            ("LegacyAuth", "LegacyAuth uses Basic credentials."),
            parser=parse_item,
            source_instance="notes",
            revision_id="rev:1",
            observed_at=T1,
        )
        # T2 fact (later)
        kb.ingest(
            ("ModernAuth", "ModernAuth uses OIDC federation."),
            parser=parse_item,
            source_instance="notes",
            revision_id="rev:2",
            observed_at=T2,
        )
        # Sync current index ONLY (does NOT build T1 historical index).
        current_gen = kb.sync_index()

        # Combining as_of with valid_time/info_horizon is rejected.
        with pytest.raises(ValueError, match="either as_of"):
            kb.retrieve("Auth", mode="graph", as_of=T1, valid_time=T1)

        # Missing historical index fails closed — NEVER falls back to current index!
        with pytest.raises(StaleIndexError, match="historical view"):
            kb.retrieve("LegacyAuth", mode="hybrid", as_of=T1)

        # Graph mode at as_of=T1 sees LegacyAuth, hides ModernAuth (future).
        hist_graph = kb.retrieve("Auth", mode="graph", as_of=T1)
        assert {e.name for e in hist_graph.entities} == {"LegacyAuth"}
        assert hist_graph.diagnostics.valid_time == T1.isoformat()
        assert hist_graph.diagnostics.info_horizon == T1.isoformat()

        # Separate valid_time and info_horizon: valid at T2, known at T1 -> ModernAuth not yet known!
        bitemporal = kb.retrieve("ModernAuth", mode="graph", valid_time=T2, info_horizon=T1)
        assert bitemporal.status == "empty"
        assert bitemporal.diagnostics.valid_time == T2.isoformat()
        assert bitemporal.diagnostics.info_horizon == T1.isoformat()

        # Explicitly build historical index at T1: distinct generation, hides T2 future evidence!
        hist_gen = kb.sync_index(as_of=T1)
        assert hist_gen != current_gen
        hist_hybrid = kb.retrieve("ModernAuth LegacyAuth", mode="hybrid", as_of=T1, top_k=5)
        assert hist_hybrid.diagnostics.generation_id == hist_gen
        assert {e.name for e in hist_hybrid.entities} == {"LegacyAuth"}
        assert not any("ModernAuth" in p.text for p in hist_hybrid.passages)

        # Current view still sees both!
        curr_hybrid = kb.retrieve("ModernAuth LegacyAuth", mode="hybrid", top_k=5)
        assert curr_hybrid.diagnostics.generation_id == current_gen
        assert {"LegacyAuth", "ModernAuth"}.issubset({e.name for e in curr_hybrid.entities})


def test_fail_closed_missing_embedder_stale_writes_changed_ontology_and_embedder(tmp_path):
    root = tmp_path / "kb"
    onto_a = Ontology.from_dict({"entities": ["Service"]})
    onto_b = Ontology.from_dict({"entities": ["Service", "Database"]})
    emb_a = CountingEmbeddings(dimension=32, salt="a")
    emb_b = CountingEmbeddings(dimension=32, salt="b")

    # Without embeddings: sync_index, vector, hybrid fail closed; lexical fails closed (no index).
    with KnowledgeBase.open(root, ontology=onto_a) as kb:
        kb.ingest_text("Gateway routes API traffic.", key="note-1")
        with pytest.raises(ValueError, match="embeddings"):
            kb.sync_index()
        with pytest.raises(ValueError, match="embeddings"):
            kb.retrieve("Gateway", mode="hybrid")
        with pytest.raises(ValueError, match="embeddings"):
            kb.retrieve("Gateway", mode="vector")
        with pytest.raises(StaleIndexError, match="sync_index"):
            kb.retrieve("Gateway", mode="lexical")

    # Build index with onto_a + emb_a, then mutate workspace -> index becomes stale!
    with KnowledgeBase.open(root, ontology=onto_a, embeddings=emb_a) as kb:
        kb.sync_index()
        assert kb.retrieve("Gateway", mode="hybrid").status == "complete"
        kb.ingest_text("Keycloak issues JWT tokens.", key="note-2")
        for mode in ("lexical", "vector", "hybrid"):
            with pytest.raises(StaleIndexError, match="Workspace changed"):
                kb.retrieve("Gateway", mode=mode)
        kb.sync_index()
        assert kb.retrieve("Keycloak", mode="hybrid").status == "complete"

    # Reopen with changed ontology -> fails closed until re-synced.
    with KnowledgeBase.open(root, ontology=onto_b, embeddings=emb_a) as kb:
        with pytest.raises(StaleIndexError, match="Ontology changed"):
            kb.retrieve("Keycloak", mode="hybrid")

    # Reopen with changed embedder -> fails closed until re-synced.
    with KnowledgeBase.open(root, ontology=onto_a, embeddings=emb_b) as kb:
        with pytest.raises(StaleIndexError, match="Embedding model"):
            kb.retrieve("Keycloak", mode="hybrid")


def test_deduplicated_supports_budget_truncation_and_session_closure(tmp_path, monkeypatch):
    embedder = CountingEmbeddings(dimension=32)
    root = tmp_path / "kb"

    def parse_fact(tag: str, out: Enricher) -> None:
        a = out.entity("Service", key="svc:a", evidence=f"ev-a-{tag}", metadata={"name": "Alpha"})
        b = out.entity("Service", key="svc:b", evidence=f"ev-b-{tag}", metadata={"name": "Beta"})
        out.relate(a, "DEPENDS_ON", b, evidence=f"ev-rel-{tag}")
        out.native_passage(f"Alpha depends on Beta ({tag}).", owner=a, locator=f"src:{tag}")

    with KnowledgeBase.open(root, embeddings=embedder) as kb:
        # Two distinct observations supporting the same fact -> both supports survive!
        kb.ingest("obs1", parser=parse_fact, source_instance="s", revision_id="r1", observed_at=T1)
        kb.ingest("obs2", parser=parse_fact, source_instance="s", revision_id="r2", observed_at=T2)
        kb.sync_index()

        full = kb.retrieve("Alpha Beta", mode="hybrid", top_k=5, hops=1)
        assert full.status == "complete"
        rel = next(r for r in full.relations if r.predicate == "DEPENDS_ON")
        # Distinct supports retained on the merged relation!
        assert len(rel.citation_ids) == 2
        # Citations list has no duplicate evidence_ids.
        cite_ids = [c.evidence_id for c in full.citations]
        assert len(cite_ids) == len(set(cite_ids))

        # Tight token budget -> truncated, status=partial, no dangling relations!
        tight = kb.retrieve("Alpha Beta", mode="hybrid", top_k=5, hops=1, max_tokens=10)
        assert tight.status == "partial"
        assert tight.diagnostics.truncated is True
        assert tight.diagnostics.token_budget == 10
        assert tight.diagnostics.estimated_tokens <= 10
        entity_ids = {e.id for e in tight.entities}
        for r in tight.relations:
            assert r.source_id in entity_ids and r.target_id in entity_ids
        assert "## Diagnostics" in tight.to_markdown()

        # Borrowed session closes cleanly on exceptions (e.g. version mismatch).
        closed_sessions: list[ScopedGraphCandidates] = []
        orig_close = ScopedGraphCandidates.close

        def spy_close(self):
            closed_sessions.append(self)
            orig_close(self)

        def bad_search(self, *args, **kwargs):
            hits = orig_search(self, *args, **kwargs)
            return tuple(
                type(h)(
                    h.reference,
                    h.kind,
                    h.record_id,
                    "tampered-version-id",
                    h.score,
                    h.lexical_rank,
                    h.vector_rank,
                    h.source_id,
                    h.target_id,
                    h.predicate_id,
                )
                for h in hits
            )

        orig_search = ScopedGraphCandidates.search
        monkeypatch.setattr(ScopedGraphCandidates, "close", spy_close)
        monkeypatch.setattr(ScopedGraphCandidates, "search", bad_search)
        with pytest.raises(IndexedRetrievalError, match="differs from the pinned graph record"):
            kb.retrieve("Alpha", mode="lexical", seed_kinds=("entity",), top_k=1, hops=0)
        assert len(closed_sessions) == 1
        assert closed_sessions[0]._closed is True


def test_assemble_context_prioritizes_cited_statements_over_dangling_and_uncited():
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2

    cite = RetrievedCitation(
        evidence_id="ev:1",
        version_id="v1",
        quote="Alpha depends on Beta",
        locator="doc:1",
        span=None,
        source_instance="local:test",
        text_origin="native-locator",
    )
    e1 = RetrievedEntity("e1", ("Service",), "Alpha", 0.9, "hit", "proposed", ("ev:1",), {})
    e2 = RetrievedEntity("e2", ("Service",), "Beta", 0.8, "hit", "proposed", ("ev:1",), {})
    e3 = RetrievedEntity("e3", ("Service",), "UncitedNode", 0.99, "hit", "proposed", (), {})
    rel_complete = RetrievedRelation(
        "r1", "e1", "DEPENDS_ON", "e2", 0.9, 0, "hit", "proposed", ("ev:1",), {}
    )
    rel_dangling = RetrievedRelation(
        "r2", "e1", "DEPENDS_ON", "missing", 1.0, 0, "hit", "proposed", ("ev:1",), {}
    )
    passage = RetrievedPassage(
        "p1", "Long passage " * 40, "e1", 0.5, "hit", "proposed", "doc:1", ("ev:1",), {}
    )

    ctx = assemble_context(
        query="Alpha",
        mode="hybrid",
        valid_time=T1.isoformat(),
        info_horizon=T1.isoformat(),
        passages=[passage],
        entities=[e1, e2, e3],
        relations=[rel_dangling, rel_complete],
        inferences=[],
        citations_by_id={"ev:1": cite},
        uncited_record_ids={"e3"},
        max_tokens=45,
        metadata_scans=3,
        hydrated_records=5,
        embed_calls=1,
    )
    # Dangling relation is never emitted; complete cited relation + endpoints win budget over long passage.
    assert [r.id for r in ctx.relations] == ["r1"]
    assert {"e1", "e2"}.issubset({e.id for e in ctx.entities})
    assert ctx.passages == ()
    assert ctx.diagnostics.truncated is True
    assert ctx.diagnostics.uncited_record_ids == ("e3",)
    assert ctx.status == "partial"


def test_validation_guards_on_retrieve(tmp_path):
    with KnowledgeBase.open(tmp_path / "kb") as kb:
        with pytest.raises(ValueError, match="Unsupported retrieval mode"):
            kb.retrieve("x", mode="semantic")  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="top_k"):
            kb.retrieve("x", mode="graph", top_k=0)
        with pytest.raises(ValueError, match="hops"):
            kb.retrieve("x", mode="graph", hops=-1)
        with pytest.raises(ValueError, match="fanout"):
            kb.retrieve("x", mode="graph", fanout=0)
        with pytest.raises(ValueError, match="seed_kinds"):
            kb.retrieve("x", mode="graph", seed_kinds=())
        with pytest.raises(ValueError, match="mode='graph'"):
            kb.retrieve("x", mode="hybrid", entity_ids=("e1",))
        with pytest.raises(ValueError, match="requires entity_ids"):
            kb.retrieve("", mode="graph")
        with pytest.raises(ValueError, match="non-blank query"):
            kb.retrieve("   ", mode="lexical")
        with pytest.raises(ValueError, match="max_tokens"):
            kb.retrieve("x", mode="graph", max_tokens=0)


def test_s0_technical_corpus_parity_with_hybrid_and_lexical(tmp_path):
    """Verify S0 Apollo/Keycloak technical corpus retrieves exact cited facts."""
    embedder = HashEmbeddings(dimension=32)
    root = tmp_path / "s0_tech"
    ontology = Ontology.from_dict(
        {
            "entities": ["Service", "Project"],
            "relations": {
                "AUTHENTICATES_WITH": {"domain": "Service", "range": "Service"},
                "BELONGS_TO": {"domain": "Service", "range": "Project"},
            },
        }
    )

    def parse_apollo(_: None, out: Enricher) -> None:
        apollo = out.entity(
            "Project", key="proj:apollo", evidence="proj:apollo", metadata={"name": "Apollo"}
        )
        gw = out.entity("Service", key="svc:gw", evidence="svc:gw", metadata={"name": "Gateway"})
        kc = out.entity("Service", key="svc:kc", evidence="svc:kc", metadata={"name": "Keycloak"})
        out.relate(gw, "BELONGS_TO", apollo, evidence="gw->apollo")
        out.relate(gw, "AUTHENTICATES_WITH", kc, evidence="gw->kc")
        out.native_passage(
            "Apollo Gateway authenticates incoming requests with Keycloak.",
            owner=gw,
            locator="apollo/auth.md#gateway",
        )

    with KnowledgeBase.open(root, ontology=ontology, embeddings=embedder) as kb:
        kb.ingest(
            None, parser=parse_apollo, source_instance="s0:tech", revision_id="r1", observed_at=T1
        )
        kb.sync_index()
        lex = kb.retrieve("Gateway authenticates Keycloak", mode="lexical", top_k=3, hops=1)
        hyb = kb.retrieve("Gateway authenticates Keycloak", mode="hybrid", top_k=3, hops=1)
        for ctx in (lex, hyb):
            assert ctx.status == "complete"
            assert any(r.predicate == "AUTHENTICATES_WITH" for r in ctx.relations)
            assert any(c.locator == "apollo/auth.md#gateway" for c in ctx.citations)
            assert "AUTHENTICATES_WITH" in ctx.to_markdown()
