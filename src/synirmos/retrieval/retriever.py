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
from ..processing.ontology.context import OntologyContextProvider
from .rules import contextual_predicates, derived_facts, rule_declarations, traversal_rules

__all__ = ["contextual_predicates", "retrieve"]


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


def _traverse(context, seeds, allowed, max_hops: int, max_fanout: int, rules=None):
    """BFS over observed positive edges, plus opted-in declared single-step expansions.

    ``traversed`` stays observed-only: every entry is a stored record,
    including the base edges that ground derived edges. ``derived`` maps
    ``(derivation, source, predicate, target)`` to the base relationship IDs
    that support it; derived edges are never presented as stored records.
    """
    allowed_set = set(allowed)
    positive = [rel for rel in context.relationships if _positive_edge(rel)]
    observed_pairs = {(r.source_id, r.predicate_id, r.target_id) for r in positive}
    forward: dict[str, list[tuple[RelationshipRecord, tuple | None]]] = {}
    backward: dict[str, list[tuple[RelationshipRecord, tuple | None]]] = {}
    for rel in positive:
        pair = (rel.source_id, rel.predicate_id, rel.target_id)
        if rel.predicate_id in allowed_set:
            forward.setdefault(rel.source_id, []).append((rel, None))
        if rules is None:
            continue
        for fact in derived_facts(rules, *pair):
            if fact[1:] in observed_pairs:
                continue  # already an observed record under the derived predicate
            if fact[1] == rel.source_id:
                forward.setdefault(rel.source_id, []).append((rel, fact))
            elif fact[1] == rel.target_id:
                backward.setdefault(rel.target_id, []).append((rel, fact))
    visited, frontier, traversed = set(seeds), seeds, {}
    derived: dict[tuple[str, str, str, str], set[str]] = {}
    for _ in range(max_hops):
        next_frontier = []
        for entity in sorted(frontier)[:max_fanout]:
            entries = sorted(
                [*forward.get(entity, ()), *backward.get(entity, ())],
                key=lambda item: (item[0].relationship_id, item[1] or ()),
            )[:max_fanout]
            for rel, fact in entries:
                traversed[rel.relationship_id] = rel
                if fact is None:
                    reached = rel.target_id
                else:
                    derived.setdefault(fact, set()).add(rel.relationship_id)
                    reached = rel.source_id if rel.target_id == entity else rel.target_id
                if reached not in visited:
                    visited.add(reached)
                    next_frontier.append(reached)
        frontier = next_frontier
        if not frontier:
            break
    return visited, traversed, derived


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
    include_inferred: bool = False,
) -> dict:
    """Use a trusted host-configured provider, never a caller-authoritative release.

    Scope must admit the domain, evidence and ontology data together. Physical
    guarantees are negotiated by the reader before native work; unknown usage
    remains unknown. Corpus/output admission is not a hard RSS/time guarantee.

    With ``include_inferred`` the traversal also follows the pinned release's
    declared inverse/symmetric/subproperty steps. Derived edges are reported
    only under ``derived``, each citing the observed base edge; ``traversed``
    and every cited record stay observed.
    """
    _require_arguments(scope, reader, expected_release_id, top_k, max_hops, max_fanout)
    policy, context = _load_policy(scope, reader, ontology, expected_release_id)
    allowed = contextual_predicates(policy.release)
    rules = traversal_rules(policy.release, allowed) if include_inferred else None
    entities = {e.entity_id: e for e in context.entities}
    chunks, chunk_ids, mentions = _lexical_chunks(context, query_text, top_k)
    seeds = sorted({r.target_id for r in mentions})
    visited, traversed, derived = _traverse(context, seeds, allowed, max_hops, max_fanout, rules)
    selected = [*chunks, *(entities[i] for i in sorted(visited)), *mentions, *traversed.values()]
    citations, missing = _citations(selected, context.evidence)
    return {
        "query": query_text,
        "status": "partial" if missing else "complete",
        "chunk_ids": sorted(chunk_ids),
        "entity_ids": seeds,
        "traversed": [(r.source_id, r.predicate_id, r.target_id) for r in traversed.values()],
        "derived": [
            {
                "derivation": fact[0],
                "source_id": fact[1],
                "predicate_id": fact[2],
                "target_id": fact[3],
                "base_relationship_ids": sorted(bases),
            }
            for fact, bases in sorted(derived.items(), key=lambda item: item[0])
        ],
        "inference": {
            "enabled": include_inferred,
            "mode": "declared-single-step" if include_inferred else "off",
            "declarations": rule_declarations(policy.release) if include_inferred else {},
            "note": (
                "expansions mirror single declaration steps of the pinned release; "
                "rule composition and transitive closure remain native entailment "
                "reported with proofs by point reasoning"
                if include_inferred
                else "traversal is observed-only"
            ),
        },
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
            "derived_edges": len(derived),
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
