"""O(|C| + |P|) cached TBox hierarchy, label, and reasoning index for one OntologyRelease.

Eliminates quadratic ``subclasses_of()`` walks during ``compile_schema()`` and
eliminates repeated full ``validate_release()`` calls on every retrieval query.
Cache entries are keyed weakly by the frozen ``OntologyRelease`` instance and
populated only *after* ``validate_release()`` succeeds, so tampered or mutated
releases still fail closed on first access and entries are GC'd automatically.
"""

from __future__ import annotations

import weakref
from collections.abc import Mapping
from dataclasses import dataclass, field

from ...parsing.ontology import native_label_map, native_predicate_map
from .artifacts import validate_release
from .models import (
    OntologyClass,
    OntologyClassRelation,
    OntologyProperty,
    OntologyRelease,
    OntologyStatus,
)

_TBOX_CACHE: dict[int, tuple[weakref.ReferenceType[OntologyRelease], str, TBoxIndex]] = {}


@dataclass(frozen=True)
class TBoxIndex:
    """Immutable, O(1)-lookup hierarchy and native-label index for a validated release."""

    release_fingerprint: str
    active_classes: Mapping[str, OntologyClass]
    active_properties: Mapping[str, OntologyProperty]
    active_object_properties: Mapping[str, OntologyProperty]
    children_by_parent: Mapping[str, tuple[str, ...]]
    ancestors_by_class: Mapping[str, frozenset[str]]
    descendants_by_class: Mapping[str, frozenset[str]]
    property_ancestors: Mapping[str, tuple[str, ...]]
    id_to_native_label: Mapping[str, str]
    native_label_to_id: Mapping[str, str]
    id_to_native_predicate: Mapping[str, str]
    native_predicate_to_id: Mapping[str, str]
    subproperty_parents: Mapping[str, tuple[str, ...]]
    inverse_flips: Mapping[str, tuple[str, ...]]
    symmetric_preds: frozenset[str]
    transitive_preds: frozenset[str]
    property_chains: tuple[tuple[str, tuple[str, ...]], ...]
    relations_out: Mapping[str, tuple[OntologyClassRelation, ...]] = field(default_factory=dict)
    relations_in: Mapping[str, tuple[tuple[str, str], ...]] = field(default_factory=dict)
    external_id_to_class_id: Mapping[str, str] = field(default_factory=dict)
    _closure_cache: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = field(
        default_factory=dict, repr=False, compare=False, hash=False
    )

    def subclasses_of(self, class_id: str) -> frozenset[str]:
        """Return ``class_id`` plus all active transitive subclasses in O(1)."""
        return self.descendants_by_class.get(class_id, frozenset({class_id}))

    def sorted_subclass_closure(self, class_id: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Return cached sorted ``(class_ids, native_labels)`` for ``class_id`` + subclasses."""
        cached = self._closure_cache.get(class_id)
        if cached is not None:
            return cached
        cids = tuple(sorted(self.subclasses_of(class_id)))
        labels = tuple(
            sorted({self.id_to_native_label[c] for c in cids if c in self.id_to_native_label})
        )
        result = (cids, labels)
        self._closure_cache[class_id] = result
        return result

    def ancestors_of(self, class_id: str) -> frozenset[str]:
        """Return all active transitive parent classes of ``class_id`` in O(1)."""
        return self.ancestors_by_class.get(class_id, frozenset())

    def allowed_classes_for(self, property_id: str, side: str) -> tuple[str, ...]:
        """Compute finite domain/range alternatives intersected across property parents."""
        if side not in {"domains", "ranges"}:
            raise ValueError("constraint side must be domains or ranges")
        if property_id not in self.active_properties:
            return ()
        allowed: set[str] | None = None
        for current in (property_id, *self.property_ancestors.get(property_id, ())):
            prop = self.active_properties.get(current)
            if prop is None:
                raise ValueError("active property references an inactive/unknown parent")
            constraints = getattr(prop, side)
            if constraints:
                permitted: set[str] = set()
                for parent in constraints:
                    permitted.update(self.descendants_by_class.get(parent, (parent,)))
                if allowed is None:
                    allowed = permitted
                else:
                    allowed.intersection_update(permitted)
        if allowed is None:
            return tuple(sorted(self.active_classes))
        return tuple(sorted(allowed))


def _compute_descendants(
    active_ids: set[str], children_map: Mapping[str, tuple[str, ...]]
) -> dict[str, frozenset[str]]:
    memo: dict[str, frozenset[str]] = {}
    visiting: set[str] = set()

    def dfs(cid: str) -> frozenset[str]:
        if cid in memo:
            return memo[cid]
        if cid in visiting:
            # Guard against cycles gracefully if ever encountered
            return frozenset({cid})
        visiting.add(cid)
        acc = {cid}
        for child in children_map.get(cid, ()):
            acc.update(dfs(child))
        visiting.remove(cid)
        result = frozenset(acc)
        memo[cid] = result
        return result

    for cid in active_ids:
        dfs(cid)
    return memo


def _compute_ancestors(
    active_classes: Mapping[str, OntologyClass],
) -> dict[str, frozenset[str]]:
    memo: dict[str, frozenset[str]] = {}
    visiting: set[str] = set()

    def dfs(cid: str) -> frozenset[str]:
        if cid in memo:
            return memo[cid]
        if cid in visiting:
            return frozenset()
        visiting.add(cid)
        acc: set[str] = set()
        for parent in active_classes[cid].parent_ids:
            if parent in active_classes:
                acc.add(parent)
                acc.update(dfs(parent))
        visiting.remove(cid)
        result = frozenset(acc)
        memo[cid] = result
        return result

    for cid in active_classes:
        dfs(cid)
    return memo


def _compute_property_ancestors(
    active_props: Mapping[str, OntologyProperty],
) -> dict[str, tuple[str, ...]]:
    out: dict[str, tuple[str, ...]] = {}
    for pid in active_props:
        seen: set[str] = set()
        ordered: list[str] = []
        queue = list(active_props[pid].parent_ids)
        while queue:
            parent = queue.pop(0)
            if parent in seen or parent not in active_props:
                continue
            seen.add(parent)
            ordered.append(parent)
            queue.extend(active_props[parent].parent_ids)
        out[pid] = tuple(ordered)
    return out


def build_tbox_index(release: OntologyRelease, *, validated: bool = False) -> TBoxIndex:
    """Build a fresh :class:`TBoxIndex` over ``release`` in O(|C| + |P| + |E|)."""
    if not validated:
        validate_release(release)
    active_classes = {c.class_id: c for c in release.classes if c.status is OntologyStatus.ACTIVE}
    active_properties = {
        p.property_id: p for p in release.properties if p.status is OntologyStatus.ACTIVE
    }
    active_object_properties = {
        pid: p for pid, p in active_properties.items() if p.datatype is None
    }

    children_lists: dict[str, list[str]] = {}
    for cid, cls in active_classes.items():
        for parent in cls.parent_ids:
            if parent in active_classes:
                children_lists.setdefault(parent, []).append(cid)
    children_by_parent = {k: tuple(sorted(v)) for k, v in children_lists.items()}

    descendants = _compute_descendants(set(active_classes), children_by_parent)
    ancestors = _compute_ancestors(active_classes)
    prop_ancestors = _compute_property_ancestors(active_properties)

    id_to_label = native_label_map(release)
    label_to_id = {lbl: cid for cid, lbl in id_to_label.items() if cid in active_classes}
    id_to_pred = native_predicate_map(release)
    pred_to_id = {
        native: pid for pid, native in id_to_pred.items() if pid in active_object_properties
    }

    subproperty_parents: dict[str, tuple[str, ...]] = {}
    inverse_flips_set: dict[str, set[str]] = {}
    symmetric_preds: set[str] = set()
    transitive_preds: set[str] = set()
    property_chains: list[tuple[str, tuple[str, ...]]] = []

    for pid, prop in active_object_properties.items():
        native = id_to_pred[pid]
        parents = tuple(
            sorted({id_to_pred[a] for a in prop_ancestors.get(pid, ()) if a in id_to_pred})
        )
        if parents:
            subproperty_parents[native] = parents
        if prop.entailment is not None:
            if prop.entailment.symmetric:
                symmetric_preds.add(native)
            if prop.entailment.transitive:
                transitive_preds.add(native)
            inv_id = prop.entailment.inverse_of
            if inv_id is not None and inv_id in active_object_properties and inv_id in id_to_pred:
                inv_native = id_to_pred[inv_id]
                inverse_flips_set.setdefault(native, set()).add(inv_native)
                inverse_flips_set.setdefault(inv_native, set()).add(native)
        for chain in prop.chains:
            if all(step in active_object_properties and step in id_to_pred for step in chain.steps):
                property_chains.append((native, tuple(id_to_pred[step] for step in chain.steps)))

    relations_out: dict[str, tuple[OntologyClassRelation, ...]] = {}
    relations_in_lists: dict[str, list[tuple[str, str]]] = {}
    external_id_to_class_id: dict[str, str] = {}
    for cid, cls in active_classes.items():
        if cls.external_id:
            external_id_to_class_id[cls.external_id] = cid
            external_id_to_class_id[cls.external_id.casefold()] = cid
        if cls.relations:
            active_rels = tuple(
                r
                for r in cls.relations
                if r.target_class_id in active_classes
                and r.predicate_id in active_object_properties
            )
            if active_rels:
                relations_out[cid] = active_rels
                for r in active_rels:
                    relations_in_lists.setdefault(r.target_class_id, []).append(
                        (r.predicate_id, cid)
                    )
    relations_in = {k: tuple(sorted(set(v))) for k, v in relations_in_lists.items()}

    return TBoxIndex(
        release_fingerprint=release.fingerprint,
        active_classes=active_classes,
        active_properties=active_properties,
        active_object_properties=active_object_properties,
        children_by_parent=children_by_parent,
        ancestors_by_class=ancestors,
        descendants_by_class=descendants,
        property_ancestors=prop_ancestors,
        id_to_native_label=id_to_label,
        native_label_to_id=label_to_id,
        id_to_native_predicate=id_to_pred,
        native_predicate_to_id=pred_to_id,
        subproperty_parents=subproperty_parents,
        inverse_flips={k: tuple(sorted(v)) for k, v in inverse_flips_set.items()},
        symmetric_preds=frozenset(symmetric_preds),
        transitive_preds=frozenset(transitive_preds),
        property_chains=tuple(sorted(set(property_chains))),
        relations_out=relations_out,
        relations_in=relations_in,
        external_id_to_class_id=external_id_to_class_id,
    )


def tbox_index_for(release: OntologyRelease) -> TBoxIndex:
    """Return a cached, validated :class:`TBoxIndex` for an immutable ``OntologyRelease``."""
    key = id(release)
    entry = _TBOX_CACHE.get(key)
    if entry is not None:
        ref, fp, cached = entry
        if ref() is release and fp == release.fingerprint:
            return cached
    built = build_tbox_index(release, validated=False)

    def _evict(_ref: weakref.ReferenceType[OntologyRelease], k: int = key) -> None:
        _TBOX_CACHE.pop(k, None)

    try:
        _TBOX_CACHE[key] = (weakref.ref(release, _evict), release.fingerprint, built)
    except TypeError:
        pass
    return built
