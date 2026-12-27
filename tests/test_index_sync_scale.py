"""Tests for S4 incremental LanceDB sync scaling, ANN crossover policy, and disk pruning."""

from __future__ import annotations

import sys
from importlib.util import find_spec
from pathlib import Path
from time import perf_counter

import pytest

from synirmos import KnowledgeBase, Pipeline
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.storage.hybrid import StaleIndexError
from synirmos.storage.index_sync import ANN_AUTO_THRESHOLD, PruneReport

_SCRIPTS_DIR = str(Path(__file__).resolve().parents[1] / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import stress_scale  # noqa: E402

pytestmark = pytest.mark.skipif(
    find_spec("lancedb") is None,
    reason="LanceDB optional extra (synirmos[rag]) is required for S4 index sync tests",
)


def test_ann_crossover_adaptive_nprobes_and_scope_isolation(tmp_path):
    """Exact vs IVF_FLAT ANN benchmark verifies adaptive nprobes recall, reuse, and prefiltering."""
    outcome = stress_scale.run_ann_crossover("smoke", tmp_path / "ann-bench")
    assert outcome.ok, outcome
    scales = outcome.metrics["scales"]
    assert len(scales) == 2
    for row in scales:
        assert row["ann_recall_at_10"] >= 0.90, row
        assert row["ann_recall_at_10"] >= row["legacy_np1_recall_at_10"], row


def test_auto_vector_search_policy_transitions_at_threshold_and_preserves_scope(tmp_path):
    """vector_search='auto' chooses exact below ann_threshold and IVF_FLAT ANN at/above it."""
    ontology = stress_scale._architecture_ontology()
    embeddings = HashEmbeddings(dimension=32)
    pipeline = Pipeline(extractor=stress_scale._architecture_extractor, context="none")

    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology, embeddings=embeddings) as kb:
        kb.ingest_text(
            "ApolloGateway depends on SharedAuth for login.",
            key="doc-1",
            metadata={"project": "Apollo"},
            pipeline=pipeline,
        )
        # Below threshold (e.g. threshold=50 with ~8 items): selects exact cosine.
        gen_exact = kb.sync_index(vector_search="auto", ann_threshold=50)
        assert kb.last_sync is not None
        assert kb.last_sync.vector_search == "exact"

        # Fast noop path under vector_search='auto' keeps the existing generation without re-syncing.
        t_noop = perf_counter()
        gen_noop = kb.sync_index(vector_search="auto", ann_threshold=50)
        noop_ms = (perf_counter() - t_noop) * 1000.0
        assert gen_noop == gen_exact
        assert kb.last_sync.mode == "noop"
        assert kb.last_sync.vector_search == "exact"
        assert noop_ms < 500.0

        # Add more documents to cross a small test threshold -> deterministic transition to 'ann'.
        for i in range(6):
            proj = "Apollo" if i % 2 == 0 else "Hermes"
            kb.ingest_text(
                f"Service{i} depends on SharedAuth and Service{i} depends on Store{i}.",
                key=f"batch-doc-{i}",
                metadata={"project": proj},
                pipeline=pipeline,
            )
        gen_ann = kb.sync_index(vector_search="auto", ann_threshold=20, retire_previous=True)
        assert gen_ann != gen_exact
        assert kb.last_sync.vector_search == "ann"
        assert kb.last_sync.reused_vectors > 0

        # Verify scope isolation under ANN hybrid retrieval: Apollo filter excludes Hermes.
        ans = kb.retrieve(
            "SharedAuth",
            mode="hybrid",
            filters={"project": "Apollo"},
            entity_types=["Component"],
            reasoning=True,
            top_k=8,
        )
        names = {e.name for e in ans.entities if e.name}
        assert "ApolloGateway" in names or "SharedAuth" in names
        assert not any(n.startswith("Hermes") for n in names)

        # Invalid policy / threshold fail closed.
        with pytest.raises(ValueError, match="vector_search"):
            kb.sync_index(vector_search="invalid")  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="ann_threshold"):
            kb.sync_index(vector_search="auto", ann_threshold=1)

    assert ANN_AUTO_THRESHOLD == 10_000


def test_sustained_churn_retirement_pruning_and_crash_recovery(tmp_path, monkeypatch):
    """Verify bounded disk growth via prune_retired_indexes, tombstone safety, and crash recovery."""
    ontology = stress_scale._architecture_ontology()
    embeddings = HashEmbeddings(dimension=32)
    pipeline = Pipeline(extractor=stress_scale._architecture_extractor, context="none")

    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology, embeddings=embeddings) as kb:
        # Seed initial corpus and build gen0.
        revs: dict[str, str] = {}
        for i in range(12):
            proj = "Apollo" if i % 2 == 0 else "Hermes"
            rep = kb.ingest_text(
                f"Worker{i} depends on SharedAuth and Worker{i} depends on Cache{i % 3}.",
                key=f"worker-{i}",
                metadata={"project": proj},
                pipeline=pipeline,
            )
            revs[f"worker-{i}"] = rep.document.revision_id
        gen0 = kb.sync_index()
        gen0_key = gen0.removeprefix("sha256:")

        # Simulate an orphaned temp staging directory from a mid-build crash.
        orphan_dir = kb._index_dir / ".synirmos-rag-crashed-tmp"
        orphan_dir.mkdir(parents=True, exist_ok=True)
        (orphan_dir / "partial.bin").write_bytes(b"0" * 4096)

        # Run 4 sustained churn rounds (replace + withdraw + append) with retire_previous + prune_retired.
        retired_gens: list[str] = [gen0]
        reuse_ratios: list[float] = []
        for r in range(4):
            target_key = f"worker-{r}"
            rep_rep = kb.replace_text(
                f"Worker{r} depends on SharedAuth and Worker{r} depends on Vault{r}.",
                key=target_key,
                replacing=revs[target_key],
            )
            revs[target_key] = rep_rep.document.revision_id
            kb.ingest_text(
                f"ExtraSvc{r} depends on SharedAuth for SSO.",
                key=f"extra-{r}",
                metadata={"project": "Apollo"},
                pipeline=pipeline,
            )
            gen = kb.sync_index(retire_previous=True, prune_retired=True)
            assert kb.last_sync is not None
            assert kb.last_sync.mode == "incremental"
            ratio = kb.last_sync.reused_vectors / max(1, kb.last_sync.written_rows)
            reuse_ratios.append(ratio)
            if r < 3:
                retired_gens.append(gen)

        # Vector reuse stayed high across sustained churn, orphan cleaned, retired dirs pruned.
        assert min(reuse_ratios) >= 0.70, reuse_ratios
        assert not orphan_dir.exists()
        assert not (kb._index_dir / gen0_key).exists()
        # Tombstone marker MUST remain so fail-closed retirement still holds after reopen!
        assert (kb._index_dir / f"{gen0_key}.retired").is_file()

        # Only ONE live LanceDB generation directory remains on disk (bounded disk growth!).
        live_dirs = [
            p for p in kb._index_dir.iterdir() if p.is_dir() and not p.name.startswith(".")
        ]
        assert len(live_dirs) == 1

        # Explicit prune_retired_indexes() is idempotent and never prunes the active generation.
        prune_rep = kb.prune_retired_indexes()
        assert isinstance(prune_rep, PruneReport)
        assert prune_rep.pruned_generations == ()
        assert len(live_dirs) == 1

        # Inject crash right before pins.json publish, then verify clean zero-embed recovery.
        kb.ingest_text(
            "CrashRecoverySvc depends on SharedAuth for tokens.",
            key="crash-doc",
            metadata={"project": "Apollo"},
            pipeline=pipeline,
        )
        from synirmos.retrieval import local as local_mod

        orig_save = local_mod._save_pins
        tripped = {"done": False}

        def _fail_once(index_dir, data):
            if not tripped["done"]:
                tripped["done"] = True
                raise OSError("Simulated power loss before pins.json rename")
            return orig_save(index_dir, data)

        monkeypatch.setattr(local_mod, "_save_pins", _fail_once)
        with pytest.raises(OSError, match="Simulated power loss"):
            kb.sync_index()
        assert kb.index_status().ready is False

        # Resume after crash: detects staged sealed generation on disk with 0 re-embeddings!
        recovered_gen = kb.sync_index()
        assert kb.last_sync is not None
        assert kb.last_sync.reason == "resumed-existing-generation"
        assert kb.last_sync.embedded_items == 0
        assert kb.last_sync.embed_calls == 0
        assert kb.index_status().ready is True

        # Retiring an already-active generation preserves tombstone and marks status not ready.
        kb.retire_index(recovered_gen)
        assert kb.index_status().ready is False
        assert kb.index_status().reason == "generation-retired"
        # Pruning skips retired generations still referenced in pins.json.
        skipped_rep = kb.prune_retired_indexes()
        assert recovered_gen in skipped_rep.skipped_active
        with pytest.raises(StaleIndexError, match="retired"):
            kb.retrieve("CrashRecoverySvc", mode="hybrid")
