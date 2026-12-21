"""Bounded whole-context reference retrieval with trusted same-pin ontology policy.

This is a small-corpus reference, not an indexed large-corpus retrieval engine.
The configured provider admits one complete context; no truncated prefix is
ranked as if complete, and traversal never repeats whole-scope reads.
"""

from __future__ import annotations

from ..core.context import ContextRequest, ResultStatus
from ..core.extraction import ClaimPolarity
from ..core.graph import ApprovalStatus, GraphScope, RelationshipRecord
from ..core.limits import ReadLimitError
from ..processing.ontology.artifacts import validate_release
from ..processing.ontology.context import OntologyContextProvider
from ..processing.ontology.models import OntologyRelease, OntologyStatus


def contextual_predicates(release: OntologyRelease) -> tuple[str, ...]:
    """Inspect validated metadata; this helper alone grants no policy authority."""
    validate_release(release)
    return tuple(
        sorted(
            p.property_id
            for p in release.properties
            if p.contextualizing and p.status == OntologyStatus.ACTIVE
        )
    )


def _require_arguments(
    scope: GraphScope,
    reader,
    expected_release_id: str | None,
    top_k: int,
    max_hops: int,
    max_fanout: int,
) -> None:
    if (
        any(type(n) is not int for n in (top_k, max_hops, max_fanout))
        or top_k < 1
        or max_hops < 0
        or max_fanout < 1
    ):
        raise ValueError("retrieval bounds must be positive integers (hops may be zero)")
    if reader.scope != scope:
        raise ValueError("retrieval scope differs from the borrowed reader")
    if scope.approvals != (ApprovalStatus.APPROVED,):
        raise ValueError("retrieval requires an approved-only scope")
    if expected_release_id is not None and (
        not isinstance(expected_release_id, str) or not expected_release_id.strip()
    ):
        raise ValueError("expected activation ID must be a nonblank string")


def _load_policy(scope: GraphScope, reader, ontology, expected_release_id: str | None):
    activation = scope.snapshot.ontology_release
    policy = (
        ontology.select(reader=reader)
        if activation is None
        else ontology.select_pinned(reader=reader)
    )
    if policy.context.request.scope != scope:
        raise ValueError("ontology provider returned a different scope/pin")
    if any(
        key is not None and key != policy.activation_id for key in (activation, expected_release_id)
    ):
        raise ValueError("retrieval policy differs from the expected activation ID")
    context = policy.context
    if activation is not None:
        # Exact policy selection does not also supply the reference search corpus.
        request = ContextRequest(subject_id="retrieval:reference", scope=scope)
        context = reader.read(request)
        if context.request != request:
            raise ValueError("reader returned a different retrieval selection")
        if context.status != ResultStatus.COMPLETE:
            raise ReadLimitError(
                "reference retrieval requires a complete scoped selection", usage=context.usage
            )
    context.usage.check(scope.limits)
    return policy, context


def _positive_edge(record: RelationshipRecord) -> bool:
    """Ordinary traversal admits only positive, unqualified world-state edges."""
    fields = record.properties.to_dict()
    return (
        fields.get("polarity", ClaimPolarity.POSITIVE) == ClaimPolarity.POSITIVE
        and fields.get("epistemic_world", "world") == "world"
        and fields.get("holder_agent_id") is None
    )


def _lexical_chunks(context, query_text: str, top_k: int):
    chunks = sorted(
        (
            e
            for e in context.entities
            if "Chunk" in e.labels
            and query_text.casefold() in str(e.properties.to_dict().get("text", "")).casefold()
        ),
        key=lambda e: e.entity_id,
    )[:top_k]
    chunk_ids = {e.entity_id for e in chunks}
    mentions = [
        r
        for r in context.relationships
        if r.predicate_id == "MENTIONS" and r.source_id in chunk_ids and _positive_edge(r)
    ]
    return chunks, chunk_ids, mentions


def _traverse(context, seeds, allowed, max_hops: int, max_fanout: int):
    adjacency: dict[str, list] = {}
    for rel in context.relationships:
        if rel.predicate_id in allowed and _positive_edge(rel):
            adjacency.setdefault(rel.source_id, []).append(rel)
    visited, frontier, traversed = set(seeds), seeds, {}
    for _ in range(max_hops):
        next_frontier = []
        for entity in sorted(frontier)[:max_fanout]:
            neighbors = sorted(adjacency.get(entity, ()), key=lambda r: r.relationship_id)[
                :max_fanout
            ]
            for rel in neighbors:
                traversed[rel.relationship_id] = rel
                if rel.target_id not in visited:
                    visited.add(rel.target_id)
                    next_frontier.append(rel.target_id)
        frontier = next_frontier
        if not frontier:
            break
    return visited, traversed


def retrieve(
    query_text: str,
    scope: GraphScope,
    *,
    reader,
    ontology: OntologyContextProvider,
    expected_release_id: str | None = None,
    top_k: int = 3,
    max_hops: int = 2,
    max_fanout: int = 10,
) -> dict:
    """Use a trusted host-configured provider, never a caller-authoritative release.

    Scope must admit the domain, evidence and ontology data together. Physical
    guarantees are negotiated by the reader before native work; unknown usage
    remains unknown. Corpus/output admission is not a hard RSS/time guarantee.
    """
    _require_arguments(scope, reader, expected_release_id, top_k, max_hops, max_fanout)
    policy, context = _load_policy(scope, reader, ontology, expected_release_id)
    allowed = contextual_predicates(policy.release)
    entities = {e.entity_id: e for e in context.entities}
    chunks, chunk_ids, mentions = _lexical_chunks(context, query_text, top_k)
    seeds = sorted({r.target_id for r in mentions})
    visited, traversed = _traverse(context, seeds, allowed, max_hops, max_fanout)
    selected = [*chunks, *(entities[i] for i in sorted(visited)), *mentions, *traversed.values()]
    citations, missing = _citations(selected, context.evidence)
    return {
        "query": query_text,
        "status": "partial" if missing else "complete",
        "chunk_ids": sorted(chunk_ids),
        "entity_ids": seeds,
        "traversed": [(r.source_id, r.predicate_id, r.target_id) for r in traversed.values()],
        "citations": citations,
        "gaps": ["selected records lack complete cited source evidence"] if missing else [],
        "uncited_record_ids": sorted(missing),
        "predicates": allowed,
        "ontology_release_id": policy.activation_id,
        "scope_fingerprint": scope.fingerprint,
        "snapshot_id": scope.snapshot.snapshot_id,
        "admitted_context_fingerprint": context.fingerprint,
        "compilation": policy.compilation.model_dump(mode="json"),
        "metrics": {
            "top_k": top_k,
            "chunks": len(chunks),
            "entities": len(seeds),
            "traversed_edges": len(traversed),
            "candidates": context.usage.candidates,
            "read_bytes": context.usage.read_bytes,
            "output_bytes": context.usage.output_bytes,
            "results": context.usage.results,
        },
    }


def _citations(selected, evidence):
    by_id, citations, missing = {e.evidence_id: e for e in evidence}, {}, set()
    for record in selected:
        identity = record.entity_id if hasattr(record, "entity_id") else record.relationship_id
        if not record.evidence_ids:
            missing.add(identity)
        for evidence_id in record.evidence_ids:
            item = by_id[evidence_id]
            quote = item.properties.to_dict().get("quote")
            if (
                item.span is None
                or not isinstance(quote, str)
                or len(quote.encode("utf-8")) != item.span.end - item.span.start
            ):
                missing.add(identity)
                continue
            citations[evidence_id] = {
                "evidence_id": evidence_id,
                "version_id": item.version_id,
                "quote": quote,
                "span": item.span.model_dump(mode="json"),
                "source_instance": item.visibility.source_instance,
            }
    return [citations[i] for i in sorted(citations)], missing
