"""Incremental GestaltDB-to-LanceDB generation synchronization, readiness, and recovery."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any, Literal

from ..core.budgets import BudgetLedger
from ..core.context import ContextRequest, KnowledgeQuery, ResultStatus
from ..core.contracts import canonical_json, json_fingerprint
from ..core.graph import ReadView
from ..core.logging import get_logger, log_stage
from ..core.ports.knowledge import KnowledgeReader
from ..embeddings.hybrid import (
    ANN_AUTO_THRESHOLD,
    EmbeddingModel,
    IndexerConfig,
    IndexIdentity,
    IndexItem,
    VectorSearch,
    VectorSearchPolicy,
)
from ..retrieval.graph_hybrid import (
    _PROJECTION,
    GraphHybridIndexer,
    PreparedGraphIndex,
    _project,
)
from .backends.gestaltdb import GestaltGraphStore
from .document import LOCAL_READ_PROFILE_FINGERPRINT
from .hybrid import HybridVectorGraphStore, StaleIndexError
from .readers import GestaltReadSessionFactory, current_commit

SyncMode = Literal["noop", "incremental", "full-rebuild"]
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


def read_view_recipe(graph_profile_fingerprint: str, limits) -> str:
    """Stable fingerprint of the dataset-independent ReadView recipe."""
    return json_fingerprint(
        {
            "graph_profile_fingerprint": graph_profile_fingerprint,
            "limits": limits.model_dump(mode="json"),
        }
    )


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
    read_view_recipe_fingerprint: str | None = None,
) -> IndexStatus:
    """Inspect whether the requested view has a ready, unretired, matching generation."""
    head = current_commit(graph, point, LOCAL_READ_PROFILE_FINGERPRINT)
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
    if entry.get("database_id") != graph.database_id:
        return IndexStatus(
            ready=False,
            reason="dataset-changed",
            graph_commit=head,
            indexed_commit=indexed_commit,
            generation_id=gen_id,
            needs_rebuild=True,
        )
    if (
        read_view_recipe_fingerprint is not None
        and entry.get("read_view_recipe") != read_view_recipe_fingerprint
    ):
        return IndexStatus(
            ready=False,
            reason="view-changed",
            graph_commit=head,
            indexed_commit=indexed_commit,
            generation_id=gen_id,
            needs_rebuild=True,
        )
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


def _load_previous_generation(
    index_dir: Path,
    prev_entry: dict[str, Any] | None,
    config: IndexerConfig,
    embedder: EmbeddingModel,
) -> tuple[dict[str, IndexItem], dict[str, list[float]], str]:
    """Load items & vectors from the previous sealed generation under matching embedding identity."""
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
        items, vectors = index.export_items_and_vectors()
        return items, vectors, "incremental-diff"
    except (ValueError, OSError, KeyError):
        return {}, {}, "previous-generation-unreadable"


def _try_delta_items(
    active_reader: KnowledgeReader,
    scope: ReadView,
    prev_commit: int,
    prev_items: dict[str, IndexItem],
) -> tuple[dict[str, IndexItem], int] | None:
    """Compute updated IndexItems strictly from commits in ``(prev_commit, commit_horizon]``.

    Returns ``(merged_items, delta_scanned_records)`` on success, or ``None`` when
    a full rebuild is required (e.g., ReviewedSameAs changes or evidence retractions).
    """
    changed_fn = getattr(active_reader, "changed_ids_since", None)
    if not callable(changed_fn):
        return None
    changed_eids, changed_rids, _changed_ev, requires_full = changed_fn(prev_commit)
    if requires_full:
        return None

    delta_eids: set[str] = set(changed_eids)
    delta_rids: set[str] = set(changed_rids)

    # Include any existing projected relations whose endpoints changed so retractions
    # and entity renames stay 100% consistent with a full rebuild.
    if delta_eids:
        for item in prev_items.values():
            if item.kind != "relation":
                continue
            src = item.metadata.get("source_id")
            dst = item.metadata.get("target_id")
            gid = item.metadata.get("graph_id")
            if isinstance(gid, str) and (src in delta_eids or dst in delta_eids):
                delta_rids.add(gid)
                if isinstance(src, str):
                    delta_eids.add(src)
                if isinstance(dst, str):
                    delta_eids.add(dst)

    affected_graph_ids = delta_eids | delta_rids
    if not affected_graph_ids:
        return dict(prev_items), 0

    delta_ctx = active_reader.read(
        ContextRequest(
            subject_id=_PROJECTION,
            scope=scope,
            query=KnowledgeQuery(
                entity_ids=tuple(sorted(delta_eids)),
                relationship_ids=tuple(sorted(delta_rids)),
            ),
        )
    )
    if delta_ctx.status != ResultStatus.COMPLETE or delta_ctx.gaps:
        return None

    # If any changed chunk/entity references an owner not yet in delta_eids, pull it too.
    missing_owners: set[str] = set()
    for ent in delta_ctx.entities:
        owner = ent.properties.to_dict().get("owner")
        if isinstance(owner, str) and owner and owner not in delta_eids:
            missing_owners.add(owner)
    if missing_owners:
        delta_eids.update(missing_owners)
        delta_ctx = active_reader.read(
            ContextRequest(
                subject_id=_PROJECTION,
                scope=scope,
                query=KnowledgeQuery(
                    entity_ids=tuple(sorted(delta_eids)),
                    relationship_ids=tuple(sorted(delta_rids)),
                ),
            )
        )
        if delta_ctx.status != ResultStatus.COMPLETE or delta_ctx.gaps:
            return None

    delta_projected = _project(delta_ctx)
    merged: dict[str, IndexItem] = {
        item_id: item
        for item_id, item in prev_items.items()
        if item.metadata.get("graph_id") not in affected_graph_ids
    }
    for item_id, (item, _rec) in delta_projected.items():
        merged[item_id] = item
    return merged, len(affected_graph_ids)


def _classify_item_diff(
    new_items: list[IndexItem],
    prev_items: dict[str, IndexItem],
    prev_vecs: dict[str, list[float]],
) -> tuple[dict[str, list[float]], list[str], list[str], list[str], list[str]]:
    prev_vectors: dict[str, tuple[str, list[float]]] = {
        item_id: (item.embedding_text or item.text, prev_vecs[item_id])
        for item_id, item in prev_items.items()
        if item_id in prev_vecs
    }
    prev_meta: dict[str, str] = {
        item_id: canonical_json(item.metadata) for item_id, item in prev_items.items()
    }
    text_vector_cache: dict[str, list[float]] = {}
    for _, (embed_text, vec) in prev_vectors.items():
        text_vector_cache.setdefault(embed_text, vec)

    precomputed: dict[str, list[float]] = {}
    added_ids: list[str] = []
    updated_ids: list[str] = []
    reembedded_ids: list[str] = []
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
    return precomputed, added_ids, updated_ids, reembedded_ids, deleted_ids


def run_incremental_sync(
    graph: GestaltGraphStore,
    index_dir: Path,
    scope: ReadView,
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
    recipe = read_view_recipe(scope.snapshot.graph_profile_fingerprint, scope.limits)
    if prev_entry is not None and (
        prev_entry.get("database_id") != scope.snapshot.database_id
        or prev_entry.get("read_view_recipe") != recipe
    ):
        prev_entry = None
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
                        and manifest.identity.scope_fingerprint == scope.fingerprint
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

        # 2. Load previous sealed generation (for delta sync + vector reuse).
        t_prepare = perf_counter()
        if force_rebuild:
            prev_items, prev_vecs, prev_reason = {}, {}, "forced-full-rebuild"
        else:
            prev_items, prev_vecs, prev_reason = _load_previous_generation(
                index_dir, prev_entry, config, embedder
            )

        delta_result: tuple[dict[str, IndexItem], int] | None = None
        can_delta = (
            not force_rebuild
            and prev_reason == "incremental-diff"
            and prev_entry is not None
            and isinstance(prev_commit, int)
            and 0 < prev_commit < commit_horizon
            and prev_entry.get("ontology_fingerprint") == ontology_fingerprint
            and str(prev_entry.get("valid_time") or "")
            <= scope.snapshot.point.valid_time.isoformat()
            and str(prev_entry.get("info_horizon") or "")
            <= scope.snapshot.point.info_horizon.isoformat()
        )

        prepared: PreparedGraphIndex | None = None
        delta_items: list[IndexItem] | None = None
        delta_identity: IndexIdentity | None = None
        scanned_rows = len(prev_items)

        if can_delta:
            if reader is not None:
                delta_result = _try_delta_items(reader, scope, prev_commit, prev_items)
            else:
                with GestaltReadSessionFactory(graph).open(scope) as session:
                    delta_result = _try_delta_items(session.reader, scope, prev_commit, prev_items)

        if delta_result is not None:
            merged_map, delta_scanned = delta_result
            delta_items = [merged_map[k] for k in sorted(merged_map)]
            scanned_rows = delta_scanned
            if vector_search_policy == "auto":
                resolved_vs: VectorSearch = (
                    "ann"
                    if len(delta_items) >= ann_threshold and len(delta_items) >= 2
                    else "exact"
                )
                if resolved_vs != config.vector_search:
                    config = config.model_copy(update={"vector_search": resolved_vs})
            delta_identity = IndexIdentity(
                scope_fingerprint=scope.fingerprint,
                projection_fingerprint=json_fingerprint(
                    [_PROJECTION, "delta-v1", [it.model_dump(mode="json") for it in delta_items]]
                ),
                dimension=config.dimension,
                embedding_fingerprint=config.embedding_fingerprint,
                vector_search=config.vector_search,
                configuration=config,
            )
            indexer = GraphHybridIndexer(
                config=config,
                backend=LanceDBHybridIndex,
                embedder=embedder,
            )
            owner = HybridVectorGraphStore(graph, index_dir, indexer)
            new_gen_id = delta_identity.generation_id
            reason = "delta-commit-sync"
        else:
            indexer = GraphHybridIndexer(
                config=config,
                backend=LanceDBHybridIndex,
                embedder=embedder,
            )
            owner = HybridVectorGraphStore(graph, index_dir, indexer)
            if reader is not None:
                prepared = indexer.prepare(reader)
            else:
                with GestaltReadSessionFactory(graph).open(scope) as session:
                    prepared = indexer.prepare(session.reader)

            if vector_search_policy == "auto":
                item_count = len(prepared.projected)
                resolved_vs = "ann" if item_count >= ann_threshold and item_count >= 2 else "exact"
                if resolved_vs != config.vector_search:
                    config = config.model_copy(update={"vector_search": resolved_vs})
                    indexer = GraphHybridIndexer(
                        config=config,
                        backend=LanceDBHybridIndex,
                        embedder=embedder,
                    )
                    owner = HybridVectorGraphStore(graph, index_dir, indexer)
                    updated_identity = prepared.identity.model_copy(
                        update={"vector_search": resolved_vs, "configuration": config}
                    )
                    prepared = PreparedGraphIndex(
                        updated_identity, prepared.projected, prepared.evidence
                    )
            new_gen_id = prepared.identity.generation_id
            reason = prev_reason
        prepare_ms = (perf_counter() - t_prepare) * 1000.0

        new_path = index_dir / new_gen_id.removeprefix("sha256:")
        if (index_dir / f"{new_gen_id.removeprefix('sha256:')}.retired").exists():
            raise StaleIndexError("target index generation is retired")

        # 3. Classify item-level diff and select reusable vectors (only under matching embedding config).
        t_diff = perf_counter()
        new_items = (
            delta_items
            if delta_items is not None
            else [item for item, _ in prepared.projected.values()]  # type: ignore[union-attr]
        )
        precomputed, added_ids, updated_ids, reembedded_ids, deleted_ids = _classify_item_diff(
            new_items, prev_items, prev_vecs
        )
        mode: SyncMode = (
            "incremental"
            if (
                not force_rebuild
                and prev_vecs
                and reason in ("incremental-diff", "delta-commit-sync")
            )
            else "full-rebuild"
        )
        diff_ms = (perf_counter() - t_diff) * 1000.0

        # 4. Stage & publish sealed generation (resume cleanly if already staged on disk before crash!).
        t_build = perf_counter()
        embed_calls_before = ledger.llm_requests
        if new_path.exists():
            if delta_identity is not None:
                LanceDBHybridIndex.open(new_path, delta_identity, embedder)
            else:
                assert prepared is not None
                indexer.open(new_path, prepared, ledger)
            reused_count = len(new_items)
            embedded_count = 0
            written_rows = 0
            reason = "resumed-existing-generation"
        else:
            if delta_identity is not None:
                from ..embeddings.budgeted import BudgetedEmbeddings

                LanceDBHybridIndex.build(
                    new_path,
                    delta_identity,
                    new_items,
                    BudgetedEmbeddings(embedder, ledger),
                    precomputed_vectors=precomputed or None,
                )
            else:
                assert prepared is not None
                indexer.build(new_path, prepared, ledger, precomputed_vectors=precomputed)
            reused_count = len(precomputed)
            embedded_count = len(new_items) - reused_count
            written_rows = len(new_items)
        build_ms = (perf_counter() - t_build) * 1000.0
        embed_calls = ledger.llm_requests - embed_calls_before

        entry: dict[str, Any] = {
            "generation_id": new_gen_id,
            "database_id": scope.snapshot.database_id,
            "read_view_recipe": recipe,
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
