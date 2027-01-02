"""Unified local retrieval (lexical, vector, hybrid, graph), filters, and bounded reasoning."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any

from ..core.budgets import BudgetLedger
from ..core.context import ContextRequest, EvidenceRecord, KnowledgeQuery, ResultStatus
from ..core.graph import EntityRecord, ReadView, RelationshipRecord, SnapshotPin
from ..core.limits import ReadLimitError, ReadLimits
from ..core.logging import get_logger, log_stage
from ..core.models import Budgets
from ..core.ports.knowledge import KnowledgeReader
from ..core.primitives import ensure_utc
from ..core.temporal import ReadPoint
from ..embeddings.hybrid import (
    EmbeddingModel,
    IndexerConfig,
    ItemKind,
    SearchMode,
    VectorSearch,
    embedder_dimension,
    indexer_config_for,
)
from ..processing.ontology.models import OntologyRelease
from ..storage.backends.gestaltdb import GestaltGraphStore
from ..storage.document import LOCAL_READ_PROFILE_FINGERPRINT
from ..storage.hybrid import ScopedGraphCandidates, StaleIndexError
from ..storage.index_sync import (
    ANN_AUTO_THRESHOLD,
    IndexStatus,
    PruneReport,
    SyncReport,
    VectorSearchPolicy,
    inspect_index_status,
    prune_retired_generations,
    read_view_recipe,
    retire_local_generation,
    run_incremental_sync,
)
from ..storage.readers import GestaltReadSessionFactory, current_commit
from .common import positive_edge
from .context import (
    RetrievalContext,
    RetrievalMode,
    RetrievedEntity,
    RetrievedInference,
    RetrievedPassage,
    RetrievedRelation,
    assemble_context,
    build_citations,
    display_name,
)
from .filters import CompiledFilter, combine_callbacks, combine_sql, compile_filter
from .graph_hybrid import (
    DEFAULT_PROJECTION,
    GraphCandidate,
    GraphHybridIndexer,
    GraphLink,
    evidence_filter_metadata,
    record_filter_metadata,
)
from .indexed import IndexedRetrievalError
from .reasoning import (
    ReasoningPlan,
    ResolvedEntityTypes,
    compile_reasoning_plan,
    derive_inferences,
    resolve_entity_types,
)

LOCAL_RETRIEVAL_READ_LIMITS = ReadLimits(
    max_results=100_000,
    max_output_bytes=256 * 1024 * 1024,
)
_LOGGER = get_logger(__name__)
_PINS_FILE = "pins.json"
_PENDING_FILE = "pending.json"
_VALID_MODES: frozenset[str] = frozenset({"lexical", "vector", "hybrid", "graph"})
_VALID_SEED_KINDS: frozenset[str] = frozenset({"chunk", "entity", "relation"})
_NON_SUPPORT_FILTER_FIELDS: frozenset[str] = frozenset({"ontology_class", "labels", "predicate"})
_SUPPORT_ISOLATION_FIELDS: frozenset[str] = frozenset(
    {
        "project",
        "repository",
        "path",
        "language",
        "author",
        "source_kind",
        "date",
        "source_instance",
    }
)
_INTERNAL_LABELS: frozenset[str] = frozenset(
    {
        "Evidence",
        "EnrichmentObservation",
        "LocalOntologyDefinition",
        "LocalOntologyDefinitionChunk",
        "OntologyRelease",
        "OntologyClass",
        "OntologyProperty",
        "OntologyArtifact",
        "OntologyBundle",
        "OntologyBundleChunk",
        "RulePack",
        "WorldAccessibility",
    }
)
_SKIP_GRAPH_PREDICATES: frozenset[str] = frozenset({"NEXT_CHUNK"})


class _LexicalOnlyEmbedder:
    """Fail-closed placeholder used only when opening a sealed index in lexical BM25 mode."""

    def embed_documents(self, texts: list[str], /) -> list[list[float]]:
        raise RuntimeError("Lexical BM25 retrieval cannot invoke document embeddings")

    def embed_query(self, text: str, /) -> list[float]:
        raise RuntimeError("Lexical BM25 retrieval cannot invoke query embeddings")


@dataclass(frozen=True)
class LocalPin:
    point: ReadPoint
    is_historical: bool


@dataclass(frozen=True)
class _QueryPlan:
    global_filter: CompiledFilter
    support_filter: CompiledFilter
    seed_filter: CompiledFilter
    entity_types: ResolvedEntityTypes | None
    entity_type_sql: str | None
    requested_predicates: tuple[str, ...] | None
    reasoning_plan: ReasoningPlan | None
    max_inferences: int
    max_reasoning_steps: int

    @property
    def fetch_forward(self) -> tuple[str, ...] | None:
        if self.reasoning_plan is not None:
            return self.reasoning_plan.fetch_forward
        return self.requested_predicates

    @property
    def fetch_reverse(self) -> tuple[str, ...] | None:
        if self.reasoning_plan is not None:
            return self.reasoning_plan.fetch_reverse
        return self.requested_predicates


@dataclass
class _Selection:
    """Shared accumulator for selected chunks, entities, relations, and provenance."""

    chunk_ids: list[str] = field(default_factory=list)
    chunk_scores: dict[str, float] = field(default_factory=dict)
    chunk_why: dict[str, str] = field(default_factory=dict)
    entity_ids: set[str] = field(default_factory=set)
    entity_scores: dict[str, float] = field(default_factory=dict)
    entity_why: dict[str, str] = field(default_factory=dict)
    edge_ids: list[str] = field(default_factory=list)
    edge_scores: dict[str, float] = field(default_factory=dict)
    edge_hop: dict[str, int] = field(default_factory=dict)
    edge_why: dict[str, str] = field(default_factory=dict)

    def add_chunk(self, chunk_id: str, why: str, score: float | None = None) -> None:
        if chunk_id not in self.chunk_ids:
            self.chunk_ids.append(chunk_id)
        self.chunk_why.setdefault(chunk_id, why)
        if score is not None:
            self.chunk_scores[chunk_id] = score

    def add_entity(self, entity_id: str, why: str, score: float | None = None) -> None:
        self.entity_ids.add(entity_id)
        if score is not None:
            self.entity_scores[entity_id] = score
            self.entity_why[entity_id] = why
        else:
            self.entity_why.setdefault(entity_id, why)

    def add_edge(self, edge_id: str, hop: int, why: str, score: float | None = None) -> None:
        if edge_id not in self.edge_hop:
            self.edge_ids.append(edge_id)
            self.edge_hop[edge_id] = hop
            self.edge_why[edge_id] = why
        if score is not None:
            self.edge_scores[edge_id] = score


def resolve_read_point(
    *,
    as_of: datetime | None = None,
    valid_time: datetime | None = None,
    info_horizon: datetime | None = None,
) -> LocalPin:
    """Resolve explicit current or historical validity/knowledge pins."""
    if as_of is not None and (valid_time is not None or info_horizon is not None):
        raise ValueError("Pass either as_of or valid_time/info_horizon, not both")
    if as_of is not None:
        instant = ensure_utc(as_of)
        return LocalPin(ReadPoint(valid_time=instant, info_horizon=instant), True)
    now = datetime.now(UTC)
    if valid_time is not None or info_horizon is not None:
        vt = ensure_utc(valid_time) if valid_time is not None else now
        ih = ensure_utc(info_horizon) if info_horizon is not None else now
        return LocalPin(ReadPoint(valid_time=vt, info_horizon=ih), True)
    return LocalPin(ReadPoint(valid_time=now, info_horizon=now), False)


def _entity_types_sql(resolved: ResolvedEntityTypes | None) -> str | None:
    if resolved is None:
        return None
    parts: list[str] = []
    if resolved.class_ids:
        quoted = ", ".join("'" + cid.replace("'", "''") + "'" for cid in resolved.class_ids)
        parts.append(f"col_ontology_class IN ({quoted})")
    for lbl in resolved.labels:
        escaped = "'" + lbl.replace("'", "''") + "'"
        parts.append(f"array_has(col_labels, {escaped})")
    return "(" + " OR ".join(parts) + ")" if parts else "FALSE"


def _relation_sql(predicates: tuple[str, ...] | None) -> str:
    if predicates is None:
        return "is_positive = true"
    if not predicates:
        return "FALSE"
    quoted = ", ".join("'" + p.replace("'", "''") + "'" for p in predicates)
    return f"is_positive = true AND col_predicate IN ({quoted})"


def _matches_entity_types(entity: EntityRecord, resolved: ResolvedEntityTypes | None) -> bool:
    if resolved is None:
        return True
    props = entity.properties.to_dict()
    ont_cls = props.get("ontology_class") or props.get("class_id")
    if isinstance(ont_cls, str) and ont_cls in resolved.class_ids:
        return True
    return bool(set(entity.labels).intersection(resolved.labels))


def _support_only_filter(global_filter: CompiledFilter) -> CompiledFilter:
    clauses = tuple(c for c in global_filter.clauses if c.field not in _NON_SUPPORT_FILTER_FIELDS)
    return CompiledFilter(clauses=clauses, sql_predicate=None, residual_clauses=clauses)


def _build_query_plan(
    *,
    ontology_release: OntologyRelease | None,
    predicates: Iterable[str] | None,
    relations: Iterable[str] | None,
    filters: Mapping[str, Any] | None,
    seed_filters: Mapping[str, Any] | None,
    entity_types: Iterable[str] | None,
    include_subclasses: bool,
    reasoning: bool,
    max_inferences: int,
    max_reasoning_steps: int,
) -> _QueryPlan:
    if predicates is not None and relations is not None:
        raise ValueError("Pass either relations or predicates, not both")
    if reasoning and ontology_release is None:
        raise ValueError(
            "reasoning=True requires an Ontology configured on KnowledgeBase.open(..., ontology=...)"
        )
    if type(max_inferences) is not int or max_inferences < 1:
        raise ValueError("max_inferences must be a positive integer")
    if type(max_reasoning_steps) is not int or max_reasoning_steps < 1:
        raise ValueError("max_reasoning_steps must be a positive integer")

    global_filter = compile_filter(filters)
    seed_filter = compile_filter(seed_filters)
    resolved_types = (
        resolve_entity_types(
            tuple(entity_types), ontology_release, include_subclasses=include_subclasses
        )
        if entity_types is not None
        else None
    )
    raw_rels = (
        tuple(relations)
        if relations is not None
        else (tuple(predicates) if predicates is not None else None)
    )
    reasoning_plan: ReasoningPlan | None = None
    requested_predicates: tuple[str, ...] | None = raw_rels
    if ontology_release is not None and (reasoning or raw_rels is not None):
        compiled = compile_reasoning_plan(ontology_release, requested_relations=raw_rels)
        requested_predicates = compiled.requested_predicates
        if reasoning:
            reasoning_plan = compiled
    return _QueryPlan(
        global_filter=global_filter,
        support_filter=_support_only_filter(global_filter),
        seed_filter=seed_filter,
        entity_types=resolved_types,
        entity_type_sql=_entity_types_sql(resolved_types),
        requested_predicates=requested_predicates,
        reasoning_plan=reasoning_plan,
        max_inferences=max_inferences,
        max_reasoning_steps=max_reasoning_steps,
    )


def _embedder_dimension(embedder: EmbeddingModel, *, fallback: int | None = None) -> int:
    return embedder_dimension(embedder, fallback=fallback)


def _embedder_config(
    embedder: EmbeddingModel,
    *,
    fallback_dimension: int | None = None,
    vector_search: VectorSearch = "exact",
) -> IndexerConfig:
    return indexer_config_for(
        embedder,
        projection=DEFAULT_PROJECTION,
        fallback_dimension=fallback_dimension,
        vector_search=vector_search,
    )


def local_read_view(pin: SnapshotPin) -> ReadView:
    return ReadView(snapshot=pin, limits=LOCAL_RETRIEVAL_READ_LIMITS)


def _local_read_view_recipe() -> str:
    return read_view_recipe(LOCAL_READ_PROFILE_FINGERPRINT, LOCAL_RETRIEVAL_READ_LIMITS)


def _local_view(
    graph: GestaltGraphStore,
    point: ReadPoint,
    *,
    through_commit: int | None = None,
    limits: ReadLimits = LOCAL_RETRIEVAL_READ_LIMITS,
) -> ReadView:
    pin = GestaltReadSessionFactory(graph).pin(
        point=point,
        graph_profile_fingerprint=LOCAL_READ_PROFILE_FINGERPRINT,
        through_commit=through_commit,
    )
    return ReadView(snapshot=pin, limits=limits)


def _load_pins(index_dir: Path) -> dict[str, Any]:
    path = index_dir / _PINS_FILE
    if not path.is_file():
        return {"schema_version": 1, "current": None, "historical": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def _save_pins(index_dir: Path, data: dict[str, Any]) -> None:
    index_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = index_dir / _PINS_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def _historical_key(point: ReadPoint) -> str:
    return f"{point.valid_time.isoformat()}|{point.info_horizon.isoformat()}"


def _sync_budget() -> BudgetLedger:
    return BudgetLedger(
        Budgets(
            max_llm_requests=1_000,
            max_llm_input_tokens=10_000_000,
            max_text_bytes=128 * 1024 * 1024,
        )
    )


def local_index_status(
    graph: GestaltGraphStore,
    index_dir: Path,
    *,
    embedder: EmbeddingModel | None,
    ontology_fingerprint: str | None,
    as_of: datetime | None = None,
    valid_time: datetime | None = None,
    info_horizon: datetime | None = None,
) -> IndexStatus:
    """Inspect index readiness without mutating files or calling the embedding model."""
    local_pin = resolve_read_point(as_of=as_of, valid_time=valid_time, info_horizon=info_horizon)
    pins = _load_pins(index_dir)
    hkey = _historical_key(local_pin.point) if local_pin.is_historical else None
    entry = (
        (pins.get("historical") or {}).get(hkey) if local_pin.is_historical else pins.get("current")
    )
    emb_fp: str | None = None
    if embedder is not None:
        saved_dim = None
        if isinstance(entry, dict) and isinstance(entry.get("indexer_config"), dict):
            saved_dim = entry["indexer_config"].get("dimension")
        # Never call embedder.embed_query during read-only status inspection.
        has_dim = any(
            type(getattr(embedder, attr, None)) is int and getattr(embedder, attr) > 0
            for attr in ("dimension", "dimensions")
        )
        if has_dim or saved_dim is not None:
            emb_fp = _embedder_config(embedder, fallback_dimension=saved_dim).embedding_fingerprint
    return inspect_index_status(
        graph,
        index_dir,
        pins,
        point=local_pin.point,
        is_historical=local_pin.is_historical,
        historical_key=hkey,
        ontology_fingerprint=ontology_fingerprint,
        embedder_fingerprint=emb_fp,
        read_view_recipe_fingerprint=_local_read_view_recipe(),
    )


def _load_pending(index_dir: Path) -> dict[str, Any] | None:
    path = index_dir / _PENDING_FILE
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _save_pending(index_dir: Path, data: dict[str, Any]) -> None:
    index_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = index_dir / _PENDING_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def _clear_pending(index_dir: Path) -> None:
    path = index_dir / _PENDING_FILE
    if path.exists():
        path.unlink(missing_ok=True)


def sync_local_index(
    graph: GestaltGraphStore,
    index_dir: Path,
    *,
    embedder: EmbeddingModel | None,
    ontology_fingerprint: str | None,
    as_of: datetime | None = None,
    valid_time: datetime | None = None,
    info_horizon: datetime | None = None,
    force_rebuild: bool = False,
    retire_previous: bool = False,
    prune_retired: bool = False,
    vector_search: VectorSearchPolicy = "exact",
    ann_threshold: int = ANN_AUTO_THRESHOLD,
    on_stage: Callable[[str, int, int | None, str], None] | None = None,
) -> SyncReport:
    """Incrementally synchronize or rebuild a sealed LanceDB generation for the requested pin."""
    if embedder is None:
        raise ValueError(
            "sync_index requires embeddings configured on KnowledgeBase.open(..., embeddings=...)"
        )
    if vector_search not in ("exact", "ann", "auto"):
        raise ValueError("vector_search must be 'exact', 'ann', or 'auto'")
    if type(ann_threshold) is not int or ann_threshold < 2:
        raise ValueError("ann_threshold must be an integer >= 2")
    initial_vs: VectorSearch = "exact" if vector_search == "auto" else vector_search
    local_pin = resolve_read_point(as_of=as_of, valid_time=valid_time, info_horizon=info_horizon)
    config = _embedder_config(embedder, vector_search=initial_vs)
    pins = _load_pins(index_dir)
    hkey = _historical_key(local_pin.point) if local_pin.is_historical else None
    prev_entry = (
        (pins.get("historical") or {}).get(hkey) if local_pin.is_historical else pins.get("current")
    )

    # Fast no-op check BEFORE opening a temporal read view (avoids full commit scan when unchanged).
    active_point = local_pin.point
    view_recipe = _local_read_view_recipe()
    head = current_commit(graph, active_point, LOCAL_READ_PROFILE_FINGERPRINT)
    if (
        not force_rebuild
        and prev_entry is not None
        and prev_entry.get("database_id") == graph.database_id
        and prev_entry.get("read_view_recipe") == view_recipe
        and prev_entry.get("commit_horizon") == head
        and prev_entry.get("ontology_fingerprint") == ontology_fingerprint
        and prev_entry.get("embedder_fingerprint") == config.embedding_fingerprint
        and isinstance(prev_entry.get("generation_id"), str)
    ):
        prev_gen_id = prev_entry["generation_id"]
        prev_key = prev_gen_id.removeprefix("sha256:")
        prev_path = index_dir / prev_key
        if prev_path.is_dir() and not (index_dir / f"{prev_key}.retired").exists():
            from ..integrations.lancedb import LanceDBHybridIndex

            try:
                manifest = LanceDBHybridIndex.describe(prev_path)
                expected_cfg = (
                    config.model_copy(update={"vector_search": manifest.identity.vector_search})
                    if vector_search == "auto"
                    else config
                )
                if (
                    manifest.identity.generation_id == prev_gen_id
                    and manifest.identity.scope_fingerprint == prev_entry.get("scope_fingerprint")
                    and manifest.identity.configuration == expected_cfg
                ):
                    LanceDBHybridIndex.open(prev_path, manifest.identity, embedder)
                    if not local_pin.is_historical:
                        _clear_pending(index_dir)
                    if prune_retired:
                        prune_retired_generations(index_dir, pins)
                    storage_bytes = sum(
                        item.stat().st_size for item in prev_path.rglob("*") if item.is_file()
                    )
                    report = SyncReport(
                        generation_id=prev_gen_id,
                        previous_generation_id=prev_gen_id,
                        mode="noop",
                        commit_horizon=head,
                        previous_commit_horizon=head,
                        added_ids=(),
                        updated_ids=(),
                        deleted_ids=(),
                        reembedded_ids=(),
                        reused_vectors=0,
                        embedded_items=0,
                        embed_calls=0,
                        scanned_rows=0,
                        written_rows=0,
                        storage_bytes=storage_bytes,
                        reason="already-up-to-date",
                        vector_search=manifest.identity.vector_search,
                    )
                    with log_stage("kb.sync_index", commit=head, force_rebuild=force_rebuild):
                        _LOGGER.info(
                            "Index sync noop in 0.0ms (reason=already-up-to-date, bytes=%d)",
                            storage_bytes,
                        )
                    return report
            except (ValueError, OSError):
                pass

    # Resume an interrupted current-view sync at its exact pinned point so already-staged
    # sealed generations recover with zero duplicate writes and zero extra embeddings.
    if not local_pin.is_historical and not force_rebuild:
        pending = _load_pending(index_dir)
        if (
            isinstance(pending, dict)
            and pending.get("database_id") == graph.database_id
            and pending.get("read_view_recipe") == view_recipe
            and pending.get("commit_horizon") == head
            and pending.get("ontology_fingerprint") == ontology_fingerprint
            and pending.get("embedder_fingerprint") == config.embedding_fingerprint
            and pending.get("vector_search") == vector_search
        ):
            active_point = ReadPoint(
                valid_time=datetime.fromisoformat(pending["valid_time"]),
                info_horizon=datetime.fromisoformat(pending["info_horizon"]),
            )
        else:
            _save_pending(
                index_dir,
                {
                    "database_id": graph.database_id,
                    "read_view_recipe": view_recipe,
                    "commit_horizon": head,
                    "valid_time": active_point.valid_time.isoformat(),
                    "info_horizon": active_point.info_horizon.isoformat(),
                    "ontology_fingerprint": ontology_fingerprint,
                    "embedder_fingerprint": config.embedding_fingerprint,
                    "vector_search": vector_search,
                },
            )

    def _publish(entry: dict[str, Any]) -> None:
        if local_pin.is_historical:
            assert hkey is not None
            pins.setdefault("historical", {})[hkey] = entry
        else:
            pins["current"] = entry
        _save_pins(index_dir, pins)
        if not local_pin.is_historical:
            _clear_pending(index_dir)

    # Pin and open in a SINGLE native temporal view to eliminate duplicate commit scans.
    with GestaltReadSessionFactory(graph).open_pinned(
        point=active_point,
        graph_profile_fingerprint=LOCAL_READ_PROFILE_FINGERPRINT,
        scope_builder=local_read_view,
    ) as session:
        _, report = run_incremental_sync(
            graph,
            index_dir,
            session.scope,
            config,
            embedder,
            _sync_budget(),
            prev_entry=prev_entry,
            ontology_fingerprint=ontology_fingerprint,
            force_rebuild=force_rebuild,
            retire_previous=retire_previous,
            prune_retired=prune_retired,
            vector_search_policy=vector_search,
            ann_threshold=ann_threshold,
            reader=session.reader,
            pins_for_prune=pins,
            publish_hook=_publish,
            on_stage=on_stage,
        )
    if not local_pin.is_historical and report.mode == "noop":
        _clear_pending(index_dir)
    return report


def retire_local_index(index_dir: Path, generation_id: str) -> None:
    """Logically retire a local generation (fail closed even after restart)."""
    retire_local_generation(index_dir, generation_id)


def prune_local_indexes(index_dir: Path) -> PruneReport:
    """Reclaim disk space for retired local generations not referenced by active pins."""
    return prune_retired_generations(index_dir, _load_pins(index_dir))


class _Hydrator:
    """Hydrate explicit graph records by ID at the pinned reader with version checks."""

    def __init__(self, reader: KnowledgeReader) -> None:
        self._reader = reader
        self.scope = reader.scope
        self.entities: dict[str, EntityRecord] = {}
        self.edges: dict[str, RelationshipRecord] = {}
        self.evidence: dict[str, EvidenceRecord] = {}
        self.hydrated_records: int = 0

    def hydrate(self, node_ids: Iterable[str] = (), links: Iterable[GraphLink] = ()) -> None:
        link_tuple = tuple(links)
        pending_edges = tuple(link for link in link_tuple if link.relationship_id not in self.edges)
        pending_nodes = set(node_ids) - self.entities.keys()
        if pending_nodes or pending_edges:
            request_entity_ids = tuple(
                sorted(
                    pending_nodes
                    | {ep for link in pending_edges for ep in (link.source_id, link.target_id)}
                )
            )
            request = ContextRequest(
                subject_id="retrieval:local",
                scope=self.scope,
                query=KnowledgeQuery(
                    entity_ids=request_entity_ids,
                    relationship_ids=tuple(link.relationship_id for link in pending_edges),
                ),
            )
            result = self._reader.read(request)
            if result.request != request:
                raise IndexedRetrievalError("reader returned a different selection")
            if result.status != ResultStatus.COMPLETE or result.gaps:
                raise ReadLimitError("local retrieval requires a complete selected read")
            for ent in result.entities:
                if ent.entity_id not in self.entities:
                    self.hydrated_records += 1
                self.entities[ent.entity_id] = ent
            for rel in result.relationships:
                if rel.relationship_id not in self.edges:
                    self.hydrated_records += 1
                self.edges[rel.relationship_id] = rel
            for ev in result.evidence:
                self.evidence[ev.evidence_id] = ev
        for link in link_tuple:
            edge = self.edges.get(link.relationship_id)
            if edge is None or (
                edge.version_id,
                edge.source_id,
                edge.target_id,
                edge.predicate_id,
            ) != (link.version_id, link.source_id, link.target_id, link.predicate_id):
                raise IndexedRetrievalError("candidate edge differs from the pinned graph record")


def _rank_reason(mode: SearchMode, channel: str, hit: GraphCandidate) -> str:
    parts: list[str] = []
    if hit.lexical_rank is not None:
        parts.append(
            f"bm25 #{hit.lexical_rank}" if mode == "lexical" else f"lexical #{hit.lexical_rank}"
        )
    if hit.vector_rank is not None:
        parts.append(
            f"cosine #{hit.vector_rank}" if mode == "vector" else f"vector #{hit.vector_rank}"
        )
    detail = f" ({', '.join(parts)})" if parts else ""
    return f"{mode} {channel} hit{detail}"


def _passage_locator(
    entity: EntityRecord, citation_ids: tuple[str, ...], citations: dict
) -> str | None:
    props = entity.properties.to_dict()
    for key in ("locator", "path", "qualname", "heading", "key", "source_key"):
        val = props.get(key)
        if isinstance(val, str) and val.strip():
            return val
    for cid in citation_ids:
        cite = citations.get(cid)
        if cite is not None and cite.locator:
            return cite.locator
    return None


def _record_passes_global(
    record: EntityRecord | RelationshipRecord,
    evidence_map: dict[str, EvidenceRecord],
    plan: _QueryPlan,
    *,
    owner_props: list[dict] | None = None,
) -> bool:
    if plan.global_filter.is_empty:
        return True
    return plan.global_filter.matches(
        record_filter_metadata(record, evidence_map, owner_props=owner_props)
    )


def _evidence_passes_support_filter(ev: EvidenceRecord, support_filter: CompiledFilter) -> bool:
    if support_filter.is_empty:
        return True
    ev_meta = evidence_filter_metadata(ev)
    for clause in support_filter.clauses:
        if clause.field in _SUPPORT_ISOLATION_FIELDS or clause.field in ev_meta:
            if not CompiledFilter((clause,), None, (clause,)).matches(ev_meta):
                return False
    return True


def _visible_evidence_map(
    evidence_map: dict[str, EvidenceRecord],
    plan: _QueryPlan,
) -> dict[str, EvidenceRecord]:
    if plan.support_filter.is_empty:
        return evidence_map
    return {
        ev_id: ev
        for ev_id, ev in evidence_map.items()
        if _evidence_passes_support_filter(ev, plan.support_filter)
    }


def _materialize_context_items(
    sel: _Selection,
    admitted_chunks: list[str],
    output_entity_ids: set[str],
    output_edges: list[RelationshipRecord],
    entities_map: dict[str, EntityRecord],
    citations_by_id: dict,
) -> tuple[list[RetrievedPassage], list[RetrievedEntity], list[RetrievedRelation]]:
    passages: list[RetrievedPassage] = []
    for cid in admitted_chunks:
        rec = entities_map[cid]
        props = rec.properties.to_dict()
        cids = tuple(ev for ev in rec.evidence_ids if ev in citations_by_id)
        owner = props.get("owner") or props.get("document_id")
        passages.append(
            RetrievedPassage(
                id=rec.entity_id,
                text=str(props.get("text", "")),
                owner_id=owner if isinstance(owner, str) else None,
                score=sel.chunk_scores.get(cid),
                why=sel.chunk_why.get(cid, "selected passage"),
                status=rec.visibility.approval.value,
                locator=_passage_locator(rec, cids, citations_by_id),
                citation_ids=cids,
                metadata={k: v for k, v in props.items() if k != "text"},
            )
        )
    entities = [
        RetrievedEntity(
            id=rec.entity_id,
            labels=rec.labels,
            name=display_name(rec),
            score=sel.entity_scores.get(eid),
            why=sel.entity_why.get(eid, "selected entity"),
            status=rec.visibility.approval.value,
            citation_ids=tuple(ev for ev in rec.evidence_ids if ev in citations_by_id),
            properties=rec.properties.to_dict(),
        )
        for eid in sorted(output_entity_ids)
        if (rec := entities_map[eid]) is not None
    ]
    relations = [
        RetrievedRelation(
            id=rel.relationship_id,
            source_id=rel.source_id,
            predicate=rel.predicate_id,
            target_id=rel.target_id,
            score=sel.edge_scores.get(rel.relationship_id),
            hop=sel.edge_hop.get(rel.relationship_id, 0),
            why=sel.edge_why.get(rel.relationship_id, "selected relation"),
            status=rel.visibility.approval.value,
            citation_ids=tuple(ev for ev in rel.evidence_ids if ev in citations_by_id),
            properties=rel.properties.to_dict(),
        )
        for rel in output_edges
    ]
    return passages, entities, relations


def _run_reasoning(
    plan: _QueryPlan,
    admitted_edges: list[RelationshipRecord],
    citations_by_id: dict,
    output_entity_ids: set[str],
) -> tuple[list[RetrievedInference], list[str]]:
    if plan.reasoning_plan is None or not admitted_edges:
        return [], []
    visible_cites = {
        rel.relationship_id: tuple(ev for ev in rel.evidence_ids if ev in citations_by_id)
        for rel in admitted_edges
    }
    derived, truncated = derive_inferences(
        plan.reasoning_plan,
        admitted_edges,
        visible_cites,
        max_steps=plan.max_reasoning_steps,
        max_inferences=plan.max_inferences,
    )
    kept = [
        inf
        for inf in derived
        if inf.source_id in output_entity_ids and inf.target_id in output_entity_ids
    ]
    gaps = ["reasoning work limit reached; inferred edges truncated"] if truncated else []
    return kept, gaps


def _finalize_context(
    sel: _Selection,
    plan: _QueryPlan,
    *,
    query: str,
    mode: RetrievalMode,
    point: ReadPoint,
    entities_map: dict[str, EntityRecord],
    edges_map: dict[str, RelationshipRecord],
    evidence_map: dict[str, EvidenceRecord],
    max_tokens: int | None,
    metadata_scans: int,
    hydrated_records: int,
    embed_calls: int,
    generation_id: str | None = None,
    passage_budget_ratio: float = 0.35,
) -> RetrievalContext:
    visible_evidence = _visible_evidence_map(evidence_map, plan)
    admitted_chunks = [
        cid
        for cid in sel.chunk_ids
        if (rec := entities_map.get(cid)) is not None
        and _record_passes_global(rec, evidence_map, plan)
    ]
    admitted_entity_ids = {
        eid
        for eid in sel.entity_ids
        if (rec := entities_map.get(eid)) is not None
        and "Chunk" not in rec.labels
        and _record_passes_global(rec, evidence_map, plan)
    }
    admitted_edges = [
        edges_map[rid]
        for rid in sel.edge_ids
        if (rel := edges_map.get(rid)) is not None
        and positive_edge(rel)
        and _record_passes_global(rel, evidence_map, plan)
    ]

    records_to_cite: list[EntityRecord | RelationshipRecord] = [
        *(entities_map[cid] for cid in admitted_chunks),
        *(entities_map[eid] for eid in sorted(admitted_entity_ids)),
        *admitted_edges,
    ]
    citations_by_id, uncited = build_citations(records_to_cite, visible_evidence)
    if not plan.support_filter.is_empty:
        for rec in records_to_cite:
            rec_id = rec.entity_id if isinstance(rec, EntityRecord) else rec.relationship_id
            if any(ev_id in citations_by_id for ev_id in rec.evidence_ids):
                uncited.discard(rec_id)

    output_entity_ids = {
        eid
        for eid in admitted_entity_ids
        if _matches_entity_types(entities_map[eid], plan.entity_types)
    }
    output_edges = [
        rel
        for rel in admitted_edges
        if (plan.requested_predicates is None or rel.predicate_id in plan.requested_predicates)
        and rel.source_id in output_entity_ids
        and rel.target_id in output_entity_ids
    ]
    inferences, extra_gaps = _run_reasoning(
        plan, admitted_edges, citations_by_id, output_entity_ids
    )
    passages, entities, relations = _materialize_context_items(
        sel, admitted_chunks, output_entity_ids, output_edges, entities_map, citations_by_id
    )
    return assemble_context(
        query=query,
        mode=mode,
        valid_time=point.valid_time.isoformat(),
        info_horizon=point.info_horizon.isoformat(),
        passages=passages,
        entities=entities,
        relations=relations,
        inferences=inferences,
        citations_by_id=citations_by_id,
        uncited_record_ids=uncited,
        max_tokens=max_tokens,
        metadata_scans=metadata_scans,
        hydrated_records=hydrated_records,
        embed_calls=embed_calls,
        generation_id=generation_id,
        extra_gaps=tuple(extra_gaps),
        passage_budget_ratio=passage_budget_ratio,
    )


def _resolve_pin_entry(
    graph: GestaltGraphStore,
    index_dir: Path,
    local_pin: LocalPin,
    *,
    mode: SearchMode,
    embedder: EmbeddingModel | None,
    ontology_fingerprint: str | None,
    check_commit: bool = True,
) -> tuple[dict[str, Any], IndexerConfig, EmbeddingModel]:
    if mode in ("vector", "hybrid") and embedder is None:
        raise ValueError(
            f"mode={mode!r} requires embeddings configured on KnowledgeBase.open(..., embeddings=...)"
        )
    pins = _load_pins(index_dir)
    if local_pin.is_historical:
        entry = (pins.get("historical") or {}).get(_historical_key(local_pin.point))
        if entry is None:
            raise StaleIndexError(
                "No search index built for the requested historical view; "
                "call kb.sync_index(...) with the same time pin"
            )
    else:
        entry = pins.get("current")
        if entry is None:
            raise StaleIndexError("No search index built for this workspace; call kb.sync_index()")
    if entry.get("database_id") != graph.database_id:
        raise StaleIndexError("Index belongs to a different dataset; call kb.sync_index()")
    if entry.get("read_view_recipe") != _local_read_view_recipe():
        raise StaleIndexError("Index read view changed since index was built; call kb.sync_index()")
    if entry.get("ontology_fingerprint") != ontology_fingerprint:
        raise StaleIndexError("Ontology changed since index was built; call kb.sync_index()")
    saved_config = IndexerConfig.model_validate(entry["indexer_config"])
    active_embedder: EmbeddingModel
    if embedder is not None:
        config = _embedder_config(
            embedder,
            fallback_dimension=saved_config.dimension,
            vector_search=saved_config.vector_search,
        )
        if config.embedding_fingerprint != entry.get("embedder_fingerprint"):
            raise StaleIndexError(
                "Embedding model or configuration changed since index was built; "
                "call kb.sync_index()"
            )
        active_embedder = embedder
    else:
        config = saved_config
        active_embedder = _LexicalOnlyEmbedder()
    if check_commit:
        pinned_point = ReadPoint(
            valid_time=datetime.fromisoformat(entry["valid_time"]),
            info_horizon=datetime.fromisoformat(entry["info_horizon"]),
        )
        if (
            current_commit(graph, pinned_point, LOCAL_READ_PROFILE_FINGERPRINT)
            != entry["commit_horizon"]
        ):
            raise StaleIndexError("Workspace changed since index was built; call kb.sync_index()")
    return entry, config, active_embedder


def _apply_chunk_channel(
    candidates: ScopedGraphCandidates,
    hydrator: _Hydrator,
    sel: _Selection,
    plan: _QueryPlan,
    hits: Sequence[GraphCandidate],
    *,
    mode: SearchMode,
    fanout: int,
) -> None:
    chunk_owners: list[str] = []
    for hit in hits:
        rec = hydrator.entities.get(hit.record_id)
        if rec is None or rec.version_id != hit.version_id or "Chunk" not in rec.labels:
            raise IndexedRetrievalError("candidate chunk differs from the pinned graph record")
        sel.add_chunk(hit.record_id, _rank_reason(mode, "chunk", hit), hit.score)
        owner_id = rec.properties.to_dict().get("owner")
        if isinstance(owner_id, str) and owner_id:
            chunk_owners.append(owner_id)
    if sel.chunk_ids or chunk_owners:
        mention_sources = tuple(sorted(set(sel.chunk_ids) | set(chunk_owners)))
        mentions = candidates.outgoing(mention_sources, ("MENTIONS",), fanout=fanout)
        if chunk_owners or mentions:
            hydrator.hydrate(chunk_owners, mentions)
        for owner_id in chunk_owners:
            owner_rec = hydrator.entities.get(owner_id)
            if owner_rec is not None and _record_passes_global(owner_rec, hydrator.evidence, plan):
                sel.add_entity(owner_id, "passage owner")
        for link in mentions:
            edge = hydrator.edges[link.relationship_id]
            target = hydrator.entities.get(link.target_id)
            if (
                positive_edge(edge)
                and target is not None
                and _record_passes_global(edge, hydrator.evidence, plan)
                and _record_passes_global(target, hydrator.evidence, plan)
            ):
                sel.add_entity(link.target_id, "mentioned by passage")


def _apply_relation_channel(
    hydrator: _Hydrator,
    sel: _Selection,
    plan: _QueryPlan,
    hits: Sequence[GraphCandidate],
    links: Sequence[GraphLink],
    *,
    mode: SearchMode,
) -> None:
    for hit, link in zip(hits, links, strict=True):
        edge = hydrator.edges[link.relationship_id]
        src = hydrator.entities.get(link.source_id)
        dst = hydrator.entities.get(link.target_id)
        if (
            not positive_edge(edge)
            or src is None
            or dst is None
            or not _record_passes_global(edge, hydrator.evidence, plan)
            or not _record_passes_global(src, hydrator.evidence, plan)
            or not _record_passes_global(dst, hydrator.evidence, plan)
        ):
            continue
        sel.add_edge(link.relationship_id, 0, _rank_reason(mode, "relation", hit), hit.score)
        sel.add_entity(link.source_id, "relation endpoint")
        sel.add_entity(link.target_id, "relation endpoint")


_CHANNEL_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="synirmos-channel")


def _seed_indexed_channels(
    candidates: ScopedGraphCandidates,
    hydrator: _Hydrator,
    sel: _Selection,
    plan: _QueryPlan,
    query: str,
    *,
    mode: SearchMode,
    top_k: int,
    fanout: int,
    seed_kinds: tuple[ItemKind, ...],
    ranking_kwargs: dict[str, Any],
) -> None:
    base_sql = combine_sql(plan.global_filter.sql_predicate, plan.seed_filter.sql_predicate)
    base_cb = combine_callbacks(
        plan.global_filter.residual_callback(), plan.seed_filter.residual_callback()
    )
    channel_specs: list[tuple[ItemKind, str | None]] = []
    if "chunk" in seed_kinds:
        channel_specs.append(("chunk", base_sql))
    if "entity" in seed_kinds:
        channel_specs.append(("entity", combine_sql(base_sql, plan.entity_type_sql)))
    if "relation" in seed_kinds:
        channel_specs.append(("relation", combine_sql(base_sql, _relation_sql(plan.fetch_forward))))

    channel_hits: dict[ItemKind, Sequence[GraphCandidate]] = {}
    if len(channel_specs) > 1 and base_cb is None:
        # Compute any needed query vector once on the caller thread before parallel fan-out.
        if mode != "lexical" and "query_vector" not in ranking_kwargs:
            first_kind, first_sql = channel_specs[0]
            channel_hits[first_kind] = candidates.search(
                query,
                top_k=top_k,
                mode=mode,
                kind=first_kind,
                sql_filter=first_sql,
                metadata_filter=None,
                **ranking_kwargs,
            )
            remaining = channel_specs[1:]
        else:
            remaining = channel_specs
        if len(remaining) > 1:
            futures = {
                kind: _CHANNEL_POOL.submit(
                    candidates.search,
                    query,
                    top_k=top_k,
                    mode=mode,
                    kind=kind,
                    sql_filter=sql,
                    metadata_filter=None,
                    **ranking_kwargs,
                )
                for kind, sql in remaining[1:]
            }
            first_kind, first_sql = remaining[0]
            try:
                channel_hits[first_kind] = candidates.search(
                    query,
                    top_k=top_k,
                    mode=mode,
                    kind=first_kind,
                    sql_filter=first_sql,
                    metadata_filter=None,
                    **ranking_kwargs,
                )
            except BaseException:
                for fut in futures.values():
                    fut.cancel()
                raise
            for kind, fut in futures.items():
                channel_hits[kind] = fut.result()
        elif remaining:
            kind, sql = remaining[0]
            channel_hits[kind] = candidates.search(
                query,
                top_k=top_k,
                mode=mode,
                kind=kind,
                sql_filter=sql,
                metadata_filter=None,
                **ranking_kwargs,
            )
    else:
        for kind, sql in channel_specs:
            channel_hits[kind] = candidates.search(
                query,
                top_k=top_k,
                mode=mode,
                kind=kind,
                sql_filter=sql,
                metadata_filter=base_cb,
                **ranking_kwargs,
            )

    chunk_hits: Sequence[GraphCandidate] = channel_hits.get("chunk", ())
    entity_hits: Sequence[GraphCandidate] = channel_hits.get("entity", ())
    rel_hits: Sequence[GraphCandidate] = channel_hits.get("relation", ())
    rel_links: list[GraphLink] = []
    if "relation" in seed_kinds:
        for hit in rel_hits:
            if not (hit.source_id and hit.target_id and hit.predicate_id):
                raise IndexedRetrievalError("candidate relation lacks endpoint metadata")
            rel_links.append(
                GraphLink(
                    hit.record_id, hit.version_id, hit.source_id, hit.target_id, hit.predicate_id
                )
            )
    # Hydrate all seed channels in one batched read so overlapping entities,
    # relation endpoints, and shared evidence passages are decoded once.
    seed_nodes = [*(hit.record_id for hit in chunk_hits), *(hit.record_id for hit in entity_hits)]
    if seed_nodes or rel_links:
        hydrator.hydrate(seed_nodes, rel_links)
    if "chunk" in seed_kinds:
        _apply_chunk_channel(candidates, hydrator, sel, plan, chunk_hits, mode=mode, fanout=fanout)
    if "entity" in seed_kinds:
        for hit in entity_hits:
            rec = hydrator.entities.get(hit.record_id)
            if rec is None or rec.version_id != hit.version_id or "Chunk" in rec.labels:
                raise IndexedRetrievalError("candidate entity differs from the pinned graph record")
            sel.add_entity(hit.record_id, _rank_reason(mode, "entity", hit), hit.score)
    if "relation" in seed_kinds:
        _apply_relation_channel(hydrator, sel, plan, rel_hits, rel_links, mode=mode)


def _expand_indexed_hops(
    candidates: ScopedGraphCandidates,
    hydrator: _Hydrator,
    sel: _Selection,
    plan: _QueryPlan,
    *,
    hops: int,
    fanout: int,
) -> None:
    frontier = set(sel.entity_ids)
    for hop in range(1, hops + 1):
        if not frontier:
            break
        batch = tuple(sorted(frontier)[:fanout])
        in_future = _CHANNEL_POOL.submit(
            candidates.incoming, batch, plan.fetch_reverse, fanout=fanout
        )
        try:
            out_links = candidates.outgoing(batch, plan.fetch_forward, fanout=fanout)
        except BaseException:
            in_future.cancel()
            raise
        in_links = in_future.result()
        if not (out_links or in_links):
            break
        hydrator.hydrate(links=(*out_links, *in_links))
        next_frontier: set[str] = set()
        for direction, group in (("outgoing", out_links), ("incoming", in_links)):
            for link in group:
                edge = hydrator.edges[link.relationship_id]
                if not positive_edge(edge) or not _record_passes_global(
                    edge, hydrator.evidence, plan
                ):
                    continue
                peer = link.target_id if direction == "outgoing" else link.source_id
                peer_rec = hydrator.entities.get(peer)
                if peer_rec is None or not _record_passes_global(peer_rec, hydrator.evidence, plan):
                    continue
                sel.add_edge(
                    link.relationship_id, hop, f"hop-{hop} {direction} via {link.predicate_id}"
                )
                if peer not in sel.entity_ids:
                    next_frontier.add(peer)
                    sel.add_entity(peer, f"hop-{hop} neighbor via {link.predicate_id}")
        frontier = next_frontier


def _retrieve_indexed_local(
    graph: GestaltGraphStore,
    index_dir: Path,
    query: str,
    plan: _QueryPlan,
    *,
    mode: SearchMode,
    embedder: EmbeddingModel | None,
    ontology_fingerprint: str | None,
    local_pin: LocalPin,
    top_k: int,
    hops: int,
    fanout: int,
    max_tokens: int | None,
    seed_kinds: tuple[ItemKind, ...],
    candidate_k: int | None,
    passage_budget_ratio: float = 0.35,
    query_vector: Sequence[float] | None = None,
) -> RetrievalContext:
    if not query.strip():
        raise ValueError(f"mode={mode!r} requires a non-blank query string")
    from ..integrations.lancedb import LanceDBHybridIndex
    from ..storage.hybrid import HybridVectorGraphStore

    entry, config, active_embedder = _resolve_pin_entry(
        graph,
        index_dir,
        local_pin,
        mode=mode,
        embedder=embedder,
        ontology_fingerprint=ontology_fingerprint,
        check_commit=False,
    )
    pinned_point = ReadPoint(
        valid_time=datetime.fromisoformat(entry["valid_time"]),
        info_horizon=datetime.fromisoformat(entry["info_horizon"]),
    )
    indexer = GraphHybridIndexer(
        config=config,
        backend=LanceDBHybridIndex,
        embedder=active_embedder,
    )
    owner = HybridVectorGraphStore(graph, index_dir, indexer)
    ledger = _sync_budget()
    ranking_kwargs: dict[str, Any] = {} if candidate_k is None else {"candidate_k": candidate_k}
    if query_vector is not None:
        ranking_kwargs["query_vector"] = query_vector

    with owner.open_candidates_pinned(
        point=pinned_point,
        graph_profile_fingerprint=LOCAL_READ_PROFILE_FINGERPRINT,
        scope_builder=local_read_view,
        generation_id=entry["generation_id"],
        ledger=ledger,
        expected_commit=entry["commit_horizon"],
    ) as candidates:
        hydrator = _Hydrator(candidates.reader)
        sel = _Selection()
        _seed_indexed_channels(
            candidates,
            hydrator,
            sel,
            plan,
            query,
            mode=mode,
            top_k=top_k,
            fanout=fanout,
            seed_kinds=seed_kinds,
            ranking_kwargs=ranking_kwargs,
        )
        if hops > 0 and sel.entity_ids:
            _expand_indexed_hops(candidates, hydrator, sel, plan, hops=hops, fanout=fanout)
        return _finalize_context(
            sel,
            plan,
            query=query,
            mode=mode,
            point=pinned_point,
            entities_map=hydrator.entities,
            edges_map=hydrator.edges,
            evidence_map=hydrator.evidence,
            max_tokens=max_tokens,
            metadata_scans=candidates.metadata_scans,
            hydrated_records=hydrator.hydrated_records,
            embed_calls=ledger.llm_requests,
            generation_id=entry["generation_id"],
            passage_budget_ratio=passage_budget_ratio,
        )


def _passes_seed_and_global(
    record: EntityRecord | RelationshipRecord,
    evidence_map: dict[str, EvidenceRecord],
    plan: _QueryPlan,
) -> bool:
    if plan.global_filter.is_empty and plan.seed_filter.is_empty:
        return True
    meta = record_filter_metadata(record, evidence_map)
    return plan.global_filter.matches(meta) and plan.seed_filter.matches(meta)


def _seed_graph_ids(
    entities_map: dict[str, EntityRecord],
    edges_map: dict[str, RelationshipRecord],
    evidence_map: dict[str, EvidenceRecord],
    sel: _Selection,
    plan: _QueryPlan,
    entity_ids: tuple[str, ...] | None,
    relationship_ids: tuple[str, ...] | None,
) -> None:
    for eid in entity_ids or ():
        rec = entities_map.get(eid)
        if rec is None or not _passes_seed_and_global(rec, evidence_map, plan):
            continue
        if "Chunk" in rec.labels:
            sel.add_chunk(eid, "graph seed (entity_id)")
        else:
            sel.add_entity(eid, "graph seed (entity_id)")
    for rid in relationship_ids or ():
        rel = edges_map.get(rid)
        if (
            rel is None
            or not positive_edge(rel)
            or not _passes_seed_and_global(rel, evidence_map, plan)
        ):
            continue
        sel.add_edge(rid, 0, "graph seed (relationship_id)")
        for ep in (rel.source_id, rel.target_id):
            if (
                ep in entities_map
                and "Chunk" not in entities_map[ep].labels
                and _record_passes_global(entities_map[ep], evidence_map, plan)
            ):
                sel.add_entity(ep, "relation endpoint")


def _seed_graph_nodes_by_filter(
    full_entities: tuple[EntityRecord, ...],
    entities_map: dict[str, EntityRecord],
    evidence_map: dict[str, EvidenceRecord],
    sel: _Selection,
    plan: _QueryPlan,
    *,
    label_set: set[str] | None,
    q_lower: str,
    top_k: int,
) -> None:
    matched = [
        ent
        for ent in full_entities
        if not _INTERNAL_LABELS.intersection(ent.labels)
        and (label_set is None or bool(label_set.intersection(ent.labels)))
        and ("Chunk" in ent.labels or _matches_entity_types(ent, plan.entity_types))
        and _passes_seed_and_global(ent, evidence_map, plan)
        and (
            not q_lower
            or q_lower
            in f"{display_name(ent)} {' '.join(ent.labels)} {ent.properties.to_dict().get('text', '')}".casefold()
        )
    ]
    for ent in sorted(matched, key=lambda e: e.entity_id)[:top_k]:
        if "Chunk" in ent.labels:
            sel.add_chunk(ent.entity_id, "graph seed (chunk match)")
            owner = ent.properties.to_dict().get("owner")
            if (
                isinstance(owner, str)
                and owner in entities_map
                and _record_passes_global(entities_map[owner], evidence_map, plan)
            ):
                sel.add_entity(owner, "passage owner")
        else:
            reason = (
                f"graph seed (label:{','.join(sorted(label_set.intersection(ent.labels)))})"
                if label_set
                else "graph seed (query match)"
            )
            sel.add_entity(ent.entity_id, reason)


def _select_graph_seeds(
    full_entities: tuple[EntityRecord, ...],
    full_relationships: tuple[RelationshipRecord, ...],
    entities_map: dict[str, EntityRecord],
    edges_map: dict[str, RelationshipRecord],
    evidence_map: dict[str, EvidenceRecord],
    sel: _Selection,
    plan: _QueryPlan,
    *,
    query: str,
    top_k: int,
    entity_ids: tuple[str, ...] | None,
    relationship_ids: tuple[str, ...] | None,
    labels: tuple[str, ...] | None,
) -> None:
    _seed_graph_ids(entities_map, edges_map, evidence_map, sel, plan, entity_ids, relationship_ids)
    label_set = set(labels) if labels else None
    q_lower = query.strip().casefold()
    has_node_selector = (
        label_set is not None
        or plan.entity_types is not None
        or not plan.global_filter.is_empty
        or not plan.seed_filter.is_empty
        or bool(q_lower)
    )
    if has_node_selector and not entity_ids and not relationship_ids:
        _seed_graph_nodes_by_filter(
            full_entities,
            entities_map,
            evidence_map,
            sel,
            plan,
            label_set=label_set,
            q_lower=q_lower,
            top_k=top_k,
        )
    pred_set = set(plan.fetch_forward) if plan.fetch_forward is not None else None
    if (
        pred_set is not None
        and not entity_ids
        and not relationship_ids
        and label_set is None
        and plan.entity_types is None
        and not q_lower
    ):
        matched_rels = [
            rel
            for rel in full_relationships
            if positive_edge(rel)
            and rel.predicate_id in pred_set
            and _passes_seed_and_global(rel, evidence_map, plan)
        ]
        for rel in sorted(matched_rels, key=lambda r: r.relationship_id)[:top_k]:
            sel.add_edge(rel.relationship_id, 0, f"graph seed (predicate:{rel.predicate_id})")
            for ep in (rel.source_id, rel.target_id):
                if (
                    ep in entities_map
                    and "Chunk" not in entities_map[ep].labels
                    and _record_passes_global(entities_map[ep], evidence_map, plan)
                ):
                    sel.add_entity(ep, "relation endpoint")


def _expand_graph_hops(
    full_relationships: tuple[RelationshipRecord, ...],
    entities_map: dict[str, EntityRecord],
    evidence_map: dict[str, EvidenceRecord],
    sel: _Selection,
    plan: _QueryPlan,
    *,
    hops: int,
    fanout: int,
) -> None:
    fwd_set = set(plan.fetch_forward) if plan.fetch_forward is not None else None
    rev_set = set(plan.fetch_reverse) if plan.fetch_reverse is not None else None
    out_adj: dict[str, list[RelationshipRecord]] = {}
    in_adj: dict[str, list[RelationshipRecord]] = {}
    for rel in full_relationships:
        if not positive_edge(rel) or rel.predicate_id in _SKIP_GRAPH_PREDICATES:
            continue
        if rel.predicate_id == "PART_OF" and (fwd_set is None or "PART_OF" not in fwd_set):
            continue
        if not _record_passes_global(rel, evidence_map, plan):
            continue
        out_adj.setdefault(rel.source_id, []).append(rel)
        in_adj.setdefault(rel.target_id, []).append(rel)
    for adj in (out_adj, in_adj):
        for items in adj.values():
            items.sort(key=lambda r: r.relationship_id)

    frontier = set(sel.entity_ids)
    for hop in range(1, hops + 1):
        if not frontier:
            break
        next_frontier: set[str] = set()
        for node_id in sorted(frontier)[:fanout]:
            for direction, adj, allowed in (
                ("outgoing", out_adj, fwd_set),
                ("incoming", in_adj, rev_set),
            ):
                rels = [
                    r for r in adj.get(node_id, ()) if allowed is None or r.predicate_id in allowed
                ][:fanout]
                for rel in rels:
                    peer = rel.target_id if direction == "outgoing" else rel.source_id
                    if peer not in entities_map or "Chunk" in entities_map[peer].labels:
                        continue
                    if not _record_passes_global(entities_map[peer], evidence_map, plan):
                        continue
                    sel.add_edge(
                        rel.relationship_id, hop, f"hop-{hop} {direction} via {rel.predicate_id}"
                    )
                    if peer not in sel.entity_ids:
                        next_frontier.add(peer)
                        sel.add_entity(peer, f"hop-{hop} neighbor via {rel.predicate_id}")
        frontier = next_frontier


def _retrieve_graph_local(
    graph: GestaltGraphStore,
    query: str,
    plan: _QueryPlan,
    *,
    local_pin: LocalPin,
    top_k: int,
    hops: int,
    fanout: int,
    max_tokens: int | None,
    entity_ids: tuple[str, ...] | None,
    relationship_ids: tuple[str, ...] | None,
    labels: tuple[str, ...] | None,
    passage_budget_ratio: float = 0.35,
) -> RetrievalContext:
    if not any(
        (
            entity_ids,
            relationship_ids,
            labels,
            plan.requested_predicates,
            plan.entity_types,
            not plan.global_filter.is_empty,
            not plan.seed_filter.is_empty,
            query.strip(),
        )
    ):
        raise ValueError(
            "mode='graph' requires entity_ids, relationship_ids, labels, relations, "
            "entity_types, filters, or a query"
        )
    with GestaltReadSessionFactory(graph).open_pinned(
        point=local_pin.point,
        graph_profile_fingerprint=LOCAL_READ_PROFILE_FINGERPRINT,
        scope_builder=local_read_view,
    ) as session:
        scope = session.scope
        reader = session.reader
        sel = _Selection()
        if (
            hops == 0
            and labels is None
            and plan.requested_predicates is None
            and plan.reasoning_plan is None
            and not query.strip()
            and entity_ids is not None
            and relationship_ids is None
        ):
            result = reader.read(
                ContextRequest(
                    subject_id="retrieval:graph",
                    scope=scope,
                    query=KnowledgeQuery(entity_ids=entity_ids, relationship_ids=()),
                )
            )
            if result.status != ResultStatus.COMPLETE or result.gaps:
                raise ReadLimitError("graph lookup requires a complete selected read")
            entities_map = {e.entity_id: e for e in result.entities}
            evidence_map = {ev.evidence_id: ev for ev in result.evidence}
            for eid, rec in entities_map.items():
                if not _passes_seed_and_global(rec, evidence_map, plan):
                    continue
                if "Chunk" in rec.labels:
                    sel.add_chunk(eid, "graph seed (entity_id)")
                else:
                    sel.add_entity(eid, "graph seed (entity_id)")
            return _finalize_context(
                sel,
                plan,
                query=query,
                mode="graph",
                point=local_pin.point,
                entities_map=entities_map,
                edges_map={},
                evidence_map=evidence_map,
                max_tokens=max_tokens,
                metadata_scans=0,
                hydrated_records=len(entities_map),
                embed_calls=0,
                passage_budget_ratio=passage_budget_ratio,
            )

        full = reader.read(ContextRequest(subject_id="retrieval:graph-scan", scope=scope))
        if full.status != ResultStatus.COMPLETE or full.gaps:
            raise ReadLimitError("graph retrieval requires a complete scoped read")
        entities_map = {e.entity_id: e for e in full.entities}
        edges_map = {r.relationship_id: r for r in full.relationships}
        evidence_map = {ev.evidence_id: ev for ev in full.evidence}
        _select_graph_seeds(
            full.entities,
            full.relationships,
            entities_map,
            edges_map,
            evidence_map,
            sel,
            plan,
            query=query,
            top_k=top_k,
            entity_ids=entity_ids,
            relationship_ids=relationship_ids,
            labels=labels,
        )
        if hops > 0 and sel.entity_ids:
            _expand_graph_hops(
                full.relationships,
                entities_map,
                evidence_map,
                sel,
                plan,
                hops=hops,
                fanout=fanout,
            )
        for ent in sorted(full.entities, key=lambda e: e.entity_id):
            if len(sel.chunk_ids) >= top_k:
                break
            if "Chunk" in ent.labels and ent.entity_id not in sel.chunk_ids:
                owner = ent.properties.to_dict().get("owner")
                if (
                    isinstance(owner, str)
                    and owner in sel.entity_ids
                    and _record_passes_global(ent, evidence_map, plan)
                ):
                    sel.add_chunk(ent.entity_id, "passage of selected entity")
        return _finalize_context(
            sel,
            plan,
            query=query,
            mode="graph",
            point=local_pin.point,
            entities_map=entities_map,
            edges_map=edges_map,
            evidence_map=evidence_map,
            max_tokens=max_tokens,
            metadata_scans=len(entities_map) + len(edges_map),
            hydrated_records=len(sel.chunk_ids) + len(sel.entity_ids) + len(sel.edge_ids),
            embed_calls=0,
            passage_budget_ratio=passage_budget_ratio,
        )


def retrieve_local(
    graph: GestaltGraphStore,
    index_dir: Path,
    query: str = "",
    *,
    mode: RetrievalMode = "hybrid",
    embedder: EmbeddingModel | None = None,
    ontology_fingerprint: str | None = None,
    ontology_release: OntologyRelease | None = None,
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
    query_vector: Sequence[float] | None = None,
) -> RetrievalContext:
    """Unified local retrieval across lexical (BM25), vector, hybrid (RRF), and graph modes."""
    if mode not in _VALID_MODES:
        raise ValueError(
            f"Unsupported retrieval mode {mode!r}; expected one of {sorted(_VALID_MODES)}"
        )
    if type(top_k) is not int or top_k < 1:
        raise ValueError("top_k must be a positive integer")
    if type(hops) is not int or hops < 0:
        raise ValueError("hops must be a non-negative integer")
    if type(fanout) is not int or fanout < 1:
        raise ValueError("fanout must be a positive integer")
    if not seed_kinds or any(kind not in _VALID_SEED_KINDS for kind in seed_kinds):
        raise ValueError("seed_kinds must be a non-empty subset of ('chunk', 'entity', 'relation')")
    if mode != "graph" and any((entity_ids, relationship_ids, labels)):
        raise ValueError("entity_ids, relationship_ids, and labels require mode='graph'")
    t_start = perf_counter()
    with log_stage("kb.retrieve", mode=mode, top_k=top_k, hops=hops, reasoning=reasoning):
        local_pin = resolve_read_point(
            as_of=as_of, valid_time=valid_time, info_horizon=info_horizon
        )
        plan = _build_query_plan(
            ontology_release=ontology_release,
            predicates=predicates,
            relations=relations,
            filters=filters,
            seed_filters=seed_filters,
            entity_types=entity_types,
            include_subclasses=include_subclasses,
            reasoning=reasoning,
            max_inferences=max_inferences,
            max_reasoning_steps=max_reasoning_steps,
        )
        if mode == "graph":
            result = _retrieve_graph_local(
                graph,
                query,
                plan,
                local_pin=local_pin,
                top_k=top_k,
                hops=hops,
                fanout=fanout,
                max_tokens=max_tokens,
                entity_ids=tuple(entity_ids) if entity_ids is not None else None,
                relationship_ids=tuple(relationship_ids) if relationship_ids is not None else None,
                labels=tuple(labels) if labels is not None else None,
                passage_budget_ratio=passage_budget_ratio,
            )
        else:
            result = _retrieve_indexed_local(
                graph,
                index_dir,
                query,
                plan,
                mode=mode,
                embedder=embedder,
                ontology_fingerprint=ontology_fingerprint,
                local_pin=local_pin,
                top_k=top_k,
                hops=hops,
                fanout=fanout,
                max_tokens=max_tokens,
                seed_kinds=seed_kinds,
                candidate_k=candidate_k,
                passage_budget_ratio=passage_budget_ratio,
                query_vector=query_vector,
            )
        elapsed_ms = (perf_counter() - t_start) * 1000.0
        diag = result.diagnostics
        _LOGGER.info(
            "Retrieve finished in %.1fms (status=%s): passages=%d entities=%d relations=%d "
            "inferences=%d citations=%d scans=%d hydrated=%d tokens=%d truncated=%s",
            elapsed_ms,
            result.status,
            len(result.passages),
            len(result.entities),
            len(result.relations),
            len(result.inferences),
            len(result.citations),
            diag.metadata_scans,
            diag.hydrated_records,
            diag.estimated_tokens,
            diag.truncated,
        )
        if diag.gaps:
            _LOGGER.warning("Retrieve returned %d gap(s): %s", len(diag.gaps), list(diag.gaps[:3]))
        return result
