"""Bounded, explainable ontology type expansion and Horn/chain/transitive reasoning."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ..core.graph import RelationshipRecord
from ..parsing.ontology import native_label_map, native_predicate_map
from ..processing.ontology.artifacts import validate_release
from ..processing.ontology.models import OntologyRelease, OntologyStatus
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

    validate_release(release)
    active_classes = {c.class_id: c for c in release.classes if c.status == OntologyStatus.ACTIVE}
    id_to_label = native_label_map(release)
    label_to_id = {lbl: cid for cid, lbl in id_to_label.items() if cid in active_classes}
    children_by_parent: dict[str, list[str]] = {}
    for cid, cls in active_classes.items():
        for parent in cls.parent_ids:
            if parent in active_classes:
                children_by_parent.setdefault(parent, []).append(cid)

    resolved_ids: set[str] = set()
    extra_labels: set[str] = set()
    for raw in entity_types:
        if raw in active_classes:
            cid: str | None = raw
        elif raw in label_to_id:
            cid = label_to_id[raw]
        elif raw.startswith("onto:"):
            raise ValueError(f"Unknown or inactive ontology class: {raw!r}")
        else:
            cid = None
            extra_labels.add(raw)
        if cid is None:
            continue
        resolved_ids.add(cid)
        if include_subclasses:
            stack = [cid]
            while stack:
                curr = stack.pop()
                for child in children_by_parent.get(curr, ()):
                    if child not in resolved_ids:
                        resolved_ids.add(child)
                        stack.append(child)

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


def _ancestors_of(prop_id: str, active_props: dict) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    pending = list(active_props[prop_id].parent_ids)
    while pending:
        parent = pending.pop(0)
        if parent in seen or parent not in active_props:
            continue
        seen.add(parent)
        out.append(parent)
        pending.extend(active_props[parent].parent_ids)
    return tuple(out)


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
    validate_release(release)
    active = {
        p.property_id: p
        for p in release.properties
        if p.status == OntologyStatus.ACTIVE and p.datatype is None
    }
    id_to_pred = native_predicate_map(release)
    pred_to_id = {native: pid for pid, native in id_to_pred.items() if pid in active}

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

    subproperty_parents: dict[str, tuple[str, ...]] = {}
    inverse_flips: dict[str, set[str]] = {}
    symmetric_preds: set[str] = set()
    transitive_preds: set[str] = set()
    property_chains: list[tuple[str, tuple[str, ...]]] = []

    for pid, prop in active.items():
        native = id_to_pred[pid]
        parents = tuple(
            sorted({id_to_pred[a] for a in _ancestors_of(pid, active) if a in id_to_pred})
        )
        if parents:
            subproperty_parents[native] = parents
        if prop.entailment is not None:
            if prop.entailment.symmetric:
                symmetric_preds.add(native)
            if prop.entailment.transitive:
                transitive_preds.add(native)
            inv_id = prop.entailment.inverse_of
            if inv_id is not None and inv_id in active and inv_id in id_to_pred:
                inv_native = id_to_pred[inv_id]
                inverse_flips.setdefault(native, set()).add(inv_native)
                inverse_flips.setdefault(inv_native, set()).add(native)
        for chain in prop.chains:
            if all(step in active and step in id_to_pred for step in chain.steps):
                property_chains.append((native, tuple(id_to_pred[step] for step in chain.steps)))

    inv_map = {k: tuple(sorted(v)) for k, v in inverse_flips.items()}
    chains_tuple = tuple(sorted(set(property_chains)))
    fetch_forward, fetch_reverse = _fetch_predicates(
        requested, subproperty_parents, inv_map, chains_tuple
    )
    return ReasoningPlan(
        requested_predicates=requested,
        fetch_forward=fetch_forward,
        fetch_reverse=fetch_reverse,
        subproperty_parents=subproperty_parents,
        inverse_flips=inv_map,
        symmetric_preds=frozenset(symmetric_preds),
        transitive_preds=frozenset(transitive_preds),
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
