"""Unified local retrieval (lexical, vector, hybrid, graph) and index pin management."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..core.budgets import BudgetLedger
from ..core.context import ContextRequest, EvidenceRecord, KnowledgeQuery, ResultStatus
from ..core.contracts import json_fingerprint
from ..core.extraction import is_positive_world_claim
from ..core.graph import EntityRecord, GraphScope, RelationshipRecord
from ..core.limits import ReadLimitError, ReadLimits
from ..core.models import Budgets
from ..core.ports.knowledge import KnowledgeReader
from ..core.primitives import ensure_utc
from ..core.temporal import ReadPoint
from ..embeddings.hybrid import EmbeddingModel, IndexerConfig, ItemKind, SearchMode
from ..storage.backends.gestaltdb import GestaltGraphStore
from ..storage.hybrid import ScopedGraphCandidates, StaleIndexError
from ..storage.mappings.ontology_bundle import OntologyBundleMapper
from ..storage.readers import GestaltReadSessionFactory, current_commit
from ..storage.write_policy import WritePolicy
from .common import positive_edge
from .context import (
    RetrievalContext,
    RetrievalMode,
    RetrievedEntity,
    RetrievedPassage,
    RetrievedRelation,
    assemble_context,
    build_citations,
    display_name,
)
from .graph_hybrid import DEFAULT_PROJECTION, GraphCandidate, GraphHybridIndexer, GraphLink
from .indexed import IndexedRetrievalError

LOCAL_RETRIEVAL_READ_LIMITS = ReadLimits(
    max_results=4096,
    max_output_bytes=32 * 1024 * 1024,
)
_PINS_FILE = "pins.json"
_VALID_MODES: frozenset[str] = frozenset({"lexical", "vector", "hybrid", "graph"})
_VALID_SEED_KINDS: frozenset[str] = frozenset({"chunk", "entity", "relation"})
_INTERNAL_LABELS: frozenset[str] = frozenset(
    {
        "Evidence",
        "EnrichmentObservation",
        "LocalOntologyDefinition",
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


def _embedder_dimension(embedder: EmbeddingModel, *, fallback: int | None = None) -> int:
    for attr in ("dimension", "dimensions"):
        val = getattr(embedder, attr, None)
        if type(val) is int and val > 0:
            return val
    if fallback is not None:
        return fallback
    sample = embedder.embed_query("dimension-probe")
    if not sample:
        raise ValueError("Embedding model returned an empty vector")
    return len(sample)


def _embedder_config(
    embedder: EmbeddingModel, *, fallback_dimension: int | None = None
) -> IndexerConfig:
    cls = type(embedder)
    provider = str(getattr(embedder, "provider", f"{cls.__module__}.{cls.__qualname__}"))
    model = str(getattr(embedder, "model", getattr(embedder, "model_name", cls.__qualname__)))
    revision = str(getattr(embedder, "model_revision", getattr(embedder, "revision", "1")))
    dimension = _embedder_dimension(embedder, fallback=fallback_dimension)
    options = {
        key: val
        for key in ("model", "model_name", "base_url", "normalize", "salt", "seed")
        if isinstance(val := getattr(embedder, key, None), (str, int, float, bool))
    }
    return IndexerConfig(
        provider=provider,
        model=model,
        model_revision=revision,
        model_options_fingerprint=json_fingerprint(options),
        dimension=dimension,
        projection=DEFAULT_PROJECTION,
    )


def _local_scope(
    graph: GestaltGraphStore,
    policy: WritePolicy,
    point: ReadPoint,
    *,
    through_commit: int | None = None,
) -> GraphScope:
    profile = OntologyBundleMapper().profile
    pin = GestaltReadSessionFactory(graph).pin(
        point=point,
        graph_profile_fingerprint=profile.fingerprint,
        through_commit=through_commit,
    )
    return GraphScope(
        principal_id=policy.principal_id,
        authorization_fingerprint=policy.authorization_fingerprint,
        snapshot=pin,
        collection_ids=policy.collection_ids,
        source_instances=policy.source_instances,
        approvals=policy.approvals,
        limits=LOCAL_RETRIEVAL_READ_LIMITS,
    )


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


def sync_local_index(
    graph: GestaltGraphStore,
    policy: WritePolicy,
    index_dir: Path,
    *,
    embedder: EmbeddingModel | None,
    ontology_fingerprint: str | None,
    as_of: datetime | None = None,
    valid_time: datetime | None = None,
    info_horizon: datetime | None = None,
) -> str:
    """Build or verify a sealed LanceDB generation for the requested local workspace pin."""
    if embedder is None:
        raise ValueError(
            "sync_index requires embeddings configured on KnowledgeBase.open(..., embeddings=...)"
        )
    from ..integrations.lancedb import LanceDBHybridIndex
    from ..storage.hybrid import HybridVectorGraphStore

    local_pin = resolve_read_point(as_of=as_of, valid_time=valid_time, info_horizon=info_horizon)
    config = _embedder_config(embedder)
    scope = _local_scope(graph, policy, local_pin.point)
    indexer = GraphHybridIndexer(
        config=config,
        backend=LanceDBHybridIndex,
        embedder=embedder,
        allow_proposed=True,
    )
    generation = HybridVectorGraphStore(graph, index_dir, indexer).build(scope, _sync_budget())
    entry = {
        "generation_id": generation.generation_id,
        "valid_time": local_pin.point.valid_time.isoformat(),
        "info_horizon": local_pin.point.info_horizon.isoformat(),
        "commit_horizon": scope.snapshot.commit_horizon,
        "ontology_fingerprint": ontology_fingerprint,
        "embedder_fingerprint": config.embedding_fingerprint,
        "indexer_config": config.model_dump(mode="json"),
        "scope_fingerprint": scope.fingerprint,
    }
    pins = _load_pins(index_dir)
    if local_pin.is_historical:
        pins.setdefault("historical", {})[_historical_key(local_pin.point)] = entry
    else:
        pins["current"] = entry
    _save_pins(index_dir, pins)
    return generation.generation_id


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


def _finalize_context(
    sel: _Selection,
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
) -> RetrievalContext:
    records_to_cite: list[EntityRecord | RelationshipRecord] = [
        *(entities_map[cid] for cid in sel.chunk_ids if cid in entities_map),
        *(entities_map[eid] for eid in sorted(sel.entity_ids) if eid in entities_map),
        *(edges_map[rid] for rid in sel.edge_ids if rid in edges_map),
    ]
    citations_by_id, uncited = build_citations(records_to_cite, evidence_map)

    passages = []
    for cid in sel.chunk_ids:
        rec = entities_map.get(cid)
        if rec is None:
            continue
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
        for eid in sorted(sel.entity_ids)
        if (rec := entities_map.get(eid)) is not None and "Chunk" not in rec.labels
    ]

    relations = [
        RetrievedRelation(
            id=rec.relationship_id,
            source_id=rec.source_id,
            predicate=rec.predicate_id,
            target_id=rec.target_id,
            score=sel.edge_scores.get(rid),
            hop=sel.edge_hop.get(rid, 0),
            why=sel.edge_why.get(rid, "selected relation"),
            status=rec.visibility.approval.value,
            citation_ids=tuple(ev for ev in rec.evidence_ids if ev in citations_by_id),
            properties=rec.properties.to_dict(),
        )
        for rid in sel.edge_ids
        if (rec := edges_map.get(rid)) is not None
    ]

    return assemble_context(
        query=query,
        mode=mode,
        valid_time=point.valid_time.isoformat(),
        info_horizon=point.info_horizon.isoformat(),
        passages=passages,
        entities=entities,
        relations=relations,
        inferences=[],
        citations_by_id=citations_by_id,
        uncited_record_ids=uncited,
        max_tokens=max_tokens,
        metadata_scans=metadata_scans,
        hydrated_records=hydrated_records,
        embed_calls=embed_calls,
        generation_id=generation_id,
    )


def _resolve_pin_entry(
    graph: GestaltGraphStore,
    index_dir: Path,
    local_pin: LocalPin,
    *,
    mode: SearchMode,
    embedder: EmbeddingModel | None,
    ontology_fingerprint: str | None,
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
    if entry.get("ontology_fingerprint") != ontology_fingerprint:
        raise StaleIndexError("Ontology changed since index was built; call kb.sync_index()")
    saved_config = IndexerConfig.model_validate(entry["indexer_config"])
    active_embedder: EmbeddingModel
    if embedder is not None:
        config = _embedder_config(embedder, fallback_dimension=saved_config.dimension)
        if config.embedding_fingerprint != entry.get("embedder_fingerprint"):
            raise StaleIndexError(
                "Embedding model or configuration changed since index was built; "
                "call kb.sync_index()"
            )
        active_embedder = embedder
    else:
        config = saved_config
        active_embedder = _LexicalOnlyEmbedder()
    profile = OntologyBundleMapper().profile
    pinned_point = ReadPoint(
        valid_time=datetime.fromisoformat(entry["valid_time"]),
        info_horizon=datetime.fromisoformat(entry["info_horizon"]),
    )
    if current_commit(graph, pinned_point, profile.fingerprint) != entry["commit_horizon"]:
        raise StaleIndexError("Workspace changed since index was built; call kb.sync_index()")
    return entry, config, active_embedder


def _seed_indexed_channels(
    candidates: ScopedGraphCandidates,
    hydrator: _Hydrator,
    sel: _Selection,
    query: str,
    *,
    mode: SearchMode,
    top_k: int,
    fanout: int,
    seed_kinds: tuple[ItemKind, ...],
    predicates: tuple[str, ...] | None,
    ranking_kwargs: dict[str, Any],
) -> None:
    if "chunk" in seed_kinds:
        hits = candidates.search(query, top_k=top_k, mode=mode, kind="chunk", **ranking_kwargs)
        hydrator.hydrate(hit.record_id for hit in hits)
        for hit in hits:
            rec = hydrator.entities.get(hit.record_id)
            if rec is None or rec.version_id != hit.version_id or "Chunk" not in rec.labels:
                raise IndexedRetrievalError("candidate chunk differs from the pinned graph record")
            sel.add_chunk(hit.record_id, _rank_reason(mode, "chunk", hit), hit.score)
            owner_id = rec.properties.to_dict().get("owner")
            if isinstance(owner_id, str) and owner_id:
                sel.add_entity(owner_id, "passage owner")
        if sel.chunk_ids:
            mentions = candidates.outgoing(tuple(sel.chunk_ids), ("MENTIONS",), fanout=fanout)
            hydrator.hydrate(sel.entity_ids, mentions)
            for link in mentions:
                if positive_edge(hydrator.edges[link.relationship_id]):
                    sel.add_entity(link.target_id, "mentioned by passage")
        elif sel.entity_ids:
            hydrator.hydrate(sel.entity_ids)

    if "entity" in seed_kinds:
        hits = candidates.search(query, top_k=top_k, mode=mode, kind="entity", **ranking_kwargs)
        hydrator.hydrate(hit.record_id for hit in hits)
        for hit in hits:
            rec = hydrator.entities.get(hit.record_id)
            if rec is None or rec.version_id != hit.version_id or "Chunk" in rec.labels:
                raise IndexedRetrievalError("candidate entity differs from the pinned graph record")
            sel.add_entity(hit.record_id, _rank_reason(mode, "entity", hit), hit.score)

    if "relation" in seed_kinds:
        pred_set = set(predicates) if predicates is not None else None

        def _rel_filter(meta: dict) -> bool:
            return is_positive_world_claim(meta) and (
                pred_set is None or meta.get("predicate_id") in pred_set
            )

        hits = candidates.search(
            query,
            top_k=top_k,
            mode=mode,
            kind="relation",
            metadata_filter=_rel_filter,
            **ranking_kwargs,
        )
        links = []
        for hit in hits:
            if not (hit.source_id and hit.target_id and hit.predicate_id):
                raise IndexedRetrievalError("candidate relation lacks endpoint metadata")
            links.append(
                GraphLink(
                    hit.record_id, hit.version_id, hit.source_id, hit.target_id, hit.predicate_id
                )
            )
        hydrator.hydrate(links=links)
        for hit, link in zip(hits, links, strict=True):
            if not positive_edge(hydrator.edges[link.relationship_id]):
                continue
            sel.add_edge(link.relationship_id, 0, _rank_reason(mode, "relation", hit), hit.score)
            sel.add_entity(link.source_id, "relation endpoint")
            sel.add_entity(link.target_id, "relation endpoint")


def _expand_indexed_hops(
    candidates: ScopedGraphCandidates,
    hydrator: _Hydrator,
    sel: _Selection,
    *,
    hops: int,
    fanout: int,
    predicates: tuple[str, ...] | None,
) -> None:
    frontier = set(sel.entity_ids)
    for hop in range(1, hops + 1):
        if not frontier:
            break
        batch = tuple(sorted(frontier)[:fanout])
        out_links = candidates.outgoing(batch, predicates, fanout=fanout)
        in_links = candidates.incoming(batch, predicates, fanout=fanout)
        if not (out_links or in_links):
            break
        hydrator.hydrate(links=(*out_links, *in_links))
        next_frontier: set[str] = set()
        for direction, group in (("outgoing", out_links), ("incoming", in_links)):
            for link in group:
                if not positive_edge(hydrator.edges[link.relationship_id]):
                    continue
                sel.add_edge(
                    link.relationship_id, hop, f"hop-{hop} {direction} via {link.predicate_id}"
                )
                peer = link.target_id if direction == "outgoing" else link.source_id
                if peer not in sel.entity_ids:
                    next_frontier.add(peer)
                    sel.add_entity(peer, f"hop-{hop} neighbor via {link.predicate_id}")
        frontier = next_frontier


def _retrieve_indexed_local(
    graph: GestaltGraphStore,
    policy: WritePolicy,
    index_dir: Path,
    query: str,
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
    predicates: tuple[str, ...] | None,
    candidate_k: int | None,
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
    )
    pinned_point = ReadPoint(
        valid_time=datetime.fromisoformat(entry["valid_time"]),
        info_horizon=datetime.fromisoformat(entry["info_horizon"]),
    )
    scope = _local_scope(graph, policy, pinned_point, through_commit=entry["commit_horizon"])
    indexer = GraphHybridIndexer(
        config=config,
        backend=LanceDBHybridIndex,
        embedder=active_embedder,
        allow_proposed=True,
    )
    owner = HybridVectorGraphStore(graph, index_dir, indexer)
    ledger = _sync_budget()
    ranking_kwargs = {} if candidate_k is None else {"candidate_k": candidate_k}

    with owner.open_candidates(scope, entry["generation_id"], ledger=ledger) as candidates:
        hydrator = _Hydrator(candidates.reader)
        sel = _Selection()
        _seed_indexed_channels(
            candidates,
            hydrator,
            sel,
            query,
            mode=mode,
            top_k=top_k,
            fanout=fanout,
            seed_kinds=seed_kinds,
            predicates=predicates,
            ranking_kwargs=ranking_kwargs,
        )
        if hops > 0 and sel.entity_ids:
            _expand_indexed_hops(
                candidates, hydrator, sel, hops=hops, fanout=fanout, predicates=predicates
            )
        return _finalize_context(
            sel,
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
        )


def _seed_graph_ids(
    entities_map: dict[str, EntityRecord],
    edges_map: dict[str, RelationshipRecord],
    sel: _Selection,
    entity_ids: tuple[str, ...] | None,
    relationship_ids: tuple[str, ...] | None,
) -> None:
    for eid in entity_ids or ():
        rec = entities_map.get(eid)
        if rec is None:
            continue
        if "Chunk" in rec.labels:
            sel.add_chunk(eid, "graph seed (entity_id)")
        else:
            sel.add_entity(eid, "graph seed (entity_id)")
    for rid in relationship_ids or ():
        rel = edges_map.get(rid)
        if rel is None or not positive_edge(rel):
            continue
        sel.add_edge(rid, 0, "graph seed (relationship_id)")
        for ep in (rel.source_id, rel.target_id):
            if ep in entities_map and "Chunk" not in entities_map[ep].labels:
                sel.add_entity(ep, "relation endpoint")


def _seed_graph_nodes_by_filter(
    full_entities: tuple[EntityRecord, ...],
    entities_map: dict[str, EntityRecord],
    sel: _Selection,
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
            if isinstance(owner, str) and owner in entities_map:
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
    sel: _Selection,
    *,
    query: str,
    top_k: int,
    entity_ids: tuple[str, ...] | None,
    relationship_ids: tuple[str, ...] | None,
    labels: tuple[str, ...] | None,
    predicates: tuple[str, ...] | None,
) -> None:
    _seed_graph_ids(entities_map, edges_map, sel, entity_ids, relationship_ids)
    label_set = set(labels) if labels else None
    pred_set = set(predicates) if predicates else None
    q_lower = query.strip().casefold()
    if label_set is not None or (q_lower and not entity_ids and not relationship_ids):
        _seed_graph_nodes_by_filter(
            full_entities, entities_map, sel, label_set=label_set, q_lower=q_lower, top_k=top_k
        )
    if pred_set is not None and not entity_ids and not relationship_ids and label_set is None:
        matched_rels = [
            rel for rel in full_relationships if positive_edge(rel) and rel.predicate_id in pred_set
        ]
        for rel in sorted(matched_rels, key=lambda r: r.relationship_id)[:top_k]:
            sel.add_edge(rel.relationship_id, 0, f"graph seed (predicate:{rel.predicate_id})")
            for ep in (rel.source_id, rel.target_id):
                if ep in entities_map and "Chunk" not in entities_map[ep].labels:
                    sel.add_entity(ep, "relation endpoint")


def _expand_graph_hops(
    full_relationships: tuple[RelationshipRecord, ...],
    entities_map: dict[str, EntityRecord],
    sel: _Selection,
    *,
    hops: int,
    fanout: int,
    pred_set: set[str] | None,
) -> None:
    out_adj: dict[str, list[RelationshipRecord]] = {}
    in_adj: dict[str, list[RelationshipRecord]] = {}
    for rel in full_relationships:
        if not positive_edge(rel) or rel.predicate_id in _SKIP_GRAPH_PREDICATES:
            continue
        if rel.predicate_id == "PART_OF" and (pred_set is None or "PART_OF" not in pred_set):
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
            for direction, adj in (("outgoing", out_adj), ("incoming", in_adj)):
                rels = [
                    r
                    for r in adj.get(node_id, ())
                    if pred_set is None or r.predicate_id in pred_set
                ][:fanout]
                for rel in rels:
                    sel.add_edge(
                        rel.relationship_id, hop, f"hop-{hop} {direction} via {rel.predicate_id}"
                    )
                    peer = rel.target_id if direction == "outgoing" else rel.source_id
                    if (
                        peer in entities_map
                        and "Chunk" not in entities_map[peer].labels
                        and peer not in sel.entity_ids
                    ):
                        next_frontier.add(peer)
                        sel.add_entity(peer, f"hop-{hop} neighbor via {rel.predicate_id}")
        frontier = next_frontier


def _retrieve_graph_local(
    graph: GestaltGraphStore,
    policy: WritePolicy,
    query: str,
    *,
    local_pin: LocalPin,
    top_k: int,
    hops: int,
    fanout: int,
    max_tokens: int | None,
    entity_ids: tuple[str, ...] | None,
    relationship_ids: tuple[str, ...] | None,
    labels: tuple[str, ...] | None,
    predicates: tuple[str, ...] | None,
) -> RetrievalContext:
    if not any((entity_ids, relationship_ids, labels, predicates, query.strip())):
        raise ValueError(
            "mode='graph' requires entity_ids, relationship_ids, labels, predicates, or a query"
        )
    scope = _local_scope(graph, policy, local_pin.point)
    with GestaltReadSessionFactory(graph).open(scope) as session:
        reader = session.reader
        sel = _Selection()
        if (
            hops == 0
            and labels is None
            and predicates is None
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
            for eid, rec in entities_map.items():
                if "Chunk" in rec.labels:
                    sel.add_chunk(eid, "graph seed (entity_id)")
                else:
                    sel.add_entity(eid, "graph seed (entity_id)")
            return _finalize_context(
                sel,
                query=query,
                mode="graph",
                point=local_pin.point,
                entities_map=entities_map,
                edges_map={},
                evidence_map={ev.evidence_id: ev for ev in result.evidence},
                max_tokens=max_tokens,
                metadata_scans=0,
                hydrated_records=len(entities_map),
                embed_calls=0,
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
            sel,
            query=query,
            top_k=top_k,
            entity_ids=entity_ids,
            relationship_ids=relationship_ids,
            labels=labels,
            predicates=predicates,
        )
        if hops > 0 and sel.entity_ids:
            _expand_graph_hops(
                full.relationships,
                entities_map,
                sel,
                hops=hops,
                fanout=fanout,
                pred_set=set(predicates) if predicates else None,
            )
        for ent in sorted(full.entities, key=lambda e: e.entity_id):
            if len(sel.chunk_ids) >= top_k:
                break
            if "Chunk" in ent.labels and ent.entity_id not in sel.chunk_ids:
                owner = ent.properties.to_dict().get("owner")
                if isinstance(owner, str) and owner in sel.entity_ids:
                    sel.add_chunk(ent.entity_id, "passage of selected entity")
        return _finalize_context(
            sel,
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
        )


def retrieve_local(
    graph: GestaltGraphStore,
    policy: WritePolicy,
    index_dir: Path,
    query: str = "",
    *,
    mode: RetrievalMode = "hybrid",
    embedder: EmbeddingModel | None = None,
    ontology_fingerprint: str | None = None,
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
    candidate_k: int | None = None,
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
    local_pin = resolve_read_point(as_of=as_of, valid_time=valid_time, info_horizon=info_horizon)
    pred_tuple = tuple(predicates) if predicates is not None else None
    if mode == "graph":
        return _retrieve_graph_local(
            graph,
            policy,
            query,
            local_pin=local_pin,
            top_k=top_k,
            hops=hops,
            fanout=fanout,
            max_tokens=max_tokens,
            entity_ids=tuple(entity_ids) if entity_ids is not None else None,
            relationship_ids=tuple(relationship_ids) if relationship_ids is not None else None,
            labels=tuple(labels) if labels is not None else None,
            predicates=pred_tuple,
        )
    return _retrieve_indexed_local(
        graph,
        policy,
        index_dir,
        query,
        mode=mode,
        embedder=embedder,
        ontology_fingerprint=ontology_fingerprint,
        local_pin=local_pin,
        top_k=top_k,
        hops=hops,
        fanout=fanout,
        max_tokens=max_tokens,
        seed_kinds=seed_kinds,
        predicates=pred_tuple,
        candidate_k=candidate_k,
    )
