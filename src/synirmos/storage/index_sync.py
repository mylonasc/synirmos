"""Incremental GestaltDB-to-LanceDB generation synchronization, readiness, and recovery."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any, Literal

from ..core.budgets import BudgetLedger
from ..core.contracts import canonical_json
from ..core.graph import GraphScope
from ..core.logging import get_logger, log_stage
from ..core.ports.knowledge import KnowledgeReader
from ..embeddings.hybrid import EmbeddingModel, IndexerConfig, VectorSearch
from ..retrieval.graph_hybrid import GraphHybridIndexer, PreparedGraphIndex
from .backends.gestaltdb import GestaltGraphStore
from .hybrid import HybridVectorGraphStore, StaleIndexError
from .mappings.ontology_bundle import OntologyBundleMapper
from .readers import GestaltReadSessionFactory, current_commit

SyncMode = Literal["noop", "incremental", "full-rebuild"]
VectorSearchPolicy = Literal["exact", "ann", "auto"]
ANN_AUTO_THRESHOLD = 10_000
_LOGGER = get_logger(__name__)


@dataclass(frozen=True)
class SyncReport:
    """Bounded operational summary of one index synchronization."""

    generation_id: str
    previous_generation_id: str | None
    mode: SyncMode
    commit_horizon: int
    previous_commit_horizon: int | None
    added_ids: tuple[str, ...]
    updated_ids: tuple[str, ...]
    deleted_ids: tuple[str, ...]
    reembedded_ids: tuple[str, ...]
    reused_vectors: int
    embedded_items: int
    embed_calls: int
    scanned_rows: int
    written_rows: int
    storage_bytes: int
    reason: str
    vector_search: VectorSearch = "exact"


@dataclass(frozen=True)
class PruneReport:
    """Summary of retired LanceDB generation directories reclaimed from disk."""

    pruned_generations: tuple[str, ...]
    reclaimed_bytes: int
    orphaned_temp_dirs: int
    skipped_active: tuple[str, ...] = ()


@dataclass(frozen=True)
class IndexStatus:
    """Read-only index readiness inspection; never triggers writes or repairs."""

    ready: bool
    reason: str
    graph_commit: int
    indexed_commit: int | None
    generation_id: str | None
    needs_rebuild: bool


def _dir_bytes(path: Path) -> int:
    if not path.is_dir():
        return 0
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def inspect_index_status(
    graph: GestaltGraphStore,
    index_dir: Path,
    pins: dict[str, Any],
    *,
    point,
    is_historical: bool,
    historical_key: str | None,
    ontology_fingerprint: str | None,
    embedder_fingerprint: str | None,
) -> IndexStatus:
    """Inspect whether the requested view has a ready, unretired, matching generation."""
    profile = OntologyBundleMapper().profile
    head = current_commit(graph, point, profile.fingerprint)
    entry = (
        (pins.get("historical") or {}).get(historical_key) if is_historical else pins.get("current")
    )
    if entry is None:
        return IndexStatus(
            ready=False,
            reason="missing-historical-index" if is_historical else "missing-index",
            graph_commit=head,
            indexed_commit=None,
            generation_id=None,
            needs_rebuild=True,
        )
    gen_id = entry.get("generation_id")
    indexed_commit = entry.get("commit_horizon")
    gen_key = str(gen_id).removeprefix("sha256:") if isinstance(gen_id, str) else ""
    gen_path = index_dir / gen_key if gen_key else None
    retired_path = index_dir / f"{gen_key}.retired" if gen_key else None

    if retired_path is not None and retired_path.exists():
        return IndexStatus(
            ready=False,
            reason="generation-retired",
            graph_commit=head,
            indexed_commit=indexed_commit,
            generation_id=gen_id,
            needs_rebuild=True,
        )
    if gen_path is None or not gen_path.is_dir():
        return IndexStatus(
            ready=False,
            reason="generation-missing-on-disk",
            graph_commit=head,
            indexed_commit=indexed_commit,
            generation_id=gen_id,
            needs_rebuild=True,
        )
    if entry.get("ontology_fingerprint") != ontology_fingerprint:
        return IndexStatus(
            ready=False,
            reason="ontology-changed",
            graph_commit=head,
            indexed_commit=indexed_commit,
            generation_id=gen_id,
            needs_rebuild=True,
        )
    if (
        embedder_fingerprint is not None
        and entry.get("embedder_fingerprint") != embedder_fingerprint
    ):
        return IndexStatus(
            ready=False,
            reason="embedding-config-changed",
            graph_commit=head,
            indexed_commit=indexed_commit,
            generation_id=gen_id,
            needs_rebuild=True,
        )
    if indexed_commit != head:
        return IndexStatus(
            ready=False,
            reason="workspace-commits-ahead",
            graph_commit=head,
            indexed_commit=indexed_commit,
            generation_id=gen_id,
            needs_rebuild=False,
        )
    return IndexStatus(
        ready=True,
        reason="ready",
        graph_commit=head,
        indexed_commit=indexed_commit,
        generation_id=gen_id,
        needs_rebuild=False,
    )


def _load_previous_vectors(
    index_dir: Path,
    prev_entry: dict[str, Any] | None,
    config: IndexerConfig,
    embedder: EmbeddingModel,
) -> tuple[dict[str, tuple[str, list[float]]], dict[str, str], str]:
    """Load vectors from the previous sealed generation ONLY under matching embedding identity."""
    if prev_entry is None:
        return {}, {}, "no-previous-generation"
    prev_gen = prev_entry.get("generation_id")
    if not isinstance(prev_gen, str):
        return {}, {}, "invalid-previous-pin"
    if prev_entry.get("embedder_fingerprint") != config.embedding_fingerprint:
        return {}, {}, "embedding-config-changed"
    key = prev_gen.removeprefix("sha256:")
    if (index_dir / f"{key}.retired").exists():
        return {}, {}, "previous-generation-retired"
    prev_path = index_dir / key
    if not prev_path.is_dir():
        return {}, {}, "previous-generation-missing"
    from ..integrations.lancedb import LanceDBHybridIndex

    try:
        manifest = LanceDBHybridIndex.describe(prev_path)
        if manifest.identity.dimension != config.dimension:
            return {}, {}, "embedding-dimension-changed"
        if manifest.identity.embedding_fingerprint != config.embedding_fingerprint:
            return {}, {}, "embedding-config-changed"
        index = LanceDBHybridIndex.open(prev_path, manifest.identity, embedder)
        vectors, meta = index.export_vectors()
        return vectors, meta, "incremental-diff"
    except (ValueError, OSError, KeyError):
        return {}, {}, "previous-generation-unreadable"


def run_incremental_sync(
    graph: GestaltGraphStore,
    index_dir: Path,
    scope: GraphScope,
    config: IndexerConfig,
    embedder: EmbeddingModel,
    ledger: BudgetLedger,
    *,
    prev_entry: dict[str, Any] | None,
    ontology_fingerprint: str | None,
    force_rebuild: bool = False,
    retire_previous: bool = False,
    prune_retired: bool = False,
    vector_search_policy: VectorSearchPolicy | None = None,
    ann_threshold: int = ANN_AUTO_THRESHOLD,
    reader: KnowledgeReader | None = None,
    pins_for_prune: dict[str, Any] | None = None,
    publish_hook: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any], SyncReport]:
    """Build or incrementally refresh a sealed LanceDB generation and publish atomically.

    Never mutates a previous sealed generation in place, so active pinned readers
    remain consistent across updates and crashes.
    """
    from ..integrations.lancedb import LanceDBHybridIndex

    if type(ann_threshold) is not int or ann_threshold < 2:
        raise ValueError("ann_threshold must be an integer >= 2")
    commit_horizon = scope.snapshot.commit_horizon
    assert commit_horizon is not None
    prev_gen_id = None if prev_entry is None else prev_entry.get("generation_id")
    prev_commit = None if prev_entry is None else prev_entry.get("commit_horizon")

    t_start = perf_counter()
    with log_stage("kb.sync_index", commit=commit_horizon, force_rebuild=force_rebuild):
        # 1. Fast no-op path: unchanged commit horizon + matching config + intact generation on disk.
        if (
            not force_rebuild
            and prev_entry is not None
            and prev_commit == commit_horizon
            and prev_entry.get("ontology_fingerprint") == ontology_fingerprint
            and prev_entry.get("embedder_fingerprint") == config.embedding_fingerprint
            and isinstance(prev_gen_id, str)
        ):
            prev_key = prev_gen_id.removeprefix("sha256:")
            prev_path = index_dir / prev_key
            if prev_path.is_dir() and not (index_dir / f"{prev_key}.retired").exists():
                try:
                    manifest = LanceDBHybridIndex.describe(prev_path)
                    expected_cfg = config
                    if vector_search_policy == "auto":
                        expected_cfg = config.model_copy(
                            update={"vector_search": manifest.identity.vector_search}
                        )
                    if (
                        manifest.identity.generation_id == prev_gen_id
                        and manifest.identity.configuration == expected_cfg
                    ):
                        LanceDBHybridIndex.open(prev_path, manifest.identity, embedder)
                        report = SyncReport(
                            generation_id=prev_gen_id,
                            previous_generation_id=prev_gen_id,
                            mode="noop",
                            commit_horizon=commit_horizon,
                            previous_commit_horizon=prev_commit,
                            added_ids=(),
                            updated_ids=(),
                            deleted_ids=(),
                            reembedded_ids=(),
                            reused_vectors=0,
                            embedded_items=0,
                            embed_calls=0,
                            scanned_rows=0,
                            written_rows=0,
                            storage_bytes=_dir_bytes(prev_path),
                            reason="already-up-to-date",
                            vector_search=manifest.identity.vector_search,
                        )
                        _LOGGER.info(
                            "Index sync noop in %.1fms (reason=already-up-to-date, bytes=%d)",
                            (perf_counter() - t_start) * 1000.0,
                            report.storage_bytes,
                        )
                        return prev_entry, report
                except (ValueError, OSError):
                    pass

        # 2. Prepare authoritative projection from the pinned graph scope (reusing caller's reader when supplied).
        t_prepare = perf_counter()
        indexer = GraphHybridIndexer(
            config=config,
            backend=LanceDBHybridIndex,
            embedder=embedder,
            allow_proposed=True,
        )
        owner = HybridVectorGraphStore(graph, index_dir, indexer)
        if reader is not None:
            prepared = indexer.prepare(reader)
        else:
            with GestaltReadSessionFactory(graph).open(scope) as session:
                prepared = indexer.prepare(session.reader)

        # Apply explicit deterministic ANN admission policy when vector_search_policy='auto'.
        if vector_search_policy == "auto":
            item_count = len(prepared.projected)
            resolved_vs: VectorSearch = (
                "ann" if item_count >= ann_threshold and item_count >= 2 else "exact"
            )
            if resolved_vs != config.vector_search:
                config = config.model_copy(update={"vector_search": resolved_vs})
                indexer = GraphHybridIndexer(
                    config=config,
                    backend=LanceDBHybridIndex,
                    embedder=embedder,
                    allow_proposed=True,
                )
                owner = HybridVectorGraphStore(graph, index_dir, indexer)
                updated_identity = prepared.identity.model_copy(
                    update={"vector_search": resolved_vs, "configuration": config}
                )
                prepared = PreparedGraphIndex(
                    updated_identity, prepared.projected, prepared.evidence
                )
        prepare_ms = (perf_counter() - t_prepare) * 1000.0

        new_gen_id = prepared.identity.generation_id
        new_path = index_dir / new_gen_id.removeprefix("sha256:")
        if (index_dir / f"{new_gen_id.removeprefix('sha256:')}.retired").exists():
            raise StaleIndexError("target index generation is retired")

        # 3. Classify item-level diff and select reusable vectors (only under matching embedding config).
        t_diff = perf_counter()
        if force_rebuild:
            prev_vectors, prev_meta, reason = {}, {}, "forced-full-rebuild"
        else:
            prev_vectors, prev_meta, reason = _load_previous_vectors(
                index_dir, prev_entry, config, embedder
            )
        scanned_rows = len(prev_vectors)

        # Also index cached vectors by exact embedded text within this same workspace scope so
        # moved/renamed records with identical text never waste embeddings while retaining distinct IDs.
        text_vector_cache: dict[str, list[float]] = {}
        for _, (embed_text, vec) in prev_vectors.items():
            text_vector_cache.setdefault(embed_text, vec)

        precomputed: dict[str, list[float]] = {}
        added_ids: list[str] = []
        updated_ids: list[str] = []
        reembedded_ids: list[str] = []
        new_items = [item for item, _ in prepared.projected.values()]
        current_ids: set[str] = set()

        for item in new_items:
            current_ids.add(item.item_id)
            embed_text = item.embedding_text or item.text
            meta_json = canonical_json(item.metadata)
            prev_pair = prev_vectors.get(item.item_id)
            if prev_pair is None:
                added_ids.append(item.item_id)
                if embed_text in text_vector_cache:
                    precomputed[item.item_id] = text_vector_cache[embed_text]
                else:
                    reembedded_ids.append(item.item_id)
            else:
                prev_text, prev_vec = prev_pair
                if prev_text == embed_text:
                    precomputed[item.item_id] = prev_vec
                    if prev_meta.get(item.item_id) != meta_json:
                        updated_ids.append(item.item_id)
                else:
                    updated_ids.append(item.item_id)
                    if embed_text in text_vector_cache:
                        precomputed[item.item_id] = text_vector_cache[embed_text]
                    else:
                        reembedded_ids.append(item.item_id)

        deleted_ids = sorted(set(prev_vectors) - current_ids)
        mode: SyncMode = (
            "incremental"
            if (not force_rebuild and prev_vectors and reason == "incremental-diff")
            else "full-rebuild"
        )
        diff_ms = (perf_counter() - t_diff) * 1000.0

        # 4. Stage & publish sealed generation (resume cleanly if already staged on disk before crash!).
        t_build = perf_counter()
        embed_calls_before = ledger.llm_requests
        if new_path.exists():
            # Recovery after crash between staged.rename(path) and pins.json write: verify, zero re-writes!
            indexer.open(new_path, prepared, ledger)
            reused_count = len(new_items)
            embedded_count = 0
            written_rows = 0
            reason = "resumed-existing-generation"
        else:
            indexer.build(new_path, prepared, ledger, precomputed_vectors=precomputed)
            reused_count = len(precomputed)
            embedded_count = len(new_items) - reused_count
            written_rows = len(new_items)
        build_ms = (perf_counter() - t_build) * 1000.0
        embed_calls = ledger.llm_requests - embed_calls_before

        entry: dict[str, Any] = {
            "generation_id": new_gen_id,
            "valid_time": scope.snapshot.point.valid_time.isoformat(),
            "info_horizon": scope.snapshot.point.info_horizon.isoformat(),
            "commit_horizon": commit_horizon,
            "ontology_fingerprint": ontology_fingerprint,
            "embedder_fingerprint": config.embedding_fingerprint,
            "indexer_config": config.model_dump(mode="json"),
            "scope_fingerprint": scope.fingerprint,
            "last_sync": {
                "mode": mode,
                "previous_commit_horizon": prev_commit,
                "added": len(added_ids),
                "updated": len(updated_ids),
                "deleted": len(deleted_ids),
                "reused_vectors": reused_count,
                "embedded_items": embedded_count,
                "reason": reason,
            },
        }
        if publish_hook is not None:
            publish_hook(entry)

        if retire_previous and isinstance(prev_gen_id, str) and prev_gen_id != new_gen_id:
            try:
                owner.retire(prev_gen_id)
            except KeyError:
                pass
        if prune_retired:
            active_pins = (
                pins_for_prune
                if pins_for_prune is not None
                else {"current": entry, "historical": {}}
            )
            prune_retired_generations(index_dir, active_pins)

        storage_bytes = _dir_bytes(new_path)
        report = SyncReport(
            generation_id=new_gen_id,
            previous_generation_id=prev_gen_id if isinstance(prev_gen_id, str) else None,
            mode=mode,
            commit_horizon=commit_horizon,
            previous_commit_horizon=prev_commit if isinstance(prev_commit, int) else None,
            added_ids=tuple(sorted(added_ids)),
            updated_ids=tuple(sorted(updated_ids)),
            deleted_ids=tuple(deleted_ids),
            reembedded_ids=tuple(sorted(reembedded_ids)),
            reused_vectors=reused_count,
            embedded_items=embedded_count,
            embed_calls=embed_calls,
            scanned_rows=scanned_rows,
            written_rows=written_rows,
            storage_bytes=storage_bytes,
            reason=reason,
            vector_search=config.vector_search,
        )
        _LOGGER.info(
            "Index sync %s in %.1fms (prepare=%.1fms diff=%.1fms build=%.1fms): "
            "rows=%d embedded=%d reused=%d added=%d updated=%d deleted=%d "
            "vector_search=%s bytes=%d reason=%s",
            mode,
            (perf_counter() - t_start) * 1000.0,
            prepare_ms,
            diff_ms,
            build_ms,
            written_rows,
            embedded_count,
            reused_count,
            len(added_ids),
            len(updated_ids),
            len(deleted_ids),
            config.vector_search,
            storage_bytes,
            reason,
        )
        return entry, report


def retire_local_generation(index_dir: Path, generation_id: str) -> None:
    """Logically retire a local generation (durable .retired marker; files preserved)."""
    key = generation_id.removeprefix("sha256:")
    target = index_dir / key
    marker = index_dir / f"{key}.retired"
    if not target.is_dir() and not marker.exists():
        raise KeyError(generation_id)
    marker.touch(exist_ok=True)


def prune_retired_generations(index_dir: Path, pins: dict[str, Any]) -> PruneReport:
    """Reclaim disk space for retired generations not referenced by active pins.

    Preserves ``<key>.retired`` tombstone markers so fail-closed retirement stays
    enforced across restarts, and removes orphaned ``.synirmos-rag-*`` staging dirs.
    """
    if not index_dir.is_dir():
        return PruneReport((), 0, 0, ())
    active_ids: set[str] = set()
    curr = pins.get("current")
    if isinstance(curr, dict) and isinstance(curr.get("generation_id"), str):
        active_ids.add(curr["generation_id"])
    for hist in (pins.get("historical") or {}).values():
        if isinstance(hist, dict) and isinstance(hist.get("generation_id"), str):
            active_ids.add(hist["generation_id"])

    pruned: list[str] = []
    skipped_active: list[str] = []
    reclaimed = 0
    orphans = 0

    for item in sorted(index_dir.iterdir()):
        if item.is_dir() and item.name.startswith(".synirmos-rag-"):
            reclaimed += _dir_bytes(item)
            shutil.rmtree(item, ignore_errors=True)
            orphans += 1
            continue
        if item.is_file() and item.name.endswith(".retired"):
            gen_key = item.name.removesuffix(".retired")
            gen_id = f"sha256:{gen_key}"
            gen_dir = index_dir / gen_key
            if not gen_dir.is_dir():
                continue
            if gen_id in active_ids:
                skipped_active.append(gen_id)
                continue
            reclaimed += _dir_bytes(gen_dir)
            shutil.rmtree(gen_dir)
            pruned.append(gen_id)

    if pruned or orphans:
        _LOGGER.info(
            "Pruned %d retired generation(s) and %d orphan temp dir(s), reclaimed %d bytes",
            len(pruned),
            orphans,
            reclaimed,
        )
    return PruneReport(
        pruned_generations=tuple(pruned),
        reclaimed_bytes=reclaimed,
        orphaned_temp_dirs=orphans,
        skipped_active=tuple(skipped_active),
    )
