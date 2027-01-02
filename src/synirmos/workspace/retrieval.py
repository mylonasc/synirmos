"""Hybrid indexing, ontology indexing, unified search, and retrieval helpers for KnowledgeBase."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from time import perf_counter
from typing import TYPE_CHECKING, Any, cast

from ..embeddings.hybrid import EmbeddingModel, ItemKind
from ..ontology import Ontology
from ..processing.ontology.hybrid_index import (
    OntologyHybridIndex,
    OntologyIndexBuildReport,
    OntologySearchHit,
    OntologyTermKind,
)
from ..processing.ontology.vocabulary import OntologySlice
from ..retrieval.context import RetrievalContext, RetrievalMode
from ..retrieval.local import (
    local_index_status,
    prune_local_indexes,
    retire_local_index,
    retrieve_local,
    sync_local_index,
)
from ..retrieval.subgraph import SubgraphPage, read_local_subgraph
from ..retrieval.unified_search import KnowledgeSearchService, TBoxExposureReceipt
from ..storage.index_sync import (
    ANN_AUTO_THRESHOLD,
    IndexStatus,
    PruneReport,
    VectorSearchPolicy,
)
from .progress import (
    ProgressCallback,
    ProgressPhase,
    ProgressUpdate,
    emit_progress,
    validate_progress_callback,
)

if TYPE_CHECKING:
    from .kb import KnowledgeBase


def sync_ontology_index(
    kb: KnowledgeBase,
    *,
    ontology: Ontology | None = None,
    embeddings: EmbeddingModel | None = None,
    vector_search: VectorSearchPolicy = "auto",
    ann_threshold: int = ANN_AUTO_THRESHOLD,
    include_retired: bool = False,
    force_rebuild: bool = False,
    on_progress: ProgressCallback | None = None,
) -> OntologyIndexBuildReport:
    """Build or reuse a standalone hybrid index for the workspace ontology."""
    validate_progress_callback(on_progress)
    target_ontology = kb._ontology if ontology is None else ontology
    if target_ontology is None:
        raise ValueError(
            "sync_ontology_index() requires an Ontology configured on KnowledgeBase "
            "or passed via ontology="
        )
    active_embedder = kb._embeddings if embeddings is None else embeddings
    if active_embedder is None:
        raise ValueError(
            "sync_ontology_index() requires an embedding model configured on KnowledgeBase "
            "or passed via embeddings="
        )
    if on_progress is None:
        with kb._sync_lock:
            index, report = OntologyHybridIndex.sync(
                kb._ontology_index_dir,
                target_ontology,
                embeddings=active_embedder,
                vector_search=vector_search,
                ann_threshold=ann_threshold,
                include_retired=include_retired,
                force_rebuild=force_rebuild,
            )
            if target_ontology is kb._ontology:
                kb._ontology_index_cache = index
            kb._last_ontology_sync = report
            return report

    t_start = perf_counter()
    emit_progress(
        on_progress,
        ProgressUpdate(
            operation="sync_ontology_index",
            phase="started",
            message="Starting ontology index sync",
        ),
    )

    def _on_stage(stage: str, done: int, total: int | None, message: str) -> None:
        emit_progress(
            on_progress,
            ProgressUpdate(
                operation="sync_ontology_index",
                phase=cast(ProgressPhase, stage),
                completed_items=done,
                processed_items=done,
                total_items=total,
                elapsed_ms=(perf_counter() - t_start) * 1000.0,
                message=message,
            ),
        )

    try:
        with kb._sync_lock:
            index, report = OntologyHybridIndex.sync(
                kb._ontology_index_dir,
                target_ontology,
                embeddings=active_embedder,
                vector_search=vector_search,
                ann_threshold=ann_threshold,
                include_retired=include_retired,
                force_rebuild=force_rebuild,
                on_stage=_on_stage,
            )
            if target_ontology is kb._ontology:
                kb._ontology_index_cache = index
            kb._last_ontology_sync = report
    except Exception as exc:
        emit_progress(
            on_progress,
            ProgressUpdate(
                operation="sync_ontology_index",
                phase="failed",
                elapsed_ms=(perf_counter() - t_start) * 1000.0,
                message=f"Failed: {exc}",
                error=f"{type(exc).__name__}: {exc}",
            ),
        )
        raise
    emit_progress(
        on_progress,
        ProgressUpdate(
            operation="sync_ontology_index",
            phase="completed",
            completed_items=report.total_terms,
            processed_items=report.total_terms,
            total_items=report.total_terms,
            elapsed_ms=(perf_counter() - t_start) * 1000.0,
            message=(
                f"Reused ontology index ({report.total_terms} term(s))"
                if report.reused
                else f"Built ontology index ({report.total_terms} term(s))"
            ),
        ),
    )
    return report


def ontology_index(
    kb: KnowledgeBase,
    *,
    ontology: Ontology | None = None,
    embeddings: EmbeddingModel | None = None,
) -> OntologyHybridIndex | None:
    """Reopen an existing synced ontology hybrid index without re-embedding."""
    target_ontology = kb._ontology if ontology is None else ontology
    if target_ontology is None or kb._root is None:
        return None
    active_embedder = kb._embeddings if embeddings is None else embeddings
    if (
        target_ontology is kb._ontology
        and embeddings is None
        and kb._ontology_index_cache is not None
        and kb._ontology_index_cache.ontology.fingerprint == target_ontology.fingerprint
    ):
        return kb._ontology_index_cache
    opened = OntologyHybridIndex.open_current(
        kb._ontology_index_dir,
        target_ontology,
        embeddings=active_embedder,
    )
    if opened is not None and target_ontology is kb._ontology and embeddings is None:
        kb._ontology_index_cache = opened
    return opened


def search_service(
    kb: KnowledgeBase,
    *,
    ontology_index: OntologyHybridIndex | None = None,
    embeddings: EmbeddingModel | None = None,
) -> KnowledgeSearchService:
    """Create a unified read-only hybrid + graph search service over TBox and ABox."""
    return KnowledgeSearchService.from_kb(
        kb,
        ontology_index=ontology_index,
        embeddings=embeddings,
    )


def search_ontology(
    kb: KnowledgeBase,
    query: str,
    *,
    top_k: int = 10,
    mode: str = "hybrid",
    kind: OntologyTermKind | None = None,
    branch: str | None = None,
    subset: str | None = None,
    namespace: str | None = None,
    expand_hops: int = 0,
    max_classes: int = 20,
    max_predicates: int = 8,
) -> tuple[tuple[OntologySearchHit, ...], OntologySlice | None, TBoxExposureReceipt]:
    """Convenience wrapper around :meth:`KnowledgeSearchService.search_ontology`."""
    return search_service(kb).search_ontology(
        query,
        top_k=top_k,
        mode=mode,  # type: ignore[arg-type]
        kind=kind,
        branch=branch,
        subset=subset,
        namespace=namespace,
        expand_hops=expand_hops,
        max_classes=max_classes,
        max_predicates=max_predicates,
    )


def index_ready(kb: KnowledgeBase) -> bool:
    """Whether the current view has a ready, unretired LanceDB generation."""
    if kb._root is None:
        return False
    return index_status(kb).ready


def index_status(
    kb: KnowledgeBase,
    *,
    as_of: datetime | None = None,
    valid_time: datetime | None = None,
    info_horizon: datetime | None = None,
) -> IndexStatus:
    """Inspect index readiness without mutating files or invoking the embedding model."""
    return local_index_status(
        kb._graph,
        kb._index_dir,
        embedder=kb._embeddings,
        ontology_fingerprint=None if kb._ontology is None else kb._ontology.fingerprint,
        as_of=as_of,
        valid_time=valid_time,
        info_horizon=info_horizon,
    )


def retire_index(kb: KnowledgeBase, generation_id: str) -> None:
    """Logically retire a generation (fail closed even after reopen; files preserved)."""
    retire_local_index(kb._index_dir, generation_id)


def prune_retired_indexes(kb: KnowledgeBase) -> PruneReport:
    """Reclaim disk space for retired generations not referenced by active pins."""
    with kb._sync_lock:
        return prune_local_indexes(kb._index_dir)


def sync_index(
    kb: KnowledgeBase,
    *,
    as_of: datetime | None = None,
    valid_time: datetime | None = None,
    info_horizon: datetime | None = None,
    force_rebuild: bool = False,
    retire_previous: bool = False,
    prune_retired: bool = False,
    vector_search: VectorSearchPolicy = "exact",
    ann_threshold: int = ANN_AUTO_THRESHOLD,
    on_progress: ProgressCallback | None = None,
) -> str:
    """Incrementally sync or rebuild a sealed LanceDB generation; returns generation_id."""
    validate_progress_callback(on_progress)
    if on_progress is None:
        with kb._sync_lock:
            report = sync_local_index(
                kb._graph,
                kb._index_dir,
                embedder=kb._embeddings,
                ontology_fingerprint=None if kb._ontology is None else kb._ontology.fingerprint,
                as_of=as_of,
                valid_time=valid_time,
                info_horizon=info_horizon,
                force_rebuild=force_rebuild,
                retire_previous=retire_previous,
                prune_retired=prune_retired,
                vector_search=vector_search,
                ann_threshold=ann_threshold,
            )
            kb._last_sync = report
            return report.generation_id

    t_start = perf_counter()
    emit_progress(
        on_progress,
        ProgressUpdate(
            operation="sync_index",
            phase="started",
            message="Starting index sync",
        ),
    )

    def _on_stage(stage: str, done: int, total: int | None, message: str) -> None:
        emit_progress(
            on_progress,
            ProgressUpdate(
                operation="sync_index",
                phase=cast(ProgressPhase, stage),
                completed_items=done,
                processed_items=done,
                total_items=total,
                elapsed_ms=(perf_counter() - t_start) * 1000.0,
                message=message,
            ),
        )

    try:
        with kb._sync_lock:
            report = sync_local_index(
                kb._graph,
                kb._index_dir,
                embedder=kb._embeddings,
                ontology_fingerprint=None if kb._ontology is None else kb._ontology.fingerprint,
                as_of=as_of,
                valid_time=valid_time,
                info_horizon=info_horizon,
                force_rebuild=force_rebuild,
                retire_previous=retire_previous,
                prune_retired=prune_retired,
                vector_search=vector_search,
                ann_threshold=ann_threshold,
                on_stage=_on_stage,
            )
            kb._last_sync = report
    except Exception as exc:
        emit_progress(
            on_progress,
            ProgressUpdate(
                operation="sync_index",
                phase="failed",
                elapsed_ms=(perf_counter() - t_start) * 1000.0,
                message=f"Failed: {exc}",
                error=f"{type(exc).__name__}: {exc}",
            ),
        )
        raise
    emit_progress(
        on_progress,
        ProgressUpdate(
            operation="sync_index",
            phase="completed",
            completed_items=report.written_rows,
            processed_items=report.written_rows,
            total_items=report.written_rows,
            elapsed_ms=(perf_counter() - t_start) * 1000.0,
            message=(
                f"Index sync {report.mode} "
                f"({report.written_rows} written, {report.embedded_items} embedded, "
                f"{report.reused_vectors} reused)"
            ),
        ),
    )
    return report.generation_id


def retrieve(
    kb: KnowledgeBase,
    query: str = "",
    *,
    mode: RetrievalMode = "hybrid",
    top_k: int = 5,
    hops: int = 1,
    fanout: int = 10,
    max_tokens: int | None = None,
    as_of: datetime | None = None,
    valid_time: datetime | None = None,
    info_horizon: datetime | None = None,
    seed_kinds: tuple[ItemKind, ...] = ("chunk", "entity", "relation"),
    entity_ids: Iterable[str] | None = None,
    relationship_ids: Iterable[str] | None = None,
    labels: Iterable[str] | None = None,
    predicates: Iterable[str] | None = None,
    relations: Iterable[str] | None = None,
    filters: Mapping[str, Any] | None = None,
    seed_filters: Mapping[str, Any] | None = None,
    entity_types: Iterable[str] | None = None,
    include_subclasses: bool = True,
    reasoning: bool = False,
    max_inferences: int = 100,
    max_reasoning_steps: int = 3,
    candidate_k: int | None = None,
    passage_budget_ratio: float = 0.35,
) -> RetrievalContext:
    """Retrieve bounded, cited context across lexical, vector, hybrid, or graph modes."""
    return retrieve_local(
        kb._graph,
        kb._index_dir,
        query,
        mode=mode,
        embedder=kb._embeddings,
        ontology_fingerprint=None if kb._ontology is None else kb._ontology.fingerprint,
        ontology_release=None if kb._ontology is None else kb._ontology._release,
        top_k=top_k,
        hops=hops,
        fanout=fanout,
        max_tokens=max_tokens,
        as_of=as_of,
        valid_time=valid_time,
        info_horizon=info_horizon,
        seed_kinds=seed_kinds,
        entity_ids=entity_ids,
        relationship_ids=relationship_ids,
        labels=labels,
        predicates=predicates,
        relations=relations,
        filters=filters,
        seed_filters=seed_filters,
        entity_types=entity_types,
        include_subclasses=include_subclasses,
        reasoning=reasoning,
        max_inferences=max_inferences,
        max_reasoning_steps=max_reasoning_steps,
        candidate_k=candidate_k,
        passage_budget_ratio=passage_budget_ratio,
    )


def subgraph(
    kb: KnowledgeBase,
    *,
    document_id: str | None = None,
    revision_id: str | None = None,
    filters: Mapping[str, Any] | None = None,
    entity_types: Iterable[str] | None = None,
    include_subclasses: bool = True,
    labels: Iterable[str] | None = None,
    predicates: Iterable[str] | None = None,
    seed_entity_ids: Iterable[str] | None = None,
    query: str | None = None,
    query_mode: RetrievalMode = "graph",
    top_k: int = 10,
    hops: int = 1,
    fanout: int = 25,
    include_structure: bool = False,
    include_evidence: bool = True,
    limit: int = 100,
    max_edges: int = 250,
    cursor: str | None = None,
    as_of: datetime | None = None,
    valid_time: datetime | None = None,
    info_horizon: datetime | None = None,
) -> SubgraphPage:
    """Read a scoped, deterministically paginated subgraph slice with bounded work."""
    return read_local_subgraph(
        kb._graph,
        kb._index_dir,
        embedder=kb._embeddings,
        ontology_fingerprint=None if kb._ontology is None else kb._ontology.fingerprint,
        ontology_release=None if kb._ontology is None else kb._ontology._release,
        document_id=document_id,
        revision_id=revision_id,
        filters=filters,
        entity_types=entity_types,
        include_subclasses=include_subclasses,
        labels=labels,
        predicates=predicates,
        seed_entity_ids=seed_entity_ids,
        query=query,
        query_mode=query_mode,
        top_k=top_k,
        hops=hops,
        fanout=fanout,
        include_structure=include_structure,
        include_evidence=include_evidence,
        limit=limit,
        max_edges=max_edges,
        cursor=cursor,
        as_of=as_of,
        valid_time=valid_time,
        info_horizon=info_horizon,
    )
