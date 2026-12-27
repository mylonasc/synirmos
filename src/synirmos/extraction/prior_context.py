"""Task-specific prior-context retrieval and conservative entity linking for S6 ingestion."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from ..core.context import ContextRequest, ContextResult, EvidenceRecord, ResultStatus
from ..core.contracts import ArtifactSpec, json_fingerprint
from ..core.graph import EntityRecord, GraphScope, RelationshipRecord
from ..core.limits import ReadLimits
from ..core.temporal import ReadPoint
from ..embeddings.hybrid import EmbeddingModel
from ..parsing.ontology import class_id_for_native, native_label_map
from ..processing.ontology.models import OntologyRelease, OntologyStatus
from ..resolution.map import normalize
from ..retrieval.common import positive_edge
from ..retrieval.context import RetrievedPassage, display_name
from ..retrieval.filters import CompiledFilter, compile_filter
from ..retrieval.graph_hybrid import evidence_filter_metadata, record_filter_metadata
from ..retrieval.local import retrieve_local
from ..storage.backends.gestaltdb import GestaltGraphStore
from ..storage.hybrid import StaleIndexError
from ..storage.mappings.ontology_bundle import OntologyBundleMapper
from ..storage.readers import GestaltReadSessionFactory, current_commit
from ..storage.write_policy import WritePolicy

MissingIndexPolicy = Literal["error", "degrade"]
LinkDecisionStatus = Literal["reused_exact_id", "candidate", "ambiguous", "new"]

_PRIOR_PROVIDER_SPEC = ArtifactSpec(
    implementation="synirmos.extraction.prior_context:select_prior_context",
    implementation_version="1",
    config_fingerprint=json_fingerprint("s6-prior-context-v1"),
)
_PRIOR_READ_LIMITS = ReadLimits(max_results=2048, max_output_bytes=16 * 1024 * 1024)
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "by",
        "for",
        "from",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "to",
        "was",
        "with",
    }
)
_INTERNAL_LABELS: frozenset[str] = frozenset(
    {
        "Chunk",
        "Document",
        "Section",
        "Table",
        "Figure",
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


@dataclass(frozen=True)
class _GraphPriorSnapshot:
    """Frozen, batch-scoped graph-prior snapshot avoiding repeated full scans."""

    scope: GraphScope
    incomplete: bool
    admitted_entities: Mapping[str, EntityRecord]
    admitted_edges: tuple[RelationshipRecord, ...]
    evidence_by_id: Mapping[str, EvidenceRecord]
    entity_tokens: Mapping[str, frozenset[str]]


class BatchPriorContextCache:
    """Single-batch prior-context cache valid while the graph is uncommitted.

    Reuses the pinned commit head, stale-index degradation state, and full-graph
    prior snapshot across all passages within one ``KnowledgeBase`` batch write
    so prior selection is O(1) full scan per batch instead of O(passages * graph).
    """

    def __init__(self) -> None:
        self.head_commit: int | None = None
        self.index_missing: bool = False
        self.graph_snapshot: _GraphPriorSnapshot | None = None


@dataclass(frozen=True)
class LinkMatch:
    """One scored prior candidate entity with explicit match features."""

    entity_id: str
    name: str
    class_id: str
    score: float
    features: tuple[str, ...]


@dataclass(frozen=True)
class LinkSuggestion:
    """Conservative linking decision for one extracted mention (never auto-merges)."""

    mention_key: str
    mention_name: str
    mention_class: str
    status: LinkDecisionStatus
    candidates: tuple[LinkMatch, ...]
    exposure_fingerprint: str


@dataclass(frozen=True)
class PriorContextBundle:
    """Pinned, bounded prior context for one passage/batch extraction."""

    requested_strategy: str
    effective_strategy: str
    exposure_fingerprint: str
    valid_time: str
    info_horizon: str
    generation_id: str | None
    scope: GraphScope | None
    exposure_result: ContextResult | None
    entities: tuple[EntityRecord, ...]
    relationships: tuple[RelationshipRecord, ...]
    passages: tuple[RetrievedPassage, ...]
    entity_projects: Mapping[str, frozenset[str]]
    neighbor_names: Mapping[str, frozenset[str]]
    diagnostics: tuple[str, ...] = ()


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.casefold())


def _content_tokens(text: str) -> set[str]:
    return {t for t in _tokens(text) if len(t) >= 2 and t not in _STOPWORDS}


def _is_initial_match(tokens_a: Sequence[str], tokens_b: Sequence[str]) -> bool:
    if len(tokens_a) < 2 or len(tokens_b) < 2 or len(tokens_a) != len(tokens_b):
        return False
    if tokens_a[-1] != tokens_b[-1]:
        return False
    return all(
        a == b or (len(a) == 1 and b.startswith(a)) or (len(b) == 1 and a.startswith(b))
        for a, b in zip(tokens_a[:-1], tokens_b[:-1], strict=True)
    )


def _entity_class_id(record: EntityRecord) -> str:
    props = record.properties.to_dict()
    raw = props.get("ontology_class") or props.get("class_id")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    if record.labels:
        try:
            return class_id_for_native(record.labels[0])
        except ValueError:
            return record.labels[0]
    return "untyped"


def _entity_aliases(record: EntityRecord) -> tuple[str, ...]:
    names = [display_name(record)]
    raw = record.properties.to_dict().get("aliases")
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, str) and item.strip() and item.strip() not in names:
                names.append(item.strip())
    return tuple(names)


def _class_ancestors(release: OntologyRelease | None) -> dict[str, frozenset[str]]:
    if release is None:
        return {}
    active = {c.class_id: c for c in release.classes if c.status == OntologyStatus.ACTIVE}
    result: dict[str, frozenset[str]] = {}
    for cid in active:
        seen: set[str] = set()
        stack = list(active[cid].parent_ids)
        while stack:
            parent = stack.pop()
            if parent in seen or parent not in active:
                continue
            seen.add(parent)
            stack.extend(active[parent].parent_ids)
        result[cid] = frozenset(seen)
    return result


def _classes_compatible(
    mention_class: str,
    target_class: str,
    ancestors: Mapping[str, frozenset[str]],
) -> bool:
    if mention_class == target_class:
        return True
    return target_class in ancestors.get(mention_class, ()) or mention_class in ancestors.get(
        target_class, ()
    )


def _prior_scope(
    graph: GestaltGraphStore,
    policy: WritePolicy,
    point: ReadPoint,
    *,
    through_commit: int | None = None,
    extra_source_instances: tuple[str, ...] = (),
    ontology_version: str | None = None,
) -> GraphScope:
    profile = OntologyBundleMapper().profile
    pin = GestaltReadSessionFactory(graph).pin(
        point=point,
        graph_profile_fingerprint=profile.fingerprint,
        through_commit=through_commit,
        ontology_release=ontology_version,
    )
    sources = tuple(sorted(set(policy.source_instances) | set(extra_source_instances)))
    return GraphScope(
        principal_id=policy.principal_id,
        authorization_fingerprint=policy.authorization_fingerprint,
        snapshot=pin,
        collection_ids=policy.collection_ids,
        source_instances=sources,
        approvals=policy.approvals,
        limits=_PRIOR_READ_LIMITS,
    )


def _entity_projects(
    entities: Sequence[EntityRecord], evidence_by_id: Mapping[str, EvidenceRecord]
) -> dict[str, frozenset[str]]:
    out: dict[str, frozenset[str]] = {}
    for ent in entities:
        projects: set[str] = set()
        meta = record_filter_metadata(ent, dict(evidence_by_id))
        raw = meta.get("project")
        if isinstance(raw, list):
            projects.update(x for x in raw if isinstance(x, str))
        elif isinstance(raw, str):
            projects.add(raw)
        out[ent.entity_id] = frozenset(projects)
    return out


def _neighbor_name_map(
    entities: Sequence[EntityRecord], relationships: Sequence[RelationshipRecord]
) -> dict[str, frozenset[str]]:
    names = {e.entity_id: display_name(e) for e in entities}
    adj: dict[str, set[str]] = {}
    for rel in relationships:
        if not positive_edge(rel):
            continue
        if rel.source_id in names and rel.target_id in names:
            adj.setdefault(rel.source_id, set()).add(names[rel.target_id])
            adj.setdefault(rel.target_id, set()).add(names[rel.source_id])
    return {k: frozenset(v) for k, v in adj.items()}


def _build_exposure_result(
    scope: GraphScope,
    entities: tuple[EntityRecord, ...],
    relationships: tuple[RelationshipRecord, ...],
    evidence: tuple[EvidenceRecord, ...],
) -> ContextResult:
    request = ContextRequest(subject_id="extraction:prior", scope=scope)
    return ContextResult.from_records(
        request=request,
        provider=_PRIOR_PROVIDER_SPEC,
        entities=entities,
        relationships=relationships,
        evidence=evidence,
    )


def _load_graph_prior_snapshot(
    graph: GestaltGraphStore,
    policy: WritePolicy,
    *,
    point: ReadPoint,
    compiled_filter: CompiledFilter,
    extra_source_instances: tuple[str, ...] = (),
    ontology_version: str | None = None,
) -> _GraphPriorSnapshot:
    profile = OntologyBundleMapper().profile
    sources = tuple(sorted(set(policy.source_instances) | set(extra_source_instances)))

    def _build_scope(pin) -> GraphScope:
        return GraphScope(
            principal_id=policy.principal_id,
            authorization_fingerprint=policy.authorization_fingerprint,
            snapshot=pin,
            collection_ids=policy.collection_ids,
            source_instances=sources,
            approvals=policy.approvals,
            limits=_PRIOR_READ_LIMITS,
        )

    with GestaltReadSessionFactory(graph).open_pinned(
        point=point,
        graph_profile_fingerprint=profile.fingerprint,
        scope_builder=_build_scope,
        ontology_release=ontology_version,
    ) as session:
        scope = session.scope
        full = session.reader.read(ContextRequest(subject_id="extraction:prior-scan", scope=scope))
        if full.status != ResultStatus.COMPLETE or full.gaps:
            return _GraphPriorSnapshot(
                scope=scope,
                incomplete=True,
                admitted_entities={},
                admitted_edges=(),
                evidence_by_id={},
                entity_tokens={},
            )

    evidence_by_id = {ev.evidence_id: ev for ev in full.evidence}
    admitted_entities = {
        ent.entity_id: ent
        for ent in full.entities
        if not _INTERNAL_LABELS.intersection(ent.labels)
        and (
            compiled_filter.is_empty
            or compiled_filter.matches(record_filter_metadata(ent, evidence_by_id))
        )
    }
    admitted_edges = tuple(
        rel
        for rel in full.relationships
        if positive_edge(rel)
        and rel.source_id in admitted_entities
        and rel.target_id in admitted_entities
        and (
            compiled_filter.is_empty
            or compiled_filter.matches(record_filter_metadata(rel, evidence_by_id))
        )
    )
    entity_tokens: dict[str, frozenset[str]] = {}
    for eid, ent in admitted_entities.items():
        toks: set[str] = set()
        for alias in _entity_aliases(ent):
            toks.update(_content_tokens(alias))
        entity_tokens[eid] = frozenset(toks)

    return _GraphPriorSnapshot(
        scope=scope,
        incomplete=False,
        admitted_entities=admitted_entities,
        admitted_edges=admitted_edges,
        evidence_by_id=evidence_by_id,
        entity_tokens=entity_tokens,
    )


def _select_graph_prior(
    graph: GestaltGraphStore,
    policy: WritePolicy,
    *,
    point: ReadPoint,
    passage_text: str,
    compiled_filter: CompiledFilter,
    top_k: int,
    hops: int,
    requested_strategy: str,
    effective_strategy: str,
    diagnostics: tuple[str, ...],
    extra_source_instances: tuple[str, ...] = (),
    ontology_version: str | None = None,
    batch_cache: BatchPriorContextCache | None = None,
    index_dir: Path | None = None,
    ontology_fingerprint: str | None = None,
    ontology_release: OntologyRelease | None = None,
    raw_filters: Mapping[str, Any] | None = None,
) -> PriorContextBundle:
    # Fast indexed lexical path (0 embedding calls, 0 full-graph scans) when a ready
    # ABox LanceDB generation exists, re-hydrated strictly through the pinned as_of reader.
    if (
        index_dir is not None
        and index_dir.is_dir()
        and passage_text.strip()
        and not (batch_cache is not None and batch_cache.index_missing)
    ):
        indexed_ctx = None
        try:
            try:
                indexed_ctx = retrieve_local(
                    graph,
                    policy,
                    index_dir,
                    passage_text,
                    mode="lexical",
                    embedder=None,
                    ontology_fingerprint=ontology_fingerprint,
                    ontology_release=ontology_release,
                    top_k=top_k,
                    hops=hops,
                    seed_kinds=("entity",),
                    as_of=point.valid_time,
                    filters=raw_filters,
                )
            except StaleIndexError:
                indexed_ctx = retrieve_local(
                    graph,
                    policy,
                    index_dir,
                    passage_text,
                    mode="lexical",
                    embedder=None,
                    ontology_fingerprint=ontology_fingerprint,
                    ontology_release=ontology_release,
                    top_k=top_k,
                    hops=hops,
                    seed_kinds=("entity",),
                    filters=raw_filters,
                )
        except (StaleIndexError, ValueError):
            if batch_cache is not None:
                batch_cache.index_missing = True
            indexed_ctx = None

        if indexed_ctx is not None:
            scope = _prior_scope(
                graph,
                policy,
                point,
                extra_source_instances=extra_source_instances,
                ontology_version=ontology_version,
            )
            ent_ids = tuple(sorted({e.id for e in indexed_ctx.entities}))
            rel_ids = tuple(sorted({r.id for r in indexed_ctx.relations}))
            with GestaltReadSessionFactory(graph).open(scope) as session:
                hydrated = session.reader.read(
                    ContextRequest(
                        subject_id="extraction:prior-graph-indexed",
                        scope=scope,
                        query=ContextRequest(subject_id="tmp", scope=scope).query.model_copy(
                            update={"entity_ids": ent_ids, "relationship_ids": rel_ids}
                        ),
                    )
                )
            kept_entities = tuple(
                e for e in hydrated.entities if not _INTERNAL_LABELS.intersection(e.labels)
            )
            kept_ids = {e.entity_id for e in kept_entities}
            kept_edges = tuple(
                r
                for r in hydrated.relationships
                if positive_edge(r) and r.source_id in kept_ids and r.target_id in kept_ids
            )
            evidence_by_id = {ev.evidence_id: ev for ev in hydrated.evidence}
            kept_evidence = tuple(
                ev
                for ev in hydrated.evidence
                if compiled_filter.is_empty or compiled_filter.matches(evidence_filter_metadata(ev))
            )
            exposure_result = _build_exposure_result(
                scope, kept_entities, kept_edges, kept_evidence
            )
            exposure_fp = json_fingerprint(
                [
                    effective_strategy,
                    indexed_ctx.diagnostics.generation_id,
                    scope.snapshot.commit_horizon,
                    [[e.entity_id, e.version_id] for e in kept_entities],
                    [[r.relationship_id, r.version_id] for r in kept_edges],
                ]
            )
            return PriorContextBundle(
                requested_strategy=requested_strategy,
                effective_strategy=effective_strategy,
                exposure_fingerprint=exposure_fp,
                valid_time=point.valid_time.isoformat(),
                info_horizon=point.info_horizon.isoformat(),
                generation_id=indexed_ctx.diagnostics.generation_id,
                scope=scope,
                exposure_result=exposure_result,
                entities=kept_entities,
                relationships=kept_edges,
                passages=(),
                entity_projects=_entity_projects(kept_entities, evidence_by_id),
                neighbor_names=_neighbor_name_map(kept_entities, kept_edges),
                diagnostics=diagnostics,
            )

    snapshot = batch_cache.graph_snapshot if batch_cache is not None else None
    if snapshot is None:
        snapshot = _load_graph_prior_snapshot(
            graph,
            policy,
            point=point,
            compiled_filter=compiled_filter,
            extra_source_instances=extra_source_instances,
            ontology_version=ontology_version,
        )
        if batch_cache is not None:
            batch_cache.graph_snapshot = snapshot

    scope = snapshot.scope
    if snapshot.incomplete:
        return PriorContextBundle(
            requested_strategy=requested_strategy,
            effective_strategy=effective_strategy,
            exposure_fingerprint=json_fingerprint(
                [effective_strategy, scope.fingerprint, "incomplete"]
            ),
            valid_time=point.valid_time.isoformat(),
            info_horizon=point.info_horizon.isoformat(),
            generation_id=None,
            scope=scope,
            exposure_result=None,
            entities=(),
            relationships=(),
            passages=(),
            entity_projects={},
            neighbor_names={},
            diagnostics=(*diagnostics, "prior-context-read-incomplete"),
        )

    evidence_by_id = snapshot.evidence_by_id
    admitted_entities = snapshot.admitted_entities
    admitted_edges = snapshot.admitted_edges

    # Rank candidate prior entities by token overlap with the passage (bounded by top_k).
    query_tokens = _content_tokens(passage_text)
    scored: list[tuple[int, str]] = []
    for eid, ent_tokens in snapshot.entity_tokens.items():
        overlap = len(query_tokens & ent_tokens)
        if overlap > 0:
            scored.append((overlap, eid))
    scored.sort(key=lambda item: (-item[0], item[1]))
    seed_ids = [eid for _, eid in scored[:top_k]]

    # Bounded hop expansion over positive admitted edges.
    selected_ids = set(seed_ids)
    selected_edge_ids: set[str] = set()
    frontier = set(selected_ids)
    for _ in range(max(0, hops)):
        if not frontier:
            break
        nxt: set[str] = set()
        for rel in admitted_edges:
            if rel.source_id in frontier or rel.target_id in frontier:
                selected_edge_ids.add(rel.relationship_id)
                for ep in (rel.source_id, rel.target_id):
                    if ep not in selected_ids:
                        nxt.add(ep)
        selected_ids.update(nxt)
        frontier = nxt

    kept_entities = tuple(admitted_entities[eid] for eid in sorted(selected_ids))
    kept_edges = tuple(
        rel
        for rel in sorted(admitted_edges, key=lambda r: r.relationship_id)
        if rel.relationship_id in selected_edge_ids
    )
    needed_ev = {ev_id for rec in (*kept_entities, *kept_edges) for ev_id in rec.evidence_ids}
    kept_evidence = tuple(
        evidence_by_id[ev_id]
        for ev_id in sorted(needed_ev)
        if ev_id in evidence_by_id
        and (
            compiled_filter.is_empty
            or compiled_filter.matches(evidence_filter_metadata(evidence_by_id[ev_id]))
        )
    )
    exposure_result = _build_exposure_result(scope, kept_entities, kept_edges, kept_evidence)
    exposure_fp = json_fingerprint(
        [
            effective_strategy,
            scope.snapshot.commit_horizon,
            [[e.entity_id, e.version_id] for e in kept_entities],
            [[r.relationship_id, r.version_id] for r in kept_edges],
        ]
    )
    return PriorContextBundle(
        requested_strategy=requested_strategy,
        effective_strategy=effective_strategy,
        exposure_fingerprint=exposure_fp,
        valid_time=point.valid_time.isoformat(),
        info_horizon=point.info_horizon.isoformat(),
        generation_id=None,
        scope=scope,
        exposure_result=exposure_result,
        entities=kept_entities,
        relationships=kept_edges,
        passages=(),
        entity_projects=_entity_projects(kept_entities, evidence_by_id),
        neighbor_names=_neighbor_name_map(kept_entities, kept_edges),
        diagnostics=diagnostics,
    )


def select_prior_context(
    graph: GestaltGraphStore,
    policy: WritePolicy,
    index_dir: Path,
    *,
    strategy: Literal["graph", "hybrid"],
    passage_text: str,
    observed_at: datetime,
    embedder: EmbeddingModel | None,
    ontology_fingerprint: str | None,
    ontology_release: OntologyRelease | None,
    filters: Mapping[str, Any] | None = None,
    top_k: int = 5,
    hops: int = 1,
    max_tokens: int = 800,
    reasoning: bool = False,
    on_missing_index: MissingIndexPolicy = "error",
    subject_source_instance: str | None = None,
    batch_cache: BatchPriorContextCache | None = None,
) -> PriorContextBundle:
    """Pin and retrieve bounded eligible prior context before persisting the current batch."""
    point = ReadPoint(valid_time=observed_at, info_horizon=observed_at)
    profile = OntologyBundleMapper().profile
    if batch_cache is not None and batch_cache.head_commit is not None:
        head = batch_cache.head_commit
    else:
        head = current_commit(graph, point, profile.fingerprint)
        if batch_cache is not None:
            batch_cache.head_commit = head
    compiled_filter = compile_filter(filters)
    extra_sources = (subject_source_instance,) if subject_source_instance else ()
    ont_version = None if ontology_release is None else ontology_release.version

    # Empty first batch: zero prior records exist yet; do not fail on missing index.
    if head == 0:
        return PriorContextBundle(
            requested_strategy=strategy,
            effective_strategy="empty",
            exposure_fingerprint=json_fingerprint([strategy, "empty", 0]),
            valid_time=point.valid_time.isoformat(),
            info_horizon=point.info_horizon.isoformat(),
            generation_id=None,
            scope=None,
            exposure_result=None,
            entities=(),
            relationships=(),
            passages=(),
            entity_projects={},
            neighbor_names={},
            diagnostics=("prior-context-empty-store",),
        )

    if strategy == "graph":
        return _select_graph_prior(
            graph,
            policy,
            point=point,
            passage_text=passage_text,
            compiled_filter=compiled_filter,
            top_k=top_k,
            hops=hops,
            requested_strategy=strategy,
            effective_strategy="graph",
            diagnostics=(),
            extra_source_instances=extra_sources,
            ontology_version=ont_version,
            batch_cache=batch_cache,
            index_dir=index_dir,
            ontology_fingerprint=ontology_fingerprint,
            ontology_release=ontology_release,
            raw_filters=filters,
        )

    if batch_cache is not None and batch_cache.index_missing and on_missing_index == "degrade":
        return _select_graph_prior(
            graph,
            policy,
            point=point,
            passage_text=passage_text,
            compiled_filter=compiled_filter,
            top_k=top_k,
            hops=hops,
            requested_strategy="hybrid",
            effective_strategy="graph",
            diagnostics=("prior-context-index-missing",),
            extra_source_instances=extra_sources,
            ontology_version=ont_version,
            batch_cache=batch_cache,
        )

    # strategy == "hybrid": retrieve passages + entities/relations via S4/S5 hybrid retriever.
    try:
        try:
            ctx = retrieve_local(
                graph,
                policy,
                index_dir,
                passage_text,
                mode="hybrid",
                embedder=embedder,
                ontology_fingerprint=ontology_fingerprint,
                ontology_release=ontology_release,
                top_k=top_k,
                hops=hops,
                max_tokens=max_tokens,
                as_of=observed_at,
                filters=filters,
                reasoning=reasoning,
            )
        except StaleIndexError:
            # If no explicit historical index exists for observed_at, allow the current
            # generation ONLY when we verify no future record exceeds observed_at.
            ctx = retrieve_local(
                graph,
                policy,
                index_dir,
                passage_text,
                mode="hybrid",
                embedder=embedder,
                ontology_fingerprint=ontology_fingerprint,
                ontology_release=ontology_release,
                top_k=top_k,
                hops=hops,
                max_tokens=max_tokens,
                filters=filters,
                reasoning=reasoning,
            )
    except (StaleIndexError, ValueError):
        if on_missing_index == "degrade":
            if batch_cache is not None:
                batch_cache.index_missing = True
            return _select_graph_prior(
                graph,
                policy,
                point=point,
                passage_text=passage_text,
                compiled_filter=compiled_filter,
                top_k=top_k,
                hops=hops,
                requested_strategy="hybrid",
                effective_strategy="graph",
                diagnostics=("prior-context-index-missing",),
                extra_source_instances=extra_sources,
                ontology_version=ont_version,
                batch_cache=batch_cache,
            )
        raise

    # Re-hydrate selected IDs through the exact as_of=observed_at pin so future records
    # (observed_at > batch time) are STRICTLY excluded even if present in the current index!
    scope = _prior_scope(
        graph,
        policy,
        point,
        extra_source_instances=extra_sources,
        ontology_version=ont_version,
    )
    entity_ids = tuple(sorted({e.id for e in ctx.entities}))
    rel_ids = tuple(sorted({r.id for r in ctx.relations}))
    with GestaltReadSessionFactory(graph).open(scope) as session:
        hydrated = session.reader.read(
            ContextRequest(
                subject_id="extraction:prior-hybrid",
                scope=scope,
                query=ContextRequest(subject_id="tmp", scope=scope).query.model_copy(
                    update={"entity_ids": entity_ids, "relationship_ids": rel_ids}
                ),
            )
        )
        # Also verify passage chunk IDs exist at as_of=observed_at (no future passages!).
        passage_ids = tuple(sorted({p.id for p in ctx.passages}))
        visible_passage_ids: set[str] = set()
        if passage_ids:
            p_res = session.reader.read(
                ContextRequest(
                    subject_id="extraction:prior-passages",
                    scope=scope,
                    query=ContextRequest(subject_id="tmp", scope=scope).query.model_copy(
                        update={"entity_ids": passage_ids, "relationship_ids": ()}
                    ),
                )
            )
            visible_passage_ids = {e.entity_id for e in p_res.entities}

    kept_entities = tuple(
        e for e in hydrated.entities if not _INTERNAL_LABELS.intersection(e.labels)
    )
    kept_ids = {e.entity_id for e in kept_entities}
    kept_edges = tuple(
        r
        for r in hydrated.relationships
        if positive_edge(r) and r.source_id in kept_ids and r.target_id in kept_ids
    )
    kept_passages = tuple(p for p in ctx.passages if p.id in visible_passage_ids)
    evidence_by_id = {ev.evidence_id: ev for ev in hydrated.evidence}
    kept_evidence = tuple(
        ev
        for ev in hydrated.evidence
        if compiled_filter.is_empty or compiled_filter.matches(evidence_filter_metadata(ev))
    )
    exposure_result = _build_exposure_result(scope, kept_entities, kept_edges, kept_evidence)
    exposure_fp = json_fingerprint(
        [
            "hybrid",
            ctx.diagnostics.generation_id,
            scope.snapshot.commit_horizon,
            [[e.entity_id, e.version_id] for e in kept_entities],
            [[r.relationship_id, r.version_id] for r in kept_edges],
            [p.id for p in kept_passages],
        ]
    )
    return PriorContextBundle(
        requested_strategy="hybrid",
        effective_strategy="hybrid",
        exposure_fingerprint=exposure_fp,
        valid_time=point.valid_time.isoformat(),
        info_horizon=point.info_horizon.isoformat(),
        generation_id=ctx.diagnostics.generation_id,
        scope=scope,
        exposure_result=exposure_result,
        entities=kept_entities,
        relationships=kept_edges,
        passages=kept_passages,
        entity_projects=_entity_projects(kept_entities, evidence_by_id),
        neighbor_names=_neighbor_name_map(kept_entities, kept_edges),
        diagnostics=(),
    )


def _score_candidate(
    mention_name: str,
    target: EntityRecord,
    *,
    passage_project: str | None,
    passage_tokens: set[str],
    prior: PriorContextBundle,
) -> tuple[float, tuple[str, ...]]:
    m_norm = normalize(mention_name)
    m_tokens = _tokens(mention_name)
    aliases = _entity_aliases(target)
    t_name = aliases[0]
    t_norm = normalize(t_name)
    t_tokens = _tokens(t_name)

    base = 0.0
    features: list[str] = []
    if m_norm and m_norm == t_norm:
        base = 0.90
        features.append("exact_name")
    elif m_norm and any(m_norm == normalize(a) for a in aliases[1:]):
        base = 0.85
        features.append("alias_match")
    elif _is_initial_match(m_tokens, t_tokens):
        base = 0.82
        features.append("initial_abbreviation")
    elif m_tokens and t_tokens:
        if len(m_tokens) == 1 and m_tokens[0] == t_tokens[-1] and len(t_tokens) >= 2:
            base = 0.72
            features.append("surname_token_match")
        elif set(m_tokens).issubset(set(t_tokens)) or set(t_tokens).issubset(set(m_tokens)):
            base = 0.70
            features.append("token_subset_match")
    if base == 0.0:
        return 0.0, ()

    score = base
    if passage_project and passage_project in prior.entity_projects.get(target.entity_id, ()):
        score = min(1.0, score + 0.12)
        features.append(f"shared_project:{passage_project}")
    for nbr in sorted(prior.neighbor_names.get(target.entity_id, ())):
        nbr_tokens = _content_tokens(nbr)
        if nbr_tokens and nbr_tokens.issubset(passage_tokens):
            score = min(1.0, score + 0.12)
            features.append(f"co_occurs_with:{nbr}")
            break
    return round(score, 4), tuple(features)


def suggest_links(
    extracted_entities: Sequence[Any],
    prior: PriorContextBundle,
    *,
    ontology_release: OntologyRelease | None,
    passage_text: str,
    passage_metadata: Mapping[str, Any],
    candidate_threshold: float = 0.70,
    ambiguity_margin: float = 0.15,
) -> tuple[LinkSuggestion, ...]:
    """Produce conservative link suggestions; never auto-merge by name similarity."""
    ancestors = _class_ancestors(ontology_release)
    prior_by_id = {e.entity_id: e for e in prior.entities}
    prior_by_source_key = {
        sk: e
        for e in prior.entities
        if isinstance(sk := e.properties.to_dict().get("source_key"), str) and sk
    }
    passage_tokens = _content_tokens(passage_text)
    raw_proj = passage_metadata.get("project")
    passage_project = raw_proj if isinstance(raw_proj, str) and raw_proj.strip() else None

    suggestions: list[LinkSuggestion] = []
    for item in extracted_entities:
        reuse_id = getattr(item, "reuse_entity_id", None)
        explicit_source_id = getattr(item, "source_id", None)
        # 1. Deterministic reuse ONLY via explicit exact source/entity ID (never name alone!).
        if isinstance(reuse_id, str) and reuse_id in prior_by_id:
            target = prior_by_id[reuse_id]
            suggestions.append(
                LinkSuggestion(
                    mention_key=item.local_key,
                    mention_name=item.name,
                    mention_class=item.class_id,
                    status="reused_exact_id",
                    candidates=(
                        LinkMatch(
                            entity_id=target.entity_id,
                            name=display_name(target),
                            class_id=_entity_class_id(target),
                            score=1.0,
                            features=("exact_entity_id",),
                        ),
                    ),
                    exposure_fingerprint=prior.exposure_fingerprint,
                )
            )
            continue
        if isinstance(explicit_source_id, str) and explicit_source_id in prior_by_source_key:
            target = prior_by_source_key[explicit_source_id]
            suggestions.append(
                LinkSuggestion(
                    mention_key=item.local_key,
                    mention_name=item.name,
                    mention_class=item.class_id,
                    status="reused_exact_id",
                    candidates=(
                        LinkMatch(
                            entity_id=target.entity_id,
                            name=display_name(target),
                            class_id=_entity_class_id(target),
                            score=1.0,
                            features=("exact_source_id",),
                        ),
                    ),
                    exposure_fingerprint=prior.exposure_fingerprint,
                )
            )
            continue

        # 2. Score type-compatible prior entities conservatively.
        matches: list[LinkMatch] = []
        for target in prior.entities:
            t_class = _entity_class_id(target)
            if not _classes_compatible(item.class_id, t_class, ancestors):
                continue
            score, features = _score_candidate(
                item.name,
                target,
                passage_project=passage_project,
                passage_tokens=passage_tokens,
                prior=prior,
            )
            if score >= candidate_threshold:
                matches.append(
                    LinkMatch(
                        entity_id=target.entity_id,
                        name=display_name(target),
                        class_id=t_class,
                        score=score,
                        features=features,
                    )
                )
        matches.sort(key=lambda m: (-m.score, m.entity_id))
        if not matches:
            status: LinkDecisionStatus = "new"
        elif len(matches) == 1 or (matches[0].score - matches[1].score) >= ambiguity_margin:
            status = "candidate"
        else:
            status = "ambiguous"
        suggestions.append(
            LinkSuggestion(
                mention_key=item.local_key,
                mention_name=item.name,
                mention_class=item.class_id,
                status=status,
                candidates=tuple(matches[:5]),
                exposure_fingerprint=prior.exposure_fingerprint,
            )
        )
    return tuple(suggestions)


def build_extractor_context(
    *,
    owner_info: dict[str, Any],
    passage_metadata: dict[str, Any],
    prior: PriorContextBundle | None,
    ontology_release: OntologyRelease | None,
) -> dict[str, Any]:
    """Assemble grounded context with separate ``source`` and ``prior`` sections."""
    source_section = {
        "owner": owner_info,
        "passage_metadata": dict(passage_metadata),
    }
    if prior is None:
        return {
            "strategy": "structural",
            "exposure_fingerprint": json_fingerprint(["structural", owner_info, passage_metadata]),
            "owner": owner_info,
            "passage_metadata": dict(passage_metadata),
            "source": source_section,
            "prior": None,
        }

    labels_by_id = native_label_map(ontology_release) if ontology_release is not None else {}
    prior_entities = [
        {
            "id": e.entity_id,
            "name": display_name(e),
            "labels": list(e.labels),
            "class_id": _entity_class_id(e),
            "aliases": list(_entity_aliases(e)),
            "status": e.visibility.approval.value,
        }
        for e in prior.entities
    ]
    prior_relations = [
        {
            "id": r.relationship_id,
            "source_id": r.source_id,
            "predicate": r.predicate_id,
            "target_id": r.target_id,
            "status": r.visibility.approval.value,
        }
        for r in prior.relationships
    ]
    prior_passages = [
        {
            "id": p.id,
            "text": p.text,
            "locator": p.locator,
            "score": p.score,
            "status": p.status,
        }
        for p in prior.passages
    ]
    return {
        "strategy": prior.effective_strategy,
        "exposure_fingerprint": prior.exposure_fingerprint,
        "owner": owner_info,
        "passage_metadata": dict(passage_metadata),
        "source": source_section,
        "prior": {
            "valid_time": prior.valid_time,
            "info_horizon": prior.info_horizon,
            "generation_id": prior.generation_id,
            "entities": prior_entities,
            "relations": prior_relations,
            "passages": prior_passages,
            "linking_hints": {
                "aliases": {e["id"]: e["aliases"] for e in prior_entities},
                "labels": labels_by_id,
            },
        },
    }
