"""Incremental GestaltDB-to-LanceDB sync, vector reuse, crash recovery, and rebuild parity."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from shutil import copytree

import pytest

from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.core.budgets import BudgetLedger
from synirmos.core.models import Budgets
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.integrations.lancedb import LanceDBHybridIndex
from synirmos.parsing.enrichment import Enricher
from synirmos.retrieval.graph_hybrid import GraphHybridIndexer
from synirmos.retrieval.local import _embedder_config, _local_view, resolve_read_point
from synirmos.storage.hybrid import HybridVectorGraphStore, StaleIndexError

T1 = datetime(2025, 3, 1, tzinfo=UTC)
T2 = datetime(2025, 5, 1, tzinfo=UTC)
T3 = datetime(2025, 7, 1, tzinfo=UTC)


def test_copied_index_is_not_ready_or_reused_for_another_dataset(tmp_path):
    embedder = HashEmbeddings(dimension=32)
    first, second = tmp_path / "first", tmp_path / "second"
    with KnowledgeBase.open(first, embeddings=embedder) as kb:
        kb.ingest_text("Apollo only", key="note")
        original = kb.sync_index()
    with KnowledgeBase.open(second, embeddings=embedder) as kb:
        kb.ingest_text("Hermes only", key="note")
        copytree(first / "index", second / "index")
        assert kb.index_status().reason == "dataset-changed"
        with pytest.raises(StaleIndexError, match="different dataset"):
            kb.retrieve("Apollo", mode="hybrid")
        assert kb.sync_index() != original
        assert kb.last_sync.mode == "full-rebuild"
        assert kb.last_sync.reused_vectors == 0
        assert any(c.quote == "Hermes only" for c in kb.retrieve("Hermes", mode="hybrid").citations)


def test_stale_read_view_recipe_rebuilds_instead_of_noop(tmp_path):
    embedder = HashEmbeddings(dimension=32)
    with KnowledgeBase.open(tmp_path, embeddings=embedder) as kb:
        kb.ingest_text("Apollo telemetry", key="note")
        original = kb.sync_index()
        pins_path = kb._index_dir / "pins.json"
        pins = json.loads(pins_path.read_text(encoding="utf-8"))
        pins["current"]["read_view_recipe"] = "sha256:" + "0" * 64
        pins_path.write_text(json.dumps(pins), encoding="utf-8")
        status = kb.index_status()
        assert not status.ready
        assert status.reason == "view-changed"
        with pytest.raises(StaleIndexError, match="read view changed"):
            kb.retrieve("Apollo", mode="hybrid")
        rebuilt = kb.sync_index()
        assert rebuilt != original
        assert kb.last_sync.mode == "full-rebuild"
        assert kb.index_status().ready
        assert kb.retrieve("Apollo", mode="hybrid").citations


class CountingEmbeddings:
    """Count every individual text embedded, with optional one-shot crash injection."""

    provider = "test.s7"
    model = "s7-hash"
    model_revision = "1"

    def __init__(self, *, dimension: int = 32, salt: str = "a") -> None:
        self.dimension = dimension
        self.salt = salt
        self._inner = HashEmbeddings(dimension=dimension)
        self.doc_calls = 0
        self.embedded_texts = 0
        self.query_calls = 0
        self.fail_next_docs = False

    def embed_documents(self, texts: list[str], /) -> list[list[float]]:
        if self.fail_next_docs:
            self.fail_next_docs = False
            raise RuntimeError("injected crash during LanceDB embedding write")
        self.doc_calls += 1
        self.embedded_texts += len(texts)
        return self._inner.embed_documents([f"{self.salt}:{t}" for t in texts])

    def embed_query(self, text: str, /) -> list[float]:
        self.query_calls += 1
        return self._inner.embed_query(f"{self.salt}:{text}")


def _note_parser(payload: tuple[str, str], out: Enricher) -> None:
    key, text = payload
    owner = out.entity("Service", key=key, evidence=f"ev:{key}", metadata={"name": key})
    out.native_passage(text, owner=owner, locator=f"loc:{key}")


def test_noop_replay_one_file_edit_metadata_edit_rename_withdrawal_and_dimension_change(tmp_path):
    embedder = CountingEmbeddings(dimension=32)
    root = tmp_path / "s7_kb"

    with KnowledgeBase.open(root, embeddings=embedder) as kb:
        # 1. Seed 10 independent documents.
        for idx in range(10):
            rep = kb.ingest_text(
                f"Service number {idx:02d} handles subsystem {idx:02d} telemetry.",
                key=f"svc-{idx:02d}",
            )
            assert rep.index_ready is False
        assert kb.index_ready is False
        assert kb.index_status().reason == "missing-index"

        # Initial full build embeds all 10 chunks.
        gen1 = kb.sync_index()
        assert kb.last_sync is not None
        assert kb.last_sync.mode == "full-rebuild"
        assert kb.last_sync.embedded_items == 10
        assert kb.last_sync.written_rows == 10
        assert kb.last_sync.storage_bytes > 0
        assert kb.index_ready is True
        first_embedded_total = embedder.embedded_texts

        # 2. Unchanged replay -> noop, ZERO embeddings, ZERO writes!
        gen_noop = kb.sync_index()
        assert gen_noop == gen1
        assert kb.last_sync.mode == "noop"
        assert kb.last_sync.embedded_items == 0
        assert kb.last_sync.embed_calls == 0
        assert kb.last_sync.written_rows == 0
        assert embedder.embedded_texts == first_embedded_total

        # Idempotent document re-ingest leaves index_ready=True!
        same = kb.ingest_text("Service number 00 handles subsystem 00 telemetry.", key="svc-00")
        assert same.index_ready is True

        # 3. Edit ONLY 1 of 10 files -> incremental sync embeds ONLY the 1 changed chunk!
        doc0 = kb.document("svc-00")
        assert doc0 is not None
        edited = kb.replace_text(
            "Service number 00 now handles OIDC authentication tokens.",
            key="svc-00",
            replacing=doc0.revision_id,
        )
        assert edited.index_ready is False
        assert kb.index_status().reason == "workspace-commits-ahead"
        assert kb.index_status().needs_rebuild is False

        before_edit_embeds = embedder.embedded_texts
        gen2 = kb.sync_index()
        assert gen2 != gen1
        assert kb.last_sync.mode == "incremental"
        assert kb.last_sync.reused_vectors == 9
        assert kb.last_sync.embedded_items == 1
        assert embedder.embedded_texts - before_edit_embeds == 1
        assert len(kb.last_sync.added_ids) == 1
        assert len(kb.last_sync.deleted_ids) == 1

        # 4. Metadata-only edit (add support with new project tag, identical entity text) -> 0 re-embeds!
        kb.ingest(
            ("AlphaSvc", "AlphaSvc handles routing."),
            parser=_note_parser,
            source_instance="obs",
            revision_id="r1",
            observed_at=T1,
            metadata={"project": "Apollo"},
        )
        kb.sync_index()
        before_meta_embeds = embedder.embedded_texts
        # Same entity + passage text, new observation metadata ('project': 'Hermes'):
        kb.ingest(
            ("AlphaSvc", "AlphaSvc handles routing."),
            parser=_note_parser,
            source_instance="obs",
            revision_id="r2",
            observed_at=T2,
            metadata={"project": "Hermes"},
        )
        kb.sync_index()
        assert kb.last_sync.mode == "incremental"
        assert kb.last_sync.embedded_items == 0
        assert embedder.embedded_texts == before_meta_embeds
        assert kb.last_sync.updated_ids  # metadata updated without re-embedding!

        # 5. Rename (withdraw old path observation, ingest new path) + deletion/withdrawal -> 0 re-embeds on delete!
        w_rep = kb.withdraw_observation("obs", "r1")
        assert w_rep is not None and w_rep.index_ready is False
        w_rep2 = kb.withdraw_observation("obs", "r2")
        assert w_rep2 is not None
        before_del_embeds = embedder.embedded_texts
        kb.sync_index()
        assert kb.last_sync.mode == "incremental"
        assert kb.last_sync.embedded_items == 0
        assert len(kb.last_sync.deleted_ids) >= 2
        assert embedder.embedded_texts == before_del_embeds
        assert kb.retrieve("AlphaSvc", mode="lexical", top_k=3).status == "empty"

    # 6. Model/dimension change invalidates cache explicitly and triggers full rebuild!
    embedder_16 = CountingEmbeddings(dimension=16)
    with KnowledgeBase.open(root, embeddings=embedder_16) as kb_16:
        status = kb_16.index_status()
        assert status.ready is False
        assert status.needs_rebuild is True
        assert status.reason == "embedding-config-changed"
        with pytest.raises(StaleIndexError, match="Embedding model"):
            kb_16.retrieve("OIDC", mode="hybrid")
        kb_16.sync_index()
        assert kb_16.last_sync is not None
        assert kb_16.last_sync.mode == "full-rebuild"
        assert kb_16.last_sync.embedded_items == 10
        assert kb_16.index_ready is True


def test_exact_parity_with_clean_rebuild_and_ann_recall_characterization(tmp_path):
    """Incremental sync matches clean rebuild identically on exact search; characterize ANN separately."""
    embedder = CountingEmbeddings(dimension=32)
    root = tmp_path / "parity"

    with KnowledgeBase.open(root, embeddings=embedder) as kb:
        for idx, text in enumerate(
            [
                "Apollo Gateway validates OIDC tokens with Keycloak.",
                "Keycloak stores signing keys inside Vault.",
                "Billing service emits invoice events to Kafka.",
                "Analytics pipeline reads parquet snapshots from S3.",
                "Search service indexes markdown documentation.",
            ]
        ):
            kb.ingest_text(text, key=f"doc-{idx}")
        kb.sync_index()
        # Edit doc-0 incrementally
        d0 = kb.document("doc-0")
        assert d0 is not None
        kb.replace_text(
            "Apollo Gateway validates OIDC JWT tokens using Keycloak.",
            key="doc-0",
            replacing=d0.revision_id,
        )
        inc_gen = kb.sync_index()
        assert inc_gen.startswith("sha256:")
        assert kb.last_sync is not None and kb.last_sync.mode == "incremental"
        inc_written = kb.last_sync.written_rows

        inc_results = {
            mode: kb.retrieve("Gateway OIDC Keycloak", mode=mode, top_k=3, hops=0).to_dict()
            for mode in ("lexical", "vector", "hybrid")
        }

        # Clean full rebuild oracle
        clean_gen = kb.sync_index(force_rebuild=True)
        assert kb.last_sync.mode == "full-rebuild"
        assert clean_gen.startswith("sha256:")
        assert kb.last_sync.written_rows == inc_written
        clean_results = {
            mode: kb.retrieve("Gateway OIDC Keycloak", mode=mode, top_k=3, hops=0).to_dict()
            for mode in ("lexical", "vector", "hybrid")
        }
        for mode in ("lexical", "vector", "hybrid"):
            assert inc_results[mode]["passages"] == clean_results[mode]["passages"]
            assert inc_results[mode]["citations"] == clean_results[mode]["citations"]

        # ANN mode characterization (separate from exact guarantee):
        kb.sync_index(force_rebuild=True, vector_search="ann")
        ann_res = kb.retrieve("Gateway OIDC Keycloak", mode="vector", top_k=3, hops=0)
        exact_ids = {p["id"] for p in clean_results["vector"]["passages"]}
        ann_ids = {p.id for p in ann_res.passages}
        assert ann_res.status == "complete"
        assert ann_ids & exact_ids  # non-zero overlap with exact top-3


def test_crash_injection_recovery_old_reader_consistency_and_retirement(tmp_path, monkeypatch):
    """Inject crashes after graph commit, during Lance writes, and before publication."""
    embedder = CountingEmbeddings(dimension=32)
    root = tmp_path / "crash_kb"

    with KnowledgeBase.open(root, embeddings=embedder) as kb:
        kb.ingest_text("Gateway routes traffic to Keycloak.", key="d1")
        gen1 = kb.sync_index()

        # Hold an active old pinned reader on gen1 while ingesting d2 and crashing mid-sync!
        old_pins_entry = kb.index_status()
        assert old_pins_entry.ready is True and old_pins_entry.generation_id == gen1

        # Crash 1: after graph commit, before sync_index()
        kb.ingest_text("Vault rotates signing certificates.", key="d2")
        assert kb.index_ready is False
        with pytest.raises(StaleIndexError, match="Workspace changed"):
            kb.retrieve("Vault", mode="hybrid")

        # Open a borrowed pinned candidate session on gen1 (simulating active concurrent reader)
        from synirmos.retrieval.local import _load_pins

        pin1 = _load_pins(kb._index_dir)["current"]
        point1 = resolve_read_point(as_of=datetime.fromisoformat(pin1["valid_time"])).point
        scope1 = _local_view(kb._graph, point1, through_commit=pin1["commit_horizon"])
        indexer = GraphHybridIndexer(
            config=_embedder_config(embedder),
            backend=LanceDBHybridIndex,
            embedder=embedder,
        )
        owner = HybridVectorGraphStore(kb._graph, kb._index_dir, indexer)
        with owner.open_candidates(scope1, gen1, ledger=BudgetLedger(Budgets())) as old_reader:
            # Crash 2: fail mid-LanceDB embedding write!
            embedder.fail_next_docs = True
            with pytest.raises(RuntimeError, match="injected crash during LanceDB"):
                kb.sync_index()
            # Old pinned reader is STILL 100% consistent and queryable!
            old_hits = old_reader.search("Gateway", mode="lexical", kind="chunk", top_k=2)
            assert len(old_hits) == 1

            # Crash 3: fail right before pins.json atomic rename (after generation dir is staged)!
            import synirmos.retrieval.local as local_mod

            orig_save = local_mod._save_pins
            fail_once = {"armed": True}

            def flaky_save(index_dir, data):
                if fail_once["armed"]:
                    fail_once["armed"] = False
                    raise OSError("injected crash before pins.json publication")
                orig_save(index_dir, data)

            monkeypatch.setattr(local_mod, "_save_pins", flaky_save)
            with pytest.raises(OSError, match="before pins.json"):
                kb.sync_index()
            assert kb.index_ready is False

            # Resume sync_index(): detects already-sealed generation on disk (0 duplicate writes, 0 embeds!)
            before_resume_embeds = embedder.embedded_texts
            gen2 = kb.sync_index()
            assert gen2 != gen1
            assert kb.last_sync is not None
            assert kb.last_sync.reason == "resumed-existing-generation"
            assert kb.last_sync.written_rows == 0
            assert kb.last_sync.embedded_items == 0
            assert embedder.embedded_texts == before_resume_embeds
            assert kb.index_ready is True

            # Old pinned reader on gen1 STILL works while new current queries use gen2!
            assert len(old_reader.search("Gateway", mode="lexical", kind="chunk", top_k=2)) == 1

        # Logical retirement of gen1 fails closed even after reopen, preserving files on disk!
        kb.retire_index(gen1)
        assert (kb._index_dir / gen1.removeprefix("sha256:")).is_dir()
        assert (kb._index_dir / f"{gen1.removeprefix('sha256:')}.retired").is_file()
        with pytest.raises(StaleIndexError, match="retired"):
            with owner.open_candidates(scope1, gen1, ledger=BudgetLedger(Budgets())):
                pass


def test_context_sync_reopen_correction_and_replay(tmp_path):
    """Integrated lifecycle fixture: A -> sync -> B (context='hybrid') -> withdraw A -> sync -> reopen -> retrieve."""
    ontology = Ontology.compose(
        Ontology.structural(),
        Ontology.from_dict(
            {
                "entities": ["Person", "Project", "Service"],
                "relations": {
                    "LEADS": {"domain": "Person", "range": "Project"},
                    "INTRODUCED": {"domain": "Person", "range": "Service"},
                },
            }
        ),
    )

    def extractor(passage, schema, context=None):
        text = passage.text
        if "John Smith leads Apollo" in text:
            return {
                "entities": [
                    {"key": "p1", "name": "John Smith", "label": "Person", "quote": "John Smith"},
                    {"key": "pr1", "name": "Apollo", "label": "Project", "quote": "Apollo"},
                ],
                "relations": [
                    {
                        "subject": "p1",
                        "predicate": "LEADS",
                        "object": "pr1",
                        "quote": "John Smith leads Apollo",
                    }
                ],
            }
        if "Smith introduced Gateway" in text:
            return {
                "entities": [
                    {"key": "m1", "name": "Smith", "label": "Person", "quote": "Smith"},
                    {"key": "s1", "name": "Gateway", "label": "Service", "quote": "Gateway"},
                ],
                "relations": [
                    {
                        "subject": "m1",
                        "predicate": "INTRODUCED",
                        "object": "s1",
                        "quote": "Smith introduced Gateway",
                    }
                ],
            }
        return {"entities": [], "relations": []}

    root = tmp_path / "s6_s7_fixture"
    embedder = CountingEmbeddings(dimension=32)

    with KnowledgeBase.open(root, ontology=ontology, embeddings=embedder) as kb:
        # A -> sync
        rep_a = kb.ingest(
            ("doc-a", "John Smith leads Apollo."),
            parser=_note_parser,
            source_instance="notes",
            revision_id="rev-a",
            observed_at=T1,
            metadata={"project": "Apollo"},
            pipeline=Pipeline(extractor=extractor, context="hybrid"),
        )
        assert not rep_a.index_ready
        kb.sync_index()

        # B (with hybrid prior context!) -> sync
        rep_b = kb.ingest(
            ("doc-b", "Smith introduced Gateway."),
            parser=_note_parser,
            source_instance="notes",
            revision_id="rev-b",
            observed_at=T2,
            metadata={"project": "Apollo"},
            pipeline=Pipeline(
                extractor=extractor, context="hybrid", context_filters={"project": "Apollo"}
            ),
        )
        assert rep_b.effective_context == "hybrid"
        assert any(
            s.mention_name == "Smith" and s.status == "candidate" for s in rep_b.link_candidates
        )
        kb.sync_index()
        assert kb.last_sync is not None and kb.last_sync.mode == "incremental"

        # Withdraw A -> sync
        kb.withdraw_observation("notes", "rev-a")
        kb.sync_index()
        assert kb.last_sync.mode == "incremental"
        assert kb.last_sync.embedded_items == 0

    # Reopen from disk without any job queue -> retrieve & replay!
    with KnowledgeBase.open(root, ontology=ontology, embeddings=embedder) as kb_reopened:
        assert kb_reopened.index_ready is True
        res = kb_reopened.retrieve("John Smith leads Apollo", mode="hybrid", top_k=3)
        assert not any(e.name == "John Smith" for e in res.entities)
        gw = kb_reopened.retrieve("Gateway", mode="hybrid", top_k=3)
        assert any(e.name == "Gateway" for e in gw.entities)
        # Replay B with hybrid context: withdrawn John Smith no longer suggested!
        replay_b = kb_reopened.ingest(
            ("doc-b", "Smith introduced Gateway."),
            parser=_note_parser,
            source_instance="notes",
            revision_id="rev-b",
            observed_at=T2,
            metadata={"project": "Apollo"},
            pipeline=Pipeline(
                extractor=extractor, context="hybrid", context_filters={"project": "Apollo"}
            ),
        )
        assert all(
            all(c.name != "John Smith" for c in s.candidates) for s in replay_b.link_candidates
        )


def test_sync_index_small_result_cap_parity_recovery_and_delta_sync(tmp_path, monkeypatch):
    """Low max_results cap forces multi-page ABox indexing and matches unconstrained build."""
    import synirmos.retrieval.local as local_mod
    from synirmos.core.limits import ReadLimits

    ontology = Ontology.compose(
        Ontology.structural(),
        Ontology.from_dict(
            {
                "entities": ["Organ"],
                "relations": {"DEVELOPS_FROM": {"domain": "Organ", "range": "Organ"}},
            }
        ),
    )

    def _seed(kb: KnowledgeBase) -> None:
        out = Enricher("botany", "rev:1")
        sec = out.entity(
            "Section", key="sec:0", evidence="ev:sec:0", metadata={"heading": "Meristem"}
        )
        prev = None
        for idx in range(20):
            node = out.entity(
                "Organ",
                key=f"organ:{idx}",
                evidence=f"ev:organ:{idx}",
                metadata={"name": f"Floral meristem specimen {idx}"},
            )
            if prev is not None:
                out.relate(node, "DEVELOPS_FROM", prev, evidence=f"ev:rel:{idx}")
            prev = node
        out.native_passage(
            "Floral meristem specimen 19 develops from floral meristem specimen 18.",
            owner=sec,
            locator="sec:0:p0",
        )
        kb.ingest(out.finish(), observed_at=T1)

    full_root, paged_root = tmp_path / "full_kb", tmp_path / "paged_kb"
    full_emb, paged_emb = CountingEmbeddings(dimension=32), CountingEmbeddings(dimension=32)

    with KnowledgeBase.open(full_root, ontology=ontology, embeddings=full_emb) as kb_full:
        _seed(kb_full)
        full_gen = kb_full.sync_index()
        full_index = LanceDBHybridIndex.open(
            kb_full._index_dir / full_gen.removeprefix("sha256:"),
            LanceDBHybridIndex.describe(
                kb_full._index_dir / full_gen.removeprefix("sha256:")
            ).identity,
            full_emb,
        )
        full_items, _ = full_index.export_items_and_vectors()
        full_res = {
            mode: kb_full.retrieve(
                "floral meristem specimen 19", mode=mode, top_k=2, hops=1
            ).to_dict()
            for mode in ("lexical", "vector", "hybrid")
        }

    # Clone the exact same populated graph (same database_id/source_instance) without its index.
    copytree(full_root / "graph", paged_root / "graph")
    (paged_root / ".synirmos-local-v2").write_text(
        (full_root / ".synirmos-local-v2").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    # Low cap: the full graph has > 80 records (entities + relations + evidence), forcing
    # multi-page bounded ABox indexing while still fitting each single targeted retrieve() call.
    tiny_limits = ReadLimits(max_results=32, max_output_bytes=256 * 1024)
    monkeypatch.setattr(local_mod, "LOCAL_RETRIEVAL_READ_LIMITS", tiny_limits)

    with KnowledgeBase.open(paged_root, ontology=ontology, embeddings=paged_emb) as kb_paged:
        # Confirm the graph genuinely requires multiple bounded pages under tiny_limits.
        from synirmos.core.context import ContextRequest
        from synirmos.retrieval.graph_hybrid import _PROJECTION
        from synirmos.storage.document import LOCAL_READ_PROFILE_FINGERPRINT
        from synirmos.storage.readers import GestaltReadSessionFactory

        with GestaltReadSessionFactory(kb_paged._graph).open_pinned(
            point=resolve_read_point().point,
            graph_profile_fingerprint=LOCAL_READ_PROFILE_FINGERPRINT,
            scope_builder=local_mod.local_read_view,
        ) as check_session:
            req = ContextRequest(subject_id=_PROJECTION, scope=check_session.scope)
            pages = []
            while True:
                page = check_session.reader.read(req)
                pages.append(page)
                if page.continuation is None:
                    break
                req = req.model_copy(update={"continuation": page.continuation})
            assert len(pages) > 1
            assert all(page.usage.results <= 32 for page in pages)

        # Inject crash right before pins.json publish to verify generation atomicity & resume!
        orig_save = local_mod._save_pins
        fail_once = {"armed": True}

        def flaky_save(index_dir, data):
            if fail_once["armed"]:
                fail_once["armed"] = False
                raise OSError("injected crash before paged pins publish")
            orig_save(index_dir, data)

        monkeypatch.setattr(local_mod, "_save_pins", flaky_save)
        with pytest.raises(OSError, match="before paged pins publish"):
            kb_paged.sync_index()
        assert kb_paged.index_ready is False

        embeds_before_resume = paged_emb.embedded_texts
        paged_gen = kb_paged.sync_index()
        assert kb_paged.last_sync is not None
        assert kb_paged.last_sync.reason == "resumed-existing-generation"
        assert kb_paged.last_sync.embedded_items == 0
        assert paged_emb.embedded_texts == embeds_before_resume
        assert kb_paged.index_ready is True

        paged_index = LanceDBHybridIndex.open(
            kb_paged._index_dir / paged_gen.removeprefix("sha256:"),
            LanceDBHybridIndex.describe(
                kb_paged._index_dir / paged_gen.removeprefix("sha256:")
            ).identity,
            paged_emb,
        )
        paged_items, _ = paged_index.export_items_and_vectors()

        # Exact item parity (same item IDs, kinds, texts, and metadata).
        assert set(paged_items) == set(full_items)
        for item_id, full_item in full_items.items():
            assert paged_items[item_id] == full_item

        # Exact retrieval & citation parity across lexical, vector, and hybrid modes.
        for mode in ("lexical", "vector", "hybrid"):
            paged_res = kb_paged.retrieve(
                "floral meristem specimen 19", mode=mode, top_k=2, hops=1
            ).to_dict()
            assert paged_res["entities"] == full_res[mode]["entities"]
            assert paged_res["relations"] == full_res[mode]["relations"]
            assert paged_res["passages"] == full_res[mode]["passages"]
            assert paged_res["citations"] == full_res[mode]["citations"]

        # Subsequent small incremental edit reuses unchanged vectors under the same tiny cap.
        out2 = Enricher("botany", "rev:2")
        out2.entity(
            "Organ",
            key="organ:20",
            evidence="ev:organ:20",
            metadata={"name": "Floral meristem specimen 20"},
        )
        kb_paged.ingest(out2.finish(), observed_at=T2)
        kb_paged.sync_index()
        assert kb_paged.last_sync.mode == "incremental"
        assert kb_paged.last_sync.reused_vectors == len(full_items)
        assert kb_paged.last_sync.embedded_items == 1
