"""Bounded, explainable ontology type expansion and Horn/chain/transitive reasoning."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ..core.graph import RelationshipRecord
from ..processing.ontology.models import OntologyRelease
from ..processing.ontology.tbox import tbox_index_for
from .context import RetrievedInference


@dataclass(frozen=True)
class ResolvedEntityTypes:
    """Expanded ontology class IDs and native labels admitted by entity_types."""

    class_ids: tuple[str, ...]
    labels: tuple[str, ...]


@dataclass(frozen=True)
class ReasoningPlan:
    """Native-predicate expansion plan compiled from one validated OntologyRelease."""

    requested_predicates: tuple[str, ...] | None
    fetch_forward: tuple[str, ...] | None
    fetch_reverse: tuple[str, ...] | None
    subproperty_parents: dict[str, tuple[str, ...]]
    inverse_flips: dict[str, tuple[str, ...]]
    symmetric_preds: frozenset[str]
    transitive_preds: frozenset[str]
    property_chains: tuple[tuple[str, tuple[str, ...]], ...]


def resolve_entity_types(
    entity_types: Sequence[str],
    release: OntologyRelease | None,
    *,
    include_subclasses: bool = True,
) -> ResolvedEntityTypes:
    """Resolve requested entity_types (IDs or native labels) with optional subclass expansion."""
    if not entity_types:
        raise ValueError("entity_types must be non-empty when provided")
    for item in entity_types:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"Invalid entity_type: {item!r}")

    if release is None:
        class_ids = tuple(sorted({t for t in entity_types if t.startswith("onto:")}))
        labels = tuple(sorted({t for t in entity_types if not t.startswith("onto:")}))
        return ResolvedEntityTypes(class_ids=class_ids, labels=labels)

    tbox = tbox_index_for(release)
    active_classes = tbox.active_classes
    id_to_label = tbox.id_to_native_label
    label_to_id = tbox.native_label_to_id
    ext_to_id = tbox.external_id_to_class_id

    def _lookup_class_id(raw_value: str) -> str | None:
        if raw_value in active_classes:
            return raw_value
        if raw_value in label_to_id:
            return label_to_id[raw_value]
        return ext_to_id.get(raw_value) or ext_to_id.get(raw_value.casefold())

    # Fast path: single active class with subclass expansion uses cached sorted closure.
    if len(entity_types) == 1 and include_subclasses:
        cid_single = _lookup_class_id(entity_types[0])
        if cid_single is not None:
            cids, lbls = tbox.sorted_subclass_closure(cid_single)
            return ResolvedEntityTypes(class_ids=cids, labels=lbls)

    resolved_ids: set[str] = set()
    extra_labels: set[str] = set()
    for raw in entity_types:
        cid = _lookup_class_id(raw)
        if cid is None:
            if raw.startswith("onto:"):
                raise ValueError(f"Unknown or inactive ontology class: {raw!r}")
            extra_labels.add(raw)
            continue
        if include_subclasses:
            resolved_ids.update(tbox.subclasses_of(cid))
        else:
            resolved_ids.add(cid)

    resolved_labels = extra_labels | {
        id_to_label[cid] for cid in resolved_ids if cid in id_to_label
    }
    return ResolvedEntityTypes(
        class_ids=tuple(sorted(resolved_ids)),
        labels=tuple(sorted(resolved_labels)),
    )


def _normalize_predicate_name(
    raw: str, active_props: dict, id_to_pred: dict[str, str], pred_to_id: dict[str, str]
) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"Invalid relation predicate: {raw!r}")
    if raw in id_to_pred and raw in active_props:
        return id_to_pred[raw]
    if raw in pred_to_id:
        return raw
    if raw.startswith("onto:"):
        raise ValueError(f"Unknown or inactive ontology relation: {raw!r}")
    return raw


def _fetch_predicates(
    requested: tuple[str, ...] | None,
    subproperty_parents: dict[str, tuple[str, ...]],
    inv_map: dict[str, tuple[str, ...]],
    chains_tuple: tuple[tuple[str, tuple[str, ...]], ...],
) -> tuple[tuple[str, ...] | None, tuple[str, ...] | None]:
    if requested is None:
        return None, None
    req_set = set(requested)
    needed = set(req_set)
    for child, parents in subproperty_parents.items():
        if req_set.intersection(parents):
            needed.add(child)
    for base, flips in inv_map.items():
        if req_set.intersection(flips) or base in req_set:
            needed.add(base)
            needed.update(flips)
    for head, steps in chains_tuple:
        if head in req_set:
            needed.update(steps)
    ordered = tuple(sorted(needed))
    return ordered, ordered


def compile_reasoning_plan(
    release: OntologyRelease,
    *,
    requested_relations: Sequence[str] | None = None,
) -> ReasoningPlan:
    """Compile native-predicate subproperty, inverse, symmetric, transitive, and chain tables."""
    tbox = tbox_index_for(release)
    active = tbox.active_object_properties
    id_to_pred = tbox.id_to_native_predicate
    pred_to_id = tbox.native_predicate_to_id

    requested: tuple[str, ...] | None = None
    if requested_relations is not None:
        if not requested_relations:
            raise ValueError("relations must be non-empty when provided")
        requested = tuple(
            sorted(
                {
                    _normalize_predicate_name(r, active, id_to_pred, pred_to_id)
                    for r in requested_relations
                }
            )
        )

    subproperty_parents = dict(tbox.subproperty_parents)
    inv_map = dict(tbox.inverse_flips)
    chains_tuple = tbox.property_chains
    fetch_forward, fetch_reverse = _fetch_predicates(
        requested, subproperty_parents, inv_map, chains_tuple
    )
    return ReasoningPlan(
        requested_predicates=requested,
        fetch_forward=fetch_forward,
        fetch_reverse=fetch_reverse,
        subproperty_parents=subproperty_parents,
        inverse_flips=inv_map,
        symmetric_preds=tbox.symmetric_preds,
        transitive_preds=tbox.transitive_preds,
        property_chains=chains_tuple,
    )


def _derive_single_step(
    plan: ReasoningPlan,
    admitted: Sequence[RelationshipRecord],
    observed: set[tuple[str, str, str]],
    seen: dict[tuple[str, str, str, str], tuple[str, ...]],
    max_inferences: int,
) -> bool:
    for edge in admitted:
        src, pred, dst, rid = (
            edge.source_id,
            edge.predicate_id,
            edge.target_id,
            edge.relationship_id,
        )
        candidates: list[tuple[str, str, str, str]] = []
        for parent in plan.subproperty_parents.get(pred, ()):
            if parent != pred:
                candidates.append(("subproperty", src, parent, dst))
        for flip in plan.inverse_flips.get(pred, ()):
            candidates.append(("inverse", dst, flip, src))
        if pred in plan.symmetric_preds and src != dst:
            candidates.append(("symmetric", dst, pred, src))
        for deriv, s, p, t in candidates:
            if (s, p, t) in observed:
                continue
            if plan.requested_predicates is not None and p not in plan.requested_predicates:
                continue
            key = (deriv, s, p, t)
            if key not in seen:
                if len(seen) >= max_inferences:
                    return True
                seen[key] = (rid,)
    return False


def _derive_transitive(
    plan: ReasoningPlan,
    admitted: Sequence[RelationshipRecord],
    observed: set[tuple[str, str, str]],
    seen: dict[tuple[str, str, str, str], tuple[str, ...]],
    *,
    max_steps: int,
    max_inferences: int,
) -> bool:
    for pred in sorted(plan.transitive_preds):
        if plan.requested_predicates is not None and pred not in plan.requested_predicates:
            continue
        adj: dict[str, list[RelationshipRecord]] = {}
        for edge in admitted:
            if edge.predicate_id == pred:
                adj.setdefault(edge.source_id, []).append(edge)
        for edges in adj.values():
            edges.sort(key=lambda r: r.relationship_id)
        for start in sorted(adj):
            # BFS over simple paths of length 2..(max_steps + 1); cycle-guarded.
            queue: list[tuple[str, tuple[str, ...], frozenset[str]]] = [
                (edge.target_id, (edge.relationship_id,), frozenset({start, edge.target_id}))
                for edge in adj[start]
                if edge.target_id != start
            ]
            while queue:
                curr, bases, visited_nodes = queue.pop(0)
                if len(bases) > max_steps:
                    continue
                for nxt in adj.get(curr, ()):
                    if nxt.target_id in visited_nodes:
                        continue
                    next_bases = (*bases, nxt.relationship_id)
                    if (start, pred, nxt.target_id) not in observed:
                        key = ("transitive", start, pred, nxt.target_id)
                        if key not in seen:
                            if len(seen) >= max_inferences:
                                return True
                            seen[key] = next_bases
                    if len(next_bases) <= max_steps:
                        queue.append((nxt.target_id, next_bases, visited_nodes | {nxt.target_id}))
    return False


def _derive_chains(
    plan: ReasoningPlan,
    admitted: Sequence[RelationshipRecord],
    observed: set[tuple[str, str, str]],
    seen: dict[tuple[str, str, str, str], tuple[str, ...]],
    *,
    max_inferences: int,
) -> bool:
    by_pred: dict[str, dict[str, list[RelationshipRecord]]] = {}
    for edge in admitted:
        by_pred.setdefault(edge.predicate_id, {}).setdefault(edge.source_id, []).append(edge)
    for adj in by_pred.values():
        for edges in adj.values():
            edges.sort(key=lambda r: r.relationship_id)

    for head, steps in plan.property_chains:
        if plan.requested_predicates is not None and head not in plan.requested_predicates:
            continue
        first_adj = by_pred.get(steps[0], {})
        for start in sorted(first_adj):
            frontier: list[tuple[str, tuple[str, ...], frozenset[str]]] = [
                (edge.target_id, (edge.relationship_id,), frozenset({start, edge.target_id}))
                for edge in first_adj[start]
            ]
            for step_pred in steps[1:]:
                next_adj = by_pred.get(step_pred, {})
                nxt_frontier: list[tuple[str, tuple[str, ...], frozenset[str]]] = []
                for curr, bases, visited_nodes in frontier:
                    for edge in next_adj.get(curr, ()):
                        if edge.target_id in visited_nodes:
                            continue
                        nxt_frontier.append(
                            (
                                edge.target_id,
                                (*bases, edge.relationship_id),
                                visited_nodes | {edge.target_id},
                            )
                        )
                frontier = nxt_frontier
                if not frontier:
                    break
            for target, bases, _ in frontier:
                if (start, head, target) in observed:
                    continue
                key = ("property_chain", start, head, target)
                if key not in seen:
                    if len(seen) >= max_inferences:
                        return True
                    seen[key] = bases
    return False


def derive_inferences(
    plan: ReasoningPlan,
    admitted_edges: Sequence[RelationshipRecord],
    visible_citations_by_edge: Mapping[str, tuple[str, ...]],
    *,
    max_steps: int = 3,
    max_inferences: int = 100,
) -> tuple[tuple[RetrievedInference, ...], bool]:
    """Derive bounded, explained inferences strictly from admitted positive edges."""
    if type(max_steps) is not int or max_steps < 1:
        raise ValueError("max_steps must be a positive integer")
    if type(max_inferences) is not int or max_inferences < 1:
        raise ValueError("max_inferences must be a positive integer")

    ordered_edges = sorted(admitted_edges, key=lambda r: r.relationship_id)
    observed = {(e.source_id, e.predicate_id, e.target_id) for e in ordered_edges}
    seen: dict[tuple[str, str, str, str], tuple[str, ...]] = {}

    truncated = _derive_single_step(plan, ordered_edges, observed, seen, max_inferences)
    if not truncated and plan.transitive_preds:
        truncated = _derive_transitive(
            plan,
            ordered_edges,
            observed,
            seen,
            max_steps=max_steps,
            max_inferences=max_inferences,
        )
    if not truncated and plan.property_chains:
        truncated = _derive_chains(
            plan, ordered_edges, observed, seen, max_inferences=max_inferences
        )

    inferences: list[RetrievedInference] = []
    for (deriv, src, pred, dst), bases in sorted(seen.items()):
        cids = tuple(
            sorted({cid for rid in bases for cid in visible_citations_by_edge.get(rid, ())})
        )
        inferences.append(
            RetrievedInference(
                derivation=deriv,
                source_id=src,
                predicate=pred,
                target_id=dst,
                base_relationship_ids=bases,
                citation_ids=cids,
                why=f"derived via {deriv}({pred}) from {len(bases)} observed edge(s)",
            )
        )
    return tuple(inferences), truncated
