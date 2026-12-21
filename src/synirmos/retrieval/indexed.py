"""Opt-in scoped candidate ranking and same-pin cited traversal."""

from typing import Protocol

from ..core.context import ContextRequest, ContextResult, KnowledgeQuery, ResultStatus
from ..core.contracts import json_fingerprint
from ..core.limits import ReadLimitError, ReadUsage
from ..core.ports.knowledge import KnowledgeReader
from ..embeddings.hybrid import ItemKind, MetadataFilter, SearchMode
from ..processing.ontology.context import ApprovedOntologyContext
from .graph_hybrid import GraphCandidate, GraphLink
from .retriever import _citations, _positive_edge, _require_arguments, contextual_predicates


class CandidateSession(Protocol):
    """Trusted host-selected ranking and edge pointers tied to one borrowed reader."""

    @property
    def reader(self) -> KnowledgeReader: ...

    def search(
        self,
        query: str,
        *,
        top_k: int,
        mode: SearchMode,
        kind: ItemKind | None,
        metadata_filter: MetadataFilter | None,
    ) -> tuple[GraphCandidate, ...]: ...

    def outgoing(
        self, source_ids: tuple[str, ...], predicates: tuple[str, ...], *, fanout: int
    ) -> tuple[GraphLink, ...]: ...


class PinnedOntologyProvider(Protocol):
    def select_pinned(self, *, reader: KnowledgeReader) -> ApprovedOntologyContext: ...


class IndexedRetrievalError(RuntimeError):
    """The selected records did not match the pinned candidate generation."""


class _SelectedReads:
    def __init__(self, reader: KnowledgeReader):
        self._reader = reader
        self.scope, self.capabilities = reader.scope, reader.capabilities
        self.usage = ReadUsage(candidates=0, read_bytes=0)
        self.fingerprints: list[str] = []
        self.entities, self.edges, self.evidence = {}, {}, {}

    def read(self, request: ContextRequest) -> ContextResult:
        if (
            request.scope != self.scope
            or request.query.entity_ids is None
            or request.query.relationship_ids is None
        ):
            raise ValueError("indexed retrieval requires an explicit same-pin ID selection")
        context = self._reader.read(request)
        if context.request != request:
            raise IndexedRetrievalError("reader returned a different selection")
        self.usage = self.usage.add(context.usage)
        self.usage.check(self.scope.limits)
        if context.status != ResultStatus.COMPLETE or context.gaps:
            raise ReadLimitError(
                "indexed retrieval requires a complete selected read", usage=self.usage
            )
        self.fingerprints.append(context.fingerprint)
        return context

    def hydrate(self, nodes=(), links: tuple[GraphLink, ...] = ()) -> None:
        pending = tuple(link for link in links if link.relationship_id not in self.edges)
        nodes = tuple(sorted(set(nodes) - self.entities.keys()))
        if nodes or pending:
            context = self.read(
                ContextRequest(
                    subject_id="retrieval:indexed",
                    scope=self.scope,
                    query=KnowledgeQuery(
                        entity_ids=(
                            *nodes,
                            *(i for link in pending for i in (link.source_id, link.target_id)),
                        ),
                        relationship_ids=tuple(link.relationship_id for link in pending),
                    ),
                )
            )
            self.entities.update((r.entity_id, r) for r in context.entities)
            self.edges.update((r.relationship_id, r) for r in context.relationships)
            self.evidence.update((r.evidence_id, r) for r in context.evidence)
        for link in links:
            edge = self.edges.get(link.relationship_id)
            if edge is None or (
                edge.version_id,
                edge.source_id,
                edge.target_id,
                edge.predicate_id,
            ) != (link.version_id, link.source_id, link.target_id, link.predicate_id):
                raise IndexedRetrievalError("candidate edge differs from the pinned graph record")


def retrieve_indexed(
    query_text: str,
    *,
    candidates: CandidateSession,
    ontology: PinnedOntologyProvider,
    top_k: int = 3,
    max_hops: int = 2,
    max_fanout: int = 10,
    mode: SearchMode = "hybrid",
    metadata_filter: MetadataFilter | None = None,
) -> dict:
    """Rank chunk seeds, then hydrate and cite approved evidence at the exact pin.

    Uses the same traversal policy as the lexical reference, with a fanout bound
    on MENTIONS as well. No full graph read or fallback. The host supplies both
    trusted ports; neither can be selected by a model reply. Logical bounds and
    cumulative returned bytes are not physical backend work guarantees.
    """
    reader = candidates.reader
    scope = reader.scope
    _require_arguments(scope, reader, None, top_k, max_hops, max_fanout)
    activation = scope.snapshot.ontology_release
    if activation is None:
        raise ValueError("indexed retrieval requires an exact ontology activation pin")
    reads = _SelectedReads(reader)
    policy = ontology.select_pinned(reader=reads)
    if policy.context.request.scope != scope or policy.activation_id != activation:
        raise IndexedRetrievalError("ontology provider returned a different scope or activation")
    allowed = contextual_predicates(policy.release)
    hits = candidates.search(
        query_text, top_k=top_k, mode=mode, kind="chunk", metadata_filter=metadata_filter
    )
    chunk_ids = tuple(hit.record_id for hit in hits)
    reads.hydrate(chunk_ids)
    for hit in hits:
        chunk = reads.entities.get(hit.record_id)
        if chunk is None or chunk.version_id != hit.version_id or "Chunk" not in chunk.labels:
            raise IndexedRetrievalError("candidate chunk differs from the pinned graph record")

    mentions = candidates.outgoing(chunk_ids, ("MENTIONS",), fanout=max_fanout)
    reads.hydrate(links=mentions)
    mentions = tuple(link for link in mentions if _positive_edge(reads.edges[link.relationship_id]))
    seeds = {link.target_id for link in mentions}
    visited, frontier, traversed = set(seeds), seeds, {}
    for _ in range(max_hops):
        if not frontier or not allowed:
            break
        links = candidates.outgoing(
            tuple(sorted(frontier)[:max_fanout]), allowed, fanout=max_fanout
        )
        reads.hydrate(links=links)
        links = tuple(link for link in links if _positive_edge(reads.edges[link.relationship_id]))
        traversed.update((link.relationship_id, link) for link in links)
        frontier = {link.target_id for link in links} - visited
        visited.update(frontier)

    # Hydrated denials are not part of the positive result or its citations.
    selected_nodes = (*chunk_ids, *sorted(visited))
    selected_edges = (*mentions, *traversed.values())
    citations, missing = _citations(
        (
            *(reads.entities[key] for key in selected_nodes),
            *(reads.edges[link.relationship_id] for link in selected_edges),
        ),
        tuple(reads.evidence.values()),
    )
    return {
        "query": query_text,
        "status": "partial" if missing else "complete",
        "chunk_ids": list(chunk_ids),
        "entity_ids": sorted(seeds),
        "traversed": [(r.source_id, r.predicate_id, r.target_id) for r in traversed.values()],
        "citations": citations,
        "gaps": ["selected records lack complete cited source evidence"] if missing else [],
        "uncited_record_ids": sorted(missing),
        "predicates": allowed,
        "ontology_release_id": policy.activation_id,
        "scope_fingerprint": scope.fingerprint,
        "snapshot_id": scope.snapshot.snapshot_id,
        "admitted_context_fingerprint": json_fingerprint(reads.fingerprints),
        "compilation": policy.compilation.model_dump(mode="json"),
        "metrics": {
            "top_k": top_k,
            "chunks": len(chunk_ids),
            "entities": len(seeds),
            "traversed_edges": len(traversed),
            **reads.usage.model_dump(exclude={"schema_version"}),
        },
    }
