"""Bounded tag-driven traversal over pinned scopes; lexical entry for the PoC."""

from __future__ import annotations

from ..core.context import ContextRequest, KnowledgeQuery
from ..core.graph import GraphScope
from ..core.limits import ReadUsage
from ..processing.ontology.models import OntologyRelease


def contextual_predicates(release: OntologyRelease) -> tuple[str, ...]:
    return tuple(sorted(p.property_id for p in release.properties if p.contextualizing))


def retrieve(
    query_text: str,
    scope: GraphScope,
    *,
    reader,
    release: OntologyRelease,
    top_k: int = 3,
    max_hops: int = 2,
    max_fanout: int = 10,
) -> dict:
    """Lexical top-k chunks, MENTIONS hop, then contextualizing-tagged traversal.

    Scope enforcement, horizon selection and pinning come from the borrowed reader;
    tag behavior changes only via the approved release bound to the scope.
    """
    if top_k < 1 or max_hops < 0 or max_fanout < 1:
        raise ValueError("retrieval bounds must be positive")
    usage = ReadUsage(candidates=0, read_bytes=0)

    def read(request):
        nonlocal usage
        result = reader.read(request)
        usage = usage.add(result.usage)
        usage.check(scope.limits)
        return result

    allowed = contextual_predicates(release)
    # 1. Lexical entry: text-matched chunks via the scoped reader.
    chunks = read(
        ContextRequest(
            subject_id="retrieval:query", scope=scope, query=KnowledgeQuery(text=query_text)
        )
    )
    chunk_ids = sorted({e.entity_id for e in chunks.entities if "Chunk" in e.labels})[:top_k]
    # 2. MENTIONS hop chunk -> entity (query all MENTIONS, filter to seeds in Python
    # to preserve endpoint delivery guarantees on the small PoC corpus).
    mentions = read(
        ContextRequest(
            subject_id="retrieval:mentions",
            scope=scope,
            query=KnowledgeQuery(predicate_ids=("MENTIONS",)),
        )
    )
    seeds = sorted({r.target_id for r in mentions.relationships if r.source_id in set(chunk_ids)})
    # 3. Bounded tag-driven traversal from seeds.
    visited, frontier = set(seeds), list(seeds)
    traversed: list = []
    for _ in range(max_hops):
        next_frontier = []
        for entity in sorted(frontier)[:max_fanout]:
            out = read(
                ContextRequest(
                    subject_id=f"retrieval:traverse:{entity}",
                    scope=scope,
                    query=KnowledgeQuery(
                        predicate_ids=tuple(allowed) if allowed else ("__none__",),
                    ),
                )
            )
            related = [r for r in out.relationships if r.source_id == entity]
            for rel in sorted(related, key=lambda r: r.relationship_id)[:max_fanout]:
                traversed.append(rel)
                if rel.target_id not in visited:
                    visited.add(rel.target_id)
                    next_frontier.append(rel.target_id)
        frontier = next_frontier
        if not frontier:
            break
    cites = sorted(
        set(chunk_ids) | {r.source_id for r in traversed} | {r.target_id for r in traversed}
    )
    return {
        "query": query_text,
        "chunk_ids": chunk_ids,
        "entity_ids": sorted(seeds),
        "traversed": [(r.source_id, r.predicate_id, r.target_id) for r in traversed],
        "citations": cites,
        "predicates": allowed,
        "metrics": {
            "top_k": top_k,
            "chunks": len(chunk_ids),
            "entities": len(seeds),
            "traversed_edges": len(traversed),
            "candidates": usage.candidates,
            "read_bytes": usage.read_bytes,
            "output_bytes": usage.output_bytes,
            "results": usage.results,
        },
    }
