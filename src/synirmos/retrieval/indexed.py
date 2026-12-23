"""Opt-in scoped candidate ranking and same-pin cited traversal."""

from time import perf_counter
from typing import Protocol

from ..core.context import ContextRequest, ContextResult, KnowledgeQuery, ResultStatus
from ..core.contracts import json_fingerprint
from ..core.limits import ReadLimitError, ReadUsage
from ..core.logging import get_logger, log_stage
from ..core.ports.knowledge import KnowledgeReader
from ..embeddings.hybrid import ItemKind, MetadataFilter, SearchMode
from ..processing.ontology.context import ApprovedOntologyContext
from .common import citations as collect_citations
from .common import positive_edge, require_arguments
from .graph_hybrid import GraphCandidate, GraphLink
from .rules import (
    InferenceRules,
    contextual_predicates,
    derived_facts,
    rule_declarations,
    traversal_rules,
)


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
        candidate_k: int | None = None,
    ) -> tuple[GraphCandidate, ...]: ...

    def outgoing(
        self, source_ids: tuple[str, ...], predicates: tuple[str, ...], *, fanout: int
    ) -> tuple[GraphLink, ...]: ...

    def incoming(
        self, target_ids: tuple[str, ...], predicates: tuple[str, ...], *, fanout: int
    ) -> tuple[GraphLink, ...]: ...


class PinnedOntologyProvider(Protocol):
    def select_pinned(self, *, reader: KnowledgeReader) -> ApprovedOntologyContext: ...


class IndexedRetrievalError(RuntimeError):
    """The selected records did not match the pinned candidate generation."""


_LOGGER = get_logger(__name__)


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


def _expand_one_hop(
    candidates: CandidateSession,
    reads: _SelectedReads,
    sources: tuple[str, ...],
    allowed: tuple[str, ...],
    rules: InferenceRules | None,
    max_fanout: int,
    traversed: dict[str, GraphLink],
    derived: dict[tuple[str, str, str, str], set[str]],
    observed_pairs: set[tuple[str, str, str]],
) -> set[str]:
    """One bounded fanout step: forward links plus, when opted in, reverse links.

    ``traversed`` records only hydrated observed edges (including the bases of
    derived steps); ``derived`` records labeled steps with their base IDs.
    Source-anchored steps (subproperty) come from forward adjacency, flipped
    steps (inverse/symmetric) only from links whose target is in-frontier.
    """
    allowed_set = set(allowed)
    next_frontier: set[str] = set()
    links = candidates.outgoing(
        sources, sorted(rules.forward_predicates) if rules else allowed, fanout=max_fanout
    )
    reads.hydrate(links=links)
    for link in links:
        if not positive_edge(reads.edges[link.relationship_id]):
            continue
        pair = (link.source_id, link.predicate_id, link.target_id)
        if link.predicate_id in allowed_set:
            observed_pairs.add(pair)
            traversed[link.relationship_id] = link
            next_frontier.add(link.target_id)
        if rules is None:
            continue
        for fact in derived_facts(rules, *pair):
            if fact[1] != link.source_id or fact[1:] in observed_pairs:
                continue
            derived.setdefault(fact, set()).add(link.relationship_id)
            traversed[link.relationship_id] = link
            next_frontier.add(link.target_id)
    if rules is None or not rules.reverse_predicates:
        return next_frontier
    reverse = candidates.incoming(sources, sorted(rules.reverse_predicates), fanout=max_fanout)
    reads.hydrate(links=reverse)
    for link in reverse:
        if not positive_edge(reads.edges[link.relationship_id]):
            continue
        pair = (link.source_id, link.predicate_id, link.target_id)
        for fact in derived_facts(rules, *pair):
            if fact[1] != link.target_id or fact[1:] in observed_pairs:
                continue
            derived.setdefault(fact, set()).add(link.relationship_id)
            traversed[link.relationship_id] = link
            next_frontier.add(link.source_id)
    return next_frontier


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
    include_inferred: bool = False,
    candidate_k: int | None = None,
) -> dict:
    """Rank chunk seeds, then hydrate and cite approved evidence at the exact pin.

    Uses the same traversal policy as the lexical reference, with a fanout bound
    on MENTIONS as well. No full graph read or fallback. The host supplies both
    trusted ports; neither can be selected by a model reply. Logical bounds and
    cumulative returned bytes are not physical backend work guarantees.

    With ``include_inferred`` the traversal also follows the pinned release's
    declared inverse/symmetric/subproperty steps via the candidate session's
    incoming fanout. Derived edges appear only under ``derived``, each citing
    the hydrated observed base edge; ``traversed`` stays observed-only.
    """
    reader = candidates.reader
    scope = reader.scope
    require_arguments(scope, reader, None, top_k, max_hops, max_fanout)
    activation = scope.snapshot.ontology_release
    if activation is None:
        raise ValueError("indexed retrieval requires an exact ontology activation pin")
    started = perf_counter()
    with log_stage("retrieval.indexed", mode=mode, top_k=top_k, max_hops=max_hops):
        reads = _SelectedReads(reader)
        policy = ontology.select_pinned(reader=reads)
        if policy.context.request.scope != scope or policy.activation_id != activation:
            raise IndexedRetrievalError(
                "ontology provider returned a different scope or activation"
            )
        allowed = contextual_predicates(policy.release)
        rules = traversal_rules(policy.release, allowed) if include_inferred else None
        ranking = {} if candidate_k is None else {"candidate_k": candidate_k}
        hits = candidates.search(
            query_text,
            top_k=top_k,
            mode=mode,
            kind="chunk",
            metadata_filter=metadata_filter,
            **ranking,
        )
        chunk_ids = tuple(hit.record_id for hit in hits)
        reads.hydrate(chunk_ids)
        for hit in hits:
            chunk = reads.entities.get(hit.record_id)
            if chunk is None or chunk.version_id != hit.version_id or "Chunk" not in chunk.labels:
                raise IndexedRetrievalError("candidate chunk differs from the pinned graph record")

        mentions = candidates.outgoing(chunk_ids, ("MENTIONS",), fanout=max_fanout)
        reads.hydrate(links=mentions)
        mentions = tuple(
            link for link in mentions if positive_edge(reads.edges[link.relationship_id])
        )
        seeds = {link.target_id for link in mentions}
        visited, frontier, traversed = set(seeds), seeds, {}
        derived: dict[tuple[str, str, str, str], set[str]] = {}
        observed_pairs: set[tuple[str, str, str]] = set()
        for _ in range(max_hops):
            if not frontier or not allowed:
                break
            frontier = (
                _expand_one_hop(
                    candidates,
                    reads,
                    tuple(sorted(frontier)[:max_fanout]),
                    allowed,
                    rules,
                    max_fanout,
                    traversed,
                    derived,
                    observed_pairs,
                )
                - visited
            )
            visited.update(frontier)

        # Hydrated denials are not part of the positive result or its citations.
        selected_nodes = (*chunk_ids, *sorted(visited))
        selected_edges = (*mentions, *traversed.values())
        citations, missing = collect_citations(
            (
                *(reads.entities[key] for key in selected_nodes),
                *(reads.edges[link.relationship_id] for link in selected_edges),
            ),
            tuple(reads.evidence.values()),
        )
        _LOGGER.info(
            "Indexed retrieval finished in %.1fms: chunks=%d entities=%d traversed=%d derived=%d citations=%d",
            (perf_counter() - started) * 1000.0,
            len(chunk_ids),
            len(seeds),
            len(traversed),
            len(derived),
            len(citations),
        )
        return {
            "query": query_text,
            "status": "partial" if missing else "complete",
            "chunk_ids": list(chunk_ids),
            "entity_ids": sorted(seeds),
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
            "admitted_context_fingerprint": json_fingerprint(reads.fingerprints),
            "compilation": policy.compilation.model_dump(mode="json"),
            "metrics": {
                "top_k": top_k,
                "chunks": len(chunk_ids),
                "entities": len(seeds),
                "traversed_edges": len(traversed),
                "derived_edges": len(derived),
                **reads.usage.model_dump(exclude={"schema_version"}),
            },
        }
