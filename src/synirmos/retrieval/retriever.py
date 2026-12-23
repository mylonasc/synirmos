"""Bounded whole-context reference retrieval with trusted same-pin ontology policy.

This is a small-corpus reference, not an indexed large-corpus retrieval engine.
The configured provider admits one complete context; no truncated prefix is
ranked as if complete, and traversal never repeats whole-scope reads.
"""

from __future__ import annotations

from ..core.context import ContextRequest, ResultStatus
from ..core.graph import GraphScope, RelationshipRecord
from ..core.limits import ReadLimitError
from ..processing.ontology.context import OntologyContextProvider
from .common import citations as collect_citations
from .common import positive_edge, require_arguments
from .ranking import build_ranked_results, humanize_term, token_overlap_score
from .rules import contextual_predicates, derived_facts, rule_declarations, traversal_rules

__all__ = ["contextual_predicates", "retrieve"]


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
        if r.predicate_id == "MENTIONS" and r.source_id in chunk_ids and positive_edge(r)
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
    positive = [rel for rel in context.relationships if positive_edge(rel)]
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
    visited, frontier, traversed, hop_by_edge = set(seeds), seeds, {}, {}
    derived: dict[tuple[str, str, str, str], set[str]] = {}
    for hop in range(1, max_hops + 1):
        next_frontier = []
        for entity in sorted(frontier)[:max_fanout]:
            entries = sorted(
                [*forward.get(entity, ()), *backward.get(entity, ())],
                key=lambda item: (item[0].relationship_id, item[1] or ()),
            )[:max_fanout]
            for rel, fact in entries:
                traversed[rel.relationship_id] = rel
                hop_by_edge.setdefault(rel.relationship_id, hop)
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
    return visited, traversed, derived, hop_by_edge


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
    require_arguments(scope, reader, expected_release_id, top_k, max_hops, max_fanout)
    policy, context = _load_policy(scope, reader, ontology, expected_release_id)
    allowed = contextual_predicates(policy.release)
    rules = traversal_rules(policy.release, allowed) if include_inferred else None
    entities = {e.entity_id: e for e in context.entities}
    chunks, chunk_ids, mentions = _lexical_chunks(context, query_text, top_k)
    seeds = sorted({r.target_id for r in mentions})
    visited, traversed, derived, hop_by_edge = _traverse(
        context, seeds, allowed, max_hops, max_fanout, rules
    )
    selected = [*chunks, *(entities[i] for i in sorted(visited)), *mentions, *traversed.values()]
    citations, missing = collect_citations(selected, context.evidence)
    chunk_scores = {
        c.entity_id: max(
            0.2, token_overlap_score(query_text, str(c.properties.to_dict().get("text", "")))
        )
        for c in chunks
    }
    entity_scores = {
        eid: score
        for eid in seeds
        if (
            score := token_overlap_score(
                query_text, str(entities[eid].properties.to_dict().get("name", eid))
            )
        )
        > 0.0
    }
    relation_scores: dict[str, float] = {}
    for rel_id, rel in traversed.items():
        src = str(entities[rel.source_id].properties.to_dict().get("name", rel.source_id))
        dst = str(entities[rel.target_id].properties.to_dict().get("name", rel.target_id))
        rel_text = f"{src} {humanize_term(rel.predicate_id)} {dst}"
        rel_score = token_overlap_score(query_text, rel_text)
        if rel_score >= 0.45:
            relation_scores[rel_id] = rel_score
            hop_by_edge[rel_id] = 0
    ranked_results, citations = build_ranked_results(
        mode="reference",
        entities=entities,
        edges={r.relationship_id: r for r in (*mentions, *traversed.values())},
        citations=citations,
        chunk_scores=chunk_scores,
        entity_scores=entity_scores,
        relation_scores=relation_scores,
        mentions=tuple((r.source_id, r.target_id) for r in mentions),
        traversed_ids=tuple(traversed.keys()),
        hop_by_edge=hop_by_edge,
        derived=derived,
    )
    return {
        "query": query_text,
        "status": "partial" if missing else "complete",
        "chunk_ids": sorted(chunk_ids),
        "entity_ids": seeds,
        "ranked_results": ranked_results,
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
