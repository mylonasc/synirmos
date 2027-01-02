"""Unified read-only hybrid (Dense + BM25) + graph search API over TBox and ABox.

Exposes one coherent search service for ontology mapping, entity disambiguation,
and context retrieval while keeping TBox (immutable per ontology fingerprint) and
ABox (commit-pinned & scoped) indexes strictly separated.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from time import perf_counter
from typing import Any

from ..core.contracts import json_fingerprint
from ..core.logging import get_logger, log_stage
from ..embeddings.hybrid import EmbeddingModel, ItemKind, SearchMode
from ..processing.ontology.hybrid_index import (
    OntologyHybridIndex,
    OntologySearchHit,
    OntologyTermCard,
    OntologyTermKind,
)
from ..processing.ontology.vocabulary import OntologySlice
from ..storage.hybrid import StaleIndexError
from .context import RetrievalContext, RetrievalMode

OntologyLike = Any
KnowledgeBaseLike = Any

_LOGGER = get_logger(__name__)
_TBOX_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="synirmos-tbox")


@dataclass(frozen=True)
class TBoxExposureReceipt:
    """Auditable receipt of every ontology class/property exposed to a caller or agent."""

    ontology_fingerprint: str
    generation_id: str | None
    term_ids: tuple[str, ...]
    external_ids: tuple[str, ...]
    fingerprint: str

    @classmethod
    def from_terms(
        cls,
        *,
        ontology_fingerprint: str,
        generation_id: str | None,
        term_ids: Iterable[str],
        external_ids: Iterable[str] = (),
    ) -> TBoxExposureReceipt:
        ordered_terms = tuple(sorted({str(t) for t in term_ids if t}))
        ordered_ext = tuple(sorted({str(e) for e in external_ids if e}))
        fp = json_fingerprint(
            {
                "kind": "tbox-exposure-v1",
                "ontology_fingerprint": ontology_fingerprint,
                "generation_id": generation_id,
                "term_ids": list(ordered_terms),
            }
        )
        return cls(
            ontology_fingerprint=ontology_fingerprint,
            generation_id=generation_id,
            term_ids=ordered_terms,
            external_ids=ordered_ext,
            fingerprint=fp,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "ontology_fingerprint": self.ontology_fingerprint,
            "generation_id": self.generation_id,
            "term_ids": list(self.term_ids),
            "external_ids": list(self.external_ids),
            "fingerprint": self.fingerprint,
        }


@dataclass(frozen=True)
class GraphEntityCard:
    """Compact scoped entity summary with 1-hop neighborhood and citations."""

    entity_id: str
    name: str
    labels: tuple[str, ...]
    ontology_class: str | None
    properties: Mapping[str, Any]
    neighbors: tuple[dict[str, Any], ...]
    citations: tuple[dict[str, Any], ...]
    exposure_fingerprint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "name": self.name,
            "labels": list(self.labels),
            "ontology_class": self.ontology_class,
            "properties": dict(self.properties),
            "neighbors": list(self.neighbors),
            "citations": list(self.citations),
            "exposure_fingerprint": self.exposure_fingerprint,
        }


@dataclass(frozen=True)
class UnifiedContextResult:
    """Typed unified result keeping TBox and ABox outputs cleanly separated."""

    query: str
    mode: SearchMode
    ontology_hits: tuple[OntologySearchHit, ...]
    ontology_slice: OntologySlice | None
    graph_context: RetrievalContext | None
    tbox_receipt: TBoxExposureReceipt | None
    abox_exposure_fingerprint: str | None
    query_embedding_calls: int
    elapsed_ms: float


def _entity_ontology_class(entity_props: Mapping[str, Any], labels: tuple[str, ...]) -> str | None:
    for key in ("ontology_class", "class_id"):
        val = entity_props.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return labels[0] if labels else None


class KnowledgeSearchService:
    """Unified read-only hybrid (Dense+BM25) + graph search API over TBox and ABox."""

    def __init__(
        self,
        *,
        kb: KnowledgeBaseLike | None = None,
        ontology: OntologyLike | None = None,
        ontology_index: OntologyHybridIndex | None = None,
        embeddings: EmbeddingModel | None = None,
    ) -> None:
        self._kb = kb
        self._ontology = ontology if ontology is not None else (kb._ontology if kb else None)
        self._ontology_index = ontology_index
        self._embeddings = (
            embeddings if embeddings is not None else (kb._embeddings if kb else None)
        )

    @classmethod
    def from_kb(
        cls,
        kb: KnowledgeBaseLike,
        *,
        ontology_index: OntologyHybridIndex | None = None,
        embeddings: EmbeddingModel | None = None,
    ) -> KnowledgeSearchService:
        """Create a unified search service bound to an open :class:`KnowledgeBase`."""
        return cls(
            kb=kb,
            ontology=kb._ontology,
            ontology_index=ontology_index,
            embeddings=embeddings if embeddings is not None else kb._embeddings,
        )

    def _require_ontology_index(self) -> OntologyHybridIndex:
        if self._ontology_index is not None:
            return self._ontology_index
        if self._kb is not None:
            opened = self._kb.ontology_index(embeddings=self._embeddings)
            if opened is not None:
                self._ontology_index = opened
                return opened
        raise StaleIndexError(
            "No ontology hybrid index is available; call kb.sync_ontology_index() "
            "or pass ontology_index= explicitly"
        )

    def _active_ontology(self) -> OntologyLike | None:
        if self._ontology_index is not None:
            return self._ontology_index.ontology
        return self._ontology

    def search_ontology(
        self,
        query: str,
        *,
        top_k: int = 10,
        mode: SearchMode = "hybrid",
        kind: OntologyTermKind | None = None,
        branch: str | None = None,
        subset: str | None = None,
        namespace: str | None = None,
        include_retired: bool = False,
        filters: Mapping[str, Any] | None = None,
        expand_hops: int = 0,
        max_classes: int = 20,
        max_predicates: int = 8,
        include_ancestors: bool = True,
        include_children: bool = False,
        extra_seed_ids: Iterable[str] = (),
        query_vector: Sequence[float] | None = None,
    ) -> tuple[tuple[OntologySearchHit, ...], OntologySlice | None, TBoxExposureReceipt]:
        """Search the ontology (TBox) and optionally expand top hits into an OntologySlice."""
        tbox_index = self._require_ontology_index()
        hits = tbox_index.search(
            query,
            top_k=top_k,
            mode=mode,
            kind=kind,
            branch=branch,
            subset=subset,
            namespace=namespace,
            include_retired=include_retired,
            filters=filters,
            query_vector=query_vector,
        )
        ontology_slice: OntologySlice | None = None
        term_ids: set[str] = {h.term_id for h in hits}
        external_ids: set[str] = {h.external_id for h in hits if h.external_id}

        if expand_hops > 0 or list(extra_seed_ids):
            seeds: list[OntologySearchHit | str] = list(hits)
            seeds.extend(extra_seed_ids)
            ontology_slice = tbox_index.expand_to_slice(
                seeds,
                max_classes=max_classes,
                max_predicates=max_predicates,
                hops=max(0, expand_hops),
                include_ancestors=include_ancestors,
                include_children=include_children,
            )
            for cls in ontology_slice.vocabulary.classes:
                term_ids.add(cls.class_id)
                if cls.external_id:
                    external_ids.add(cls.external_id)
            for prop in ontology_slice.vocabulary.properties:
                term_ids.add(prop.property_id)

        receipt = TBoxExposureReceipt.from_terms(
            ontology_fingerprint=tbox_index.ontology.fingerprint,
            generation_id=tbox_index.generation_id,
            term_ids=term_ids,
            external_ids=external_ids,
        )
        return hits, ontology_slice, receipt

    def get_ontology_term(
        self, identifier: str, *, max_children: int = 20
    ) -> tuple[OntologyTermCard | None, TBoxExposureReceipt]:
        """Fetch a compact structural card for one ontology class or property."""
        tbox_index = self._require_ontology_index()
        card = tbox_index.get_term(identifier, max_children=max_children)
        receipt = TBoxExposureReceipt.from_terms(
            ontology_fingerprint=tbox_index.ontology.fingerprint,
            generation_id=tbox_index.generation_id,
            term_ids=(card.term_id,) if card is not None else (),
            external_ids=(card.external_id,) if card is not None and card.external_id else (),
        )
        return card, receipt

    def search_graph(
        self,
        query: str = "",
        *,
        mode: RetrievalMode = "hybrid",
        top_k: int = 5,
        hops: int = 1,
        fanout: int = 10,
        max_tokens: int | None = None,
        entity_types: Iterable[str] | None = None,
        include_subclasses: bool = True,
        filters: Mapping[str, Any] | None = None,
        seed_filters: Mapping[str, Any] | None = None,
        relations: Iterable[str] | None = None,
        reasoning: bool = False,
        seed_kinds: tuple[ItemKind, ...] = ("chunk", "entity", "relation"),
        as_of: datetime | None = None,
        valid_time: datetime | None = None,
        info_horizon: datetime | None = None,
        query_vector: Sequence[float] | None = None,
    ) -> RetrievalContext:
        """Search the scoped, pinned knowledge graph (ABox)."""
        if self._kb is None:
            raise ValueError(
                "search_graph() requires a KnowledgeBase-backed KnowledgeSearchService"
            )
        from .local import retrieve_local

        return retrieve_local(
            self._kb._graph,
            self._kb._index_dir,
            query,
            mode=mode,
            embedder=self._embeddings,
            ontology_fingerprint=(
                None if self._kb._ontology is None else self._kb._ontology.fingerprint
            ),
            ontology_release=(None if self._kb._ontology is None else self._kb._ontology._release),
            top_k=top_k,
            hops=hops,
            fanout=fanout,
            max_tokens=max_tokens,
            as_of=as_of,
            valid_time=valid_time,
            info_horizon=info_horizon,
            seed_kinds=seed_kinds,
            relations=relations,
            filters=filters,
            seed_filters=seed_filters,
            entity_types=entity_types,
            include_subclasses=include_subclasses,
            reasoning=reasoning,
            query_vector=query_vector,
        )

    def get_graph_entity(
        self,
        entity_id: str,
        *,
        hops: int = 1,
        fanout: int = 10,
        as_of: datetime | None = None,
        valid_time: datetime | None = None,
        info_horizon: datetime | None = None,
        filters: Mapping[str, Any] | None = None,
    ) -> GraphEntityCard | None:
        """Read one scoped entity and its bounded neighborhood at a pinned horizon."""
        if self._kb is None:
            raise ValueError(
                "get_graph_entity() requires a KnowledgeBase-backed KnowledgeSearchService"
            )
        ctx = self._kb.retrieve(
            "",
            mode="graph",
            entity_ids=(entity_id,),
            hops=hops,
            fanout=fanout,
            as_of=as_of,
            valid_time=valid_time,
            info_horizon=info_horizon,
            filters=filters,
        )
        entities_by_id = {e.id: e for e in ctx.entities}
        target = entities_by_id.get(entity_id)
        if target is None:
            return None
        neighbors: list[dict[str, Any]] = []
        for rel in ctx.relations:
            if rel.source_id == entity_id and rel.target_id in entities_by_id:
                peer = entities_by_id[rel.target_id]
                neighbors.append(
                    {
                        "direction": "out",
                        "predicate": rel.predicate,
                        "peer_id": peer.id,
                        "peer_name": peer.name,
                        "peer_labels": list(peer.labels),
                    }
                )
            elif rel.target_id == entity_id and rel.source_id in entities_by_id:
                peer = entities_by_id[rel.source_id]
                neighbors.append(
                    {
                        "direction": "in",
                        "predicate": rel.predicate,
                        "peer_id": peer.id,
                        "peer_name": peer.name,
                        "peer_labels": list(peer.labels),
                    }
                )
        cite_map = {c.evidence_id: c for c in ctx.citations}
        citations = tuple(
            {
                "id": cid,
                "locator": cite_map[cid].locator,
                "quote": cite_map[cid].quote,
            }
            for cid in target.citation_ids
            if cid in cite_map
        )
        exposure_fp = json_fingerprint(
            {
                "entity_id": target.id,
                "neighbor_ids": sorted({n["peer_id"] for n in neighbors}),
                "valid_time": ctx.diagnostics.valid_time,
                "info_horizon": ctx.diagnostics.info_horizon,
            }
        )
        return GraphEntityCard(
            entity_id=target.id,
            name=target.name,
            labels=target.labels,
            ontology_class=_entity_ontology_class(target.properties, target.labels),
            properties=dict(target.properties),
            neighbors=tuple(neighbors),
            citations=citations,
            exposure_fingerprint=exposure_fp,
        )

    def search_context(
        self,
        query: str,
        *,
        mode: SearchMode = "hybrid",
        top_k_ontology: int = 10,
        top_k_graph: int = 5,
        hops: int = 1,
        fanout: int = 10,
        ontology_hops: int = 1,
        max_classes: int = 20,
        max_predicates: int = 8,
        branch: str | None = None,
        subset: str | None = None,
        namespace: str | None = None,
        entity_types: Iterable[str] | None = None,
        include_subclasses: bool = True,
        filters: Mapping[str, Any] | None = None,
        relations: Iterable[str] | None = None,
        reasoning: bool = False,
        cross_seed: bool = True,
        max_tokens: int | None = None,
        as_of: datetime | None = None,
        valid_time: datetime | None = None,
        info_horizon: datetime | None = None,
    ) -> UnifiedContextResult:
        """Search BOTH TBox and ABox with ONE shared query embedding and cross-seeding."""
        if not query.strip():
            raise ValueError("search_context() requires a non-blank query string")
        started = perf_counter()
        with log_stage("search.unified_context", mode=mode):
            has_tbox = self._ontology_index is not None or (
                self._kb is not None
                and self._kb.ontology_index(embeddings=self._embeddings) is not None
            )
            has_abox = self._kb is not None

            # Compute strictly ONE query embedding shared across TBox and ABox!
            shared_vector: list[float] | None = None
            query_embed_calls = 0
            if mode in ("hybrid", "vector") and (has_tbox or has_abox):
                if self._embeddings is None:
                    raise ValueError(
                        f"mode={mode!r} requires an embedding model configured on KnowledgeSearchService"
                    )
                shared_vector = self._embeddings.embed_query(query)
                query_embed_calls = 1

            # Start independent TBox candidate search concurrently with ABox search
            # (cross-seeded TBox slice expansion runs after ABox returns).
            tbox_index = self._require_ontology_index() if has_tbox else None
            tbox_future = None
            if tbox_index is not None and has_abox and self._kb is not None:
                tbox_future = _TBOX_POOL.submit(
                    tbox_index.search,
                    query,
                    top_k=top_k_ontology,
                    mode=mode,
                    branch=branch,
                    subset=subset,
                    namespace=namespace,
                    query_vector=shared_vector,
                )

            # 1. Scoped ABox search (with TBox subclass expansion on entity_types)
            graph_context: RetrievalContext | None = None
            abox_class_seeds: list[str] = []
            try:
                if has_abox and self._kb is not None:
                    should_search_graph = False
                    if (self._kb._index_dir / "pins.json").is_file():
                        should_search_graph = True
                    else:
                        status = self._kb.index_status(
                            as_of=as_of, valid_time=valid_time, info_horizon=info_horizon
                        )
                        should_search_graph = status.graph_commit > 0 or status.ready
                    if should_search_graph:
                        graph_context = self.search_graph(
                            query,
                            mode=mode,
                            top_k=top_k_graph,
                            hops=hops,
                            fanout=fanout,
                            max_tokens=max_tokens,
                            entity_types=entity_types,
                            include_subclasses=include_subclasses,
                            filters=filters,
                            relations=relations,
                            reasoning=reasoning,
                            as_of=as_of,
                            valid_time=valid_time,
                            info_horizon=info_horizon,
                            query_vector=shared_vector,
                        )
                        if cross_seed:
                            for ent in graph_context.entities:
                                cid = _entity_ontology_class(ent.properties, ent.labels)
                                if cid and cid not in abox_class_seeds:
                                    abox_class_seeds.append(cid)
            except BaseException:
                if tbox_future is not None:
                    tbox_future.cancel()
                raise

            # 2. TBox search + cross-seeded TBox graph expansion
            ontology_hits: tuple[OntologySearchHit, ...] = ()
            ontology_slice: OntologySlice | None = None
            tbox_receipt: TBoxExposureReceipt | None = None
            if tbox_index is not None:
                ontology_hits = (
                    tbox_future.result()
                    if tbox_future is not None
                    else tbox_index.search(
                        query,
                        top_k=top_k_ontology,
                        mode=mode,
                        branch=branch,
                        subset=subset,
                        namespace=namespace,
                        query_vector=shared_vector,
                    )
                )
                extra_seeds = abox_class_seeds if cross_seed else ()
                term_ids: set[str] = {h.term_id for h in ontology_hits}
                external_ids: set[str] = {h.external_id for h in ontology_hits if h.external_id}
                if ontology_hops > 0 or extra_seeds:
                    seeds: list[OntologySearchHit | str] = list(ontology_hits)
                    seeds.extend(extra_seeds)
                    ontology_slice = tbox_index.expand_to_slice(
                        seeds,
                        max_classes=max_classes,
                        max_predicates=max_predicates,
                        hops=max(0, ontology_hops),
                        include_ancestors=True,
                        include_children=False,
                    )
                    for cls in ontology_slice.vocabulary.classes:
                        term_ids.add(cls.class_id)
                        if cls.external_id:
                            external_ids.add(cls.external_id)
                    for prop in ontology_slice.vocabulary.properties:
                        term_ids.add(prop.property_id)
                tbox_receipt = TBoxExposureReceipt.from_terms(
                    ontology_fingerprint=tbox_index.ontology.fingerprint,
                    generation_id=tbox_index.generation_id,
                    term_ids=term_ids,
                    external_ids=external_ids,
                )

            abox_fp: str | None = None
            if graph_context is not None:
                abox_fp = json_fingerprint(
                    {
                        "generation_id": graph_context.diagnostics.generation_id,
                        "valid_time": graph_context.diagnostics.valid_time,
                        "info_horizon": graph_context.diagnostics.info_horizon,
                        "entities": [e.id for e in graph_context.entities],
                        "relations": [r.id for r in graph_context.relations],
                        "passages": [p.id for p in graph_context.passages],
                    }
                )

            elapsed_ms = (perf_counter() - started) * 1000.0
            _LOGGER.debug(
                "Unified search_context finished in %.1fms (tbox_hits=%d abox_entities=%d embeds=%d)",
                elapsed_ms,
                len(ontology_hits),
                len(graph_context.entities) if graph_context is not None else 0,
                query_embed_calls,
            )
            return UnifiedContextResult(
                query=query,
                mode=mode,
                ontology_hits=ontology_hits,
                ontology_slice=ontology_slice,
                graph_context=graph_context,
                tbox_receipt=tbox_receipt,
                abox_exposure_fingerprint=abox_fp,
                query_embedding_calls=query_embed_calls,
                elapsed_ms=elapsed_ms,
            )
