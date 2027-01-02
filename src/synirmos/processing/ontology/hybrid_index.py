"""Standalone, immutable hybrid (BM25 + Dense) + TBox graph index over an Ontology.

Content-addressed strictly by ``(ontology.fingerprint, embedding_fingerprint,
projection_spec)`` with zero dependency on GestaltDB or ABox commits.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any, Literal, Self

from ...core.contracts import ArtifactSpec, json_fingerprint
from ...core.logging import get_logger, log_stage
from ...embeddings.hybrid import (
    ANN_AUTO_THRESHOLD,
    EmbeddingModel,
    IndexIdentity,
    IndexItem,
    ItemKind,
    MetadataFilter,
    SearchHit,
    SearchMode,
    VectorSearch,
    VectorSearchPolicy,
    indexer_config_for,
)
from ...integrations.lancedb import LanceDBHybridIndex
from ...retrieval.filters import combine_callbacks, combine_sql, compile_tbox_filter
from .models import OntologyClass, OntologyProperty, OntologyStatus
from .tbox import TBoxIndex
from .vocabulary import OntologySlice, natural_phrase_label, slice_release

OntologyLike = Any

_LOGGER = get_logger(__name__)
_TBOX_LEG_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="synirmos-tbox-leg")
_CURRENT_MANIFEST = "current.json"
_MAX_SQL_IN_IDS = 256
_TBOX_RRF_K = 4
_LANG_SYNONYM_TAG_RE = re.compile(
    r"\s*\((?:Spanish|Japanese|Chinese|French|German)[^)]*\)\s*$", re.I
)

ONTOLOGY_INDEX_PROJECTION = ArtifactSpec(
    implementation="synirmos.processing.ontology.hybrid_index:OntologyTermProjection",
    implementation_version="1",
    config_fingerprint=json_fingerprint({"version": 1, "dual_text": True}),
)

OntologyTermKind = Literal["ontology_class", "ontology_property"]


class _LexicalOnlyOntologyEmbedder:
    """Fail-closed placeholder used only for lexical BM25 reopen without an embedder."""

    def embed_documents(self, texts: list[str], /) -> list[list[float]]:
        raise RuntimeError("Lexical BM25 ontology search cannot invoke document embeddings")

    def embed_query(self, text: str, /) -> list[float]:
        raise RuntimeError("Lexical BM25 ontology search cannot invoke query embeddings")


@dataclass(frozen=True)
class OntologySearchHit:
    """One ranked ontology term returned by hybrid/lexical/vector TBox search."""

    term_id: str
    term_kind: OntologyTermKind
    name: str
    external_id: str | None
    definition: str
    score: float
    lexical_rank: int | None
    vector_rank: int | None
    parents: tuple[str, ...] = ()
    namespace: str | None = None
    subsets: tuple[str, ...] = ()
    status: str = "active"
    synonyms: tuple[str, ...] = ()
    relations: tuple[tuple[str, str], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "term_id": self.term_id,
            "term_kind": self.term_kind,
            "name": self.name,
            "external_id": self.external_id,
            "definition": self.definition,
            "score": round(self.score, 6),
            "lexical_rank": self.lexical_rank,
            "vector_rank": self.vector_rank,
            "parents": list(self.parents),
            "namespace": self.namespace,
            "subsets": list(self.subsets),
            "status": self.status,
            "synonyms": list(self.synonyms),
            "relations": [list(pair) for pair in self.relations],
        }


@dataclass(frozen=True)
class OntologyTermCard:
    """Compact structural card for one ontology class or property (for agents and callers)."""

    term_id: str
    term_kind: OntologyTermKind
    name: str
    external_id: str | None
    definition: str
    status: str
    namespace: str | None = None
    subsets: tuple[str, ...] = ()
    synonyms: tuple[str, ...] = ()
    parents: tuple[tuple[str, str], ...] = ()
    children: tuple[tuple[str, str], ...] = ()
    relations_out: tuple[tuple[str, str, str], ...] = ()
    relations_in: tuple[tuple[str, str, str], ...] = ()
    domains: tuple[tuple[str, str], ...] = ()
    ranges: tuple[tuple[str, str], ...] = ()
    attributes: tuple[tuple[str, str], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "term_id": self.term_id,
            "term_kind": self.term_kind,
            "name": self.name,
            "external_id": self.external_id,
            "definition": self.definition,
            "status": self.status,
            "namespace": self.namespace,
            "subsets": list(self.subsets),
            "synonyms": list(self.synonyms),
            "parents": [{"id": i, "name": n} for i, n in self.parents],
            "children": [{"id": i, "name": n} for i, n in self.children],
            "relations_out": [
                {"predicate": p, "target_id": tid, "target_name": tn}
                for p, tid, tn in self.relations_out
            ],
            "relations_in": [
                {"predicate": p, "source_id": sid, "source_name": sn}
                for p, sid, sn in self.relations_in
            ],
            "domains": [{"id": i, "name": n} for i, n in self.domains],
            "ranges": [{"id": i, "name": n} for i, n in self.ranges],
            "attributes": [{"id": i, "name": n} for i, n in self.attributes],
        }


@dataclass(frozen=True)
class OntologyIndexBuildReport:
    """Operational summary of building or reusing a standalone ontology hybrid index."""

    generation_id: str
    ontology_fingerprint: str
    reused: bool
    total_terms: int
    class_count: int
    property_count: int
    vector_search: VectorSearch
    elapsed_ms: float
    path: Path


def _dedupe_preserve(values: Iterable[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in values:
        text = raw.strip()
        if not text:
            continue
        key = text.casefold()
        if key not in seen:
            seen.add(key)
            out.append(text)
    return tuple(out)


def _branch_roots(class_id: str, tbox: TBoxIndex) -> tuple[str, ...]:
    ancestors = tbox.ancestors_of(class_id)
    roots: list[str] = []
    candidates = ancestors | ({class_id} if class_id in tbox.active_classes else set())
    for cid in sorted(candidates):
        cls = tbox.active_classes.get(cid)
        if cls is None:
            continue
        if not any(p in tbox.active_classes for p in cls.parent_ids):
            roots.append(cid)
            if cls.external_id:
                roots.append(cls.external_id)
            roots.append(cls.name)
    cls_self = tbox.active_classes.get(class_id)
    if cls_self is not None and cls_self.namespace:
        roots.append(cls_self.namespace)
    return tuple(sorted(set(roots)))


def _clean_bm25_synonym(text: str) -> str:
    return _LANG_SYNONYM_TAG_RE.sub("", text).strip()


def _project_class_item(cls: OntologyClass, tbox: TBoxIndex) -> IndexItem:
    natural = natural_phrase_label(cls.name)
    exact_related = [
        _clean_bm25_synonym(syn.text)
        for syn in cls.scoped_synonyms
        if syn.scope in ("EXACT", "RELATED")
    ]
    bm25_syns = _dedupe_preserve((*cls.aliases, *exact_related))
    all_syns = _dedupe_preserve((*cls.aliases, *(s.text for s in cls.scoped_synonyms)))

    parent_names = tuple(
        tbox.active_classes[pid].name for pid in cls.parent_ids if pid in tbox.active_classes
    )
    rel_phrases: list[str] = []
    rel_pairs: list[list[str]] = []
    for rel in cls.relations:
        prop = tbox.active_properties.get(rel.predicate_id)
        target = tbox.active_classes.get(rel.target_class_id)
        if prop is not None and target is not None:
            rel_phrases.append(f"{prop.name} {target.name}")
            rel_pairs.append([rel.predicate_id, rel.target_class_id])

    # BM25 text: canonical name, natural phrase, CURIE/external ID, EXACT+RELATED
    # synonyms, and immediate parent names. Keep full definitions in embedding_text
    # so BM25 length normalization never penalizes exact canonical term matches.
    text_parts: list[str] = [cls.name]
    if natural.casefold() != cls.name.casefold():
        text_parts.append(natural)
    if cls.external_id:
        text_parts.append(cls.external_id)
        if ":" in cls.external_id:
            text_parts.append(cls.external_id.replace(":", "_"))
    if bm25_syns:
        text_parts.append(" ".join(bm25_syns))
    if parent_names:
        text_parts.append(" ".join(parent_names))

    # Structured semantic card for dense embeddings.
    header = f"{cls.name} ({cls.external_id})" if cls.external_id else cls.name
    card_parts: list[str] = [header]
    if all_syns:
        card_parts.append(f"synonyms: {', '.join(all_syns[:12])}")
    if parent_names:
        card_parts.append(f"is_a: {', '.join(parent_names)}")
    if rel_phrases:
        card_parts.append(f"relations: {', '.join(rel_phrases[:8])}")
    if cls.definition.strip():
        card_parts.append(f"definition: {cls.definition.strip()}")

    branches = list(_branch_roots(cls.class_id, tbox))
    metadata: dict[str, Any] = {
        "term_id": cls.class_id,
        "term_kind": "ontology_class",
        "name": cls.name,
        "external_id": cls.external_id,
        "namespace": cls.namespace,
        "status": cls.status.value,
        "branch": branches,
        "subset": list(cls.subsets),
        "parents": [pid for pid in cls.parent_ids if pid in tbox.active_classes],
        "synonyms": list(all_syns),
        "relations": rel_pairs,
        "definition": cls.definition,
    }
    return IndexItem(
        item_id=cls.class_id,
        kind="ontology_class",
        text=" | ".join(part for part in text_parts if part.strip()),
        embedding_text="; ".join(card_parts),
        metadata=metadata,
    )


def _project_property_item(prop: OntologyProperty, tbox: TBoxIndex) -> IndexItem:
    natural = natural_phrase_label(prop.name)
    syns = _dedupe_preserve(prop.aliases)
    domain_names = tuple(
        tbox.active_classes[cid].name for cid in prop.domains if cid in tbox.active_classes
    )
    range_names = tuple(
        tbox.active_classes[cid].name for cid in prop.ranges if cid in tbox.active_classes
    )
    prop_kind = "datatype" if prop.datatype is not None else "object"

    text_parts: list[str] = [prop.name]
    if natural.casefold() != prop.name.casefold():
        text_parts.append(natural)
    if syns:
        text_parts.append(" ".join(syns))
    if domain_names:
        text_parts.append(" ".join(domain_names))
    if range_names:
        text_parts.append(" ".join(range_names))
    if prop.definition.strip():
        text_parts.append(prop.definition.strip())

    card_parts: list[str] = [f"{prop.name} ({prop_kind} property)"]
    if syns:
        card_parts.append(f"synonyms: {', '.join(syns[:8])}")
    if domain_names:
        card_parts.append(f"domains: {', '.join(domain_names[:6])}")
    if range_names:
        card_parts.append(f"ranges: {', '.join(range_names[:6])}")
    if prop.definition.strip():
        card_parts.append(f"definition: {prop.definition.strip()}")

    metadata: dict[str, Any] = {
        "term_id": prop.property_id,
        "term_kind": "ontology_property",
        "name": prop.name,
        "external_id": None,
        "namespace": None,
        "status": prop.status.value,
        "branch": [],
        "subset": [],
        "parents": [pid for pid in prop.parent_ids if pid in tbox.active_properties],
        "synonyms": list(syns),
        "relations": [],
        "domains": list(prop.domains),
        "ranges": list(prop.ranges),
        "datatype": prop.datatype.value if prop.datatype is not None else None,
        "definition": prop.definition,
    }
    return IndexItem(
        item_id=prop.property_id,
        kind="ontology_property",
        text=" | ".join(part for part in text_parts if part.strip()),
        embedding_text="; ".join(card_parts),
        metadata=metadata,
    )


def project_ontology_items(
    ontology: OntologyLike,
    *,
    include_retired: bool = False,
) -> tuple[tuple[IndexItem, ...], int, int]:
    """Deterministically project an :class:`Ontology` into TBox :class:`IndexItem` rows."""
    release = ontology._release
    tbox = ontology.tbox
    items: list[IndexItem] = []
    class_count = 0
    property_count = 0
    for cls in sorted(release.classes, key=lambda c: c.class_id):
        if not include_retired and cls.status is not OntologyStatus.ACTIVE:
            continue
        items.append(_project_class_item(cls, tbox))
        class_count += 1
    for prop in sorted(release.properties, key=lambda p: p.property_id):
        if not include_retired and prop.status is not OntologyStatus.ACTIVE:
            continue
        items.append(_project_property_item(prop, tbox))
        property_count += 1
    return tuple(items), class_count, property_count


def resolve_tbox_vector_search(
    policy: VectorSearchPolicy,
    item_count: int,
    *,
    ann_threshold: int = ANN_AUTO_THRESHOLD,
) -> VectorSearch:
    """Resolve ``exact`` / ``ann`` / ``auto`` for a TBox corpus size."""
    if policy == "exact":
        return "exact"
    if policy == "ann":
        return "ann" if item_count >= 2 else "exact"
    if policy == "auto":
        return "ann" if item_count >= max(2, ann_threshold) else "exact"
    raise ValueError(f"Unsupported vector_search policy: {policy!r}")


def ontology_index_identity(
    ontology: OntologyLike,
    embedder: EmbeddingModel,
    *,
    item_count: int,
    vector_search: VectorSearchPolicy = "auto",
    ann_threshold: int = ANN_AUTO_THRESHOLD,
    include_retired: bool = False,
    projection: ArtifactSpec = ONTOLOGY_INDEX_PROJECTION,
) -> IndexIdentity:
    """Compute the deterministic content-addressed :class:`IndexIdentity` for an ontology."""
    resolved_vs = resolve_tbox_vector_search(vector_search, item_count, ann_threshold=ann_threshold)
    config = indexer_config_for(
        embedder,
        projection=projection,
        vector_search=resolved_vs,
    )
    scope_fp = json_fingerprint(
        {
            "kind": "tbox",
            "ontology_fingerprint": ontology.fingerprint,
            "include_retired": include_retired,
        }
    )
    return IndexIdentity(
        scope_fingerprint=scope_fp,
        projection_fingerprint=projection.fingerprint,
        embedding_fingerprint=config.embedding_fingerprint,
        dimension=config.dimension,
        vector_search=resolved_vs,
        configuration=config,
    )


def _hit_from_search_hit(hit: SearchHit) -> OntologySearchHit:
    meta = hit.item.metadata
    raw_rels = meta.get("relations") or []
    rels = tuple(
        (str(pair[0]), str(pair[1]))
        for pair in raw_rels
        if isinstance(pair, (list, tuple)) and len(pair) == 2
    )
    kind: OntologyTermKind = (
        "ontology_property" if hit.item.kind == "ontology_property" else "ontology_class"
    )
    return OntologySearchHit(
        term_id=str(meta.get("term_id") or hit.item.item_id),
        term_kind=kind,
        name=str(meta.get("name") or hit.item.item_id),
        external_id=str(meta["external_id"]) if meta.get("external_id") else None,
        definition=str(meta.get("definition") or ""),
        score=float(hit.score),
        lexical_rank=hit.lexical_rank,
        vector_rank=hit.vector_rank,
        parents=tuple(str(p) for p in (meta.get("parents") or ())),
        namespace=str(meta["namespace"]) if meta.get("namespace") else None,
        subsets=tuple(str(s) for s in (meta.get("subset") or ())),
        status=str(meta.get("status") or "active"),
        synonyms=tuple(str(s) for s in (meta.get("synonyms") or ())),
        relations=rels,
    )


def _sql_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


class OntologyHybridIndex:
    """Standalone BM25 + Dense + TBox-graph search index over an :class:`Ontology`."""

    def __init__(
        self,
        ontology: OntologyLike,
        backend: LanceDBHybridIndex,
        identity: IndexIdentity,
        *,
        path: Path,
        include_retired: bool = False,
    ) -> None:
        self._ontology = ontology
        self._tbox = ontology.tbox
        self._backend = backend
        self._identity = identity
        self._path = path
        self._include_retired = include_retired
        self._exact_lookup = _build_exact_lookup(self._tbox)

    @property
    def ontology(self) -> OntologyLike:
        return self._ontology

    @property
    def identity(self) -> IndexIdentity:
        return self._identity

    @property
    def generation_id(self) -> str:
        return self._identity.generation_id

    @property
    def path(self) -> Path:
        return self._path

    @property
    def count(self) -> int:
        return self._backend._count

    @property
    def last_prefilter_scans(self) -> int:
        return self._backend.last_prefilter_scans

    @classmethod
    def build(
        cls,
        path: str | Path,
        ontology: OntologyLike,
        *,
        embeddings: EmbeddingModel,
        vector_search: VectorSearchPolicy = "auto",
        ann_threshold: int = ANN_AUTO_THRESHOLD,
        include_retired: bool = False,
        max_items: int | None = None,
        max_payload_bytes: int | None = None,
    ) -> Self:
        """Build a new immutable standalone ontology hybrid index at ``path``."""
        target = Path(path)
        items, _, _ = project_ontology_items(ontology, include_retired=include_retired)
        identity = ontology_index_identity(
            ontology,
            embeddings,
            item_count=len(items),
            vector_search=vector_search,
            ann_threshold=ann_threshold,
            include_retired=include_retired,
        )
        backend = LanceDBHybridIndex.build(
            target,
            identity,
            items,
            embeddings,
            profile="tbox",
            max_items=max_items,
            max_payload_bytes=max_payload_bytes,
        )
        return cls(
            ontology,
            backend,
            identity,
            path=target,
            include_retired=include_retired,
        )

    @classmethod
    def open(
        cls,
        path: str | Path,
        ontology: OntologyLike,
        *,
        embeddings: EmbeddingModel | None = None,
        include_retired: bool = False,
        max_items: int | None = None,
    ) -> Self:
        """Reopen a sealed ontology hybrid index without re-embedding any terms."""
        target = Path(path)
        manifest = LanceDBHybridIndex.describe(target)
        expected_scope = json_fingerprint(
            {
                "kind": "tbox",
                "ontology_fingerprint": ontology.fingerprint,
                "include_retired": include_retired,
            }
        )
        if manifest.identity.scope_fingerprint != expected_scope:
            raise ValueError(
                "Ontology index scope mismatch; rebuild index for this ontology fingerprint"
            )
        if manifest.profile != "tbox":
            raise ValueError(f"Expected a 'tbox' LanceDB index, found {manifest.profile!r}")
        if embeddings is not None:
            expected_cfg = indexer_config_for(
                embeddings,
                projection=ONTOLOGY_INDEX_PROJECTION,
                fallback_dimension=manifest.identity.dimension,
                vector_search=manifest.identity.vector_search,
            )
            if manifest.identity.embedding_fingerprint != expected_cfg.embedding_fingerprint:
                raise ValueError(
                    "Ontology index embedding fingerprint mismatch; rebuild with matching embedder"
                )
            active_embedder: EmbeddingModel = embeddings
        else:
            active_embedder = _LexicalOnlyOntologyEmbedder()
        backend = LanceDBHybridIndex.open(
            target,
            manifest.identity,
            active_embedder,
            profile="tbox",
            max_items=max_items,
        )
        return cls(
            ontology,
            backend,
            manifest.identity,
            path=target,
            include_retired=include_retired,
        )

    @classmethod
    def sync(
        cls,
        directory: str | Path,
        ontology: OntologyLike,
        *,
        embeddings: EmbeddingModel,
        vector_search: VectorSearchPolicy = "auto",
        ann_threshold: int = ANN_AUTO_THRESHOLD,
        include_retired: bool = False,
        force_rebuild: bool = False,
        max_items: int | None = None,
        max_payload_bytes: int | None = None,
        on_stage: Callable[[str, int, int | None, str], None] | None = None,
    ) -> tuple[Self, OntologyIndexBuildReport]:
        """Build or reuse a content-addressed ontology hybrid index under ``directory``.

        Reuses an existing matching generation with **0 embedding calls**.
        """
        started = perf_counter()
        if on_stage is not None:
            on_stage("preparing", 0, None, "Projecting ontology terms for index sync")
        root = Path(directory)
        items, class_count, property_count = project_ontology_items(
            ontology, include_retired=include_retired
        )
        identity = ontology_index_identity(
            ontology,
            embeddings,
            item_count=len(items),
            vector_search=vector_search,
            ann_threshold=ann_threshold,
            include_retired=include_retired,
        )
        onto_hex = ontology.fingerprint.removeprefix("sha256:")
        gen_hex = identity.generation_id.removeprefix("sha256:")
        onto_dir = root / onto_hex
        gen_path = onto_dir / gen_hex
        current_file = onto_dir / _CURRENT_MANIFEST

        if gen_path.is_dir() and not force_rebuild:
            reopened = cls.open(
                gen_path,
                ontology,
                embeddings=embeddings,
                include_retired=include_retired,
                max_items=max_items,
            )
            _write_current_manifest(
                current_file,
                generation_id=identity.generation_id,
                ontology_fingerprint=ontology.fingerprint,
                embedding_fingerprint=identity.embedding_fingerprint,
                dimension=identity.dimension,
                vector_search=identity.vector_search,
                include_retired=include_retired,
            )
            elapsed_ms = (perf_counter() - started) * 1000.0
            report = OntologyIndexBuildReport(
                generation_id=identity.generation_id,
                ontology_fingerprint=ontology.fingerprint,
                reused=True,
                total_terms=len(items),
                class_count=class_count,
                property_count=property_count,
                vector_search=identity.vector_search,
                elapsed_ms=elapsed_ms,
                path=gen_path,
            )
            return reopened, report

        if force_rebuild and gen_path.exists():
            shutil.rmtree(gen_path)

        with log_stage(
            "ontology.hybrid_index.sync",
            terms=len(items),
            vector_search=identity.vector_search,
        ):
            if on_stage is not None:
                on_stage(
                    "preparing",
                    len(items),
                    len(items),
                    f"Projected {len(items)} ontology term(s)",
                )
            backend = LanceDBHybridIndex.build(
                gen_path,
                identity,
                items,
                embeddings,
                profile="tbox",
                max_items=max_items,
                max_payload_bytes=max_payload_bytes,
                on_stage=on_stage,
            )
            _write_current_manifest(
                current_file,
                generation_id=identity.generation_id,
                ontology_fingerprint=ontology.fingerprint,
                embedding_fingerprint=identity.embedding_fingerprint,
                dimension=identity.dimension,
                vector_search=identity.vector_search,
                include_retired=include_retired,
            )
        elapsed_ms = (perf_counter() - started) * 1000.0
        _LOGGER.info(
            "Built OntologyHybridIndex in %.1fms (terms=%d classes=%d props=%d vs=%s)",
            elapsed_ms,
            len(items),
            class_count,
            property_count,
            identity.vector_search,
        )
        index = cls(
            ontology,
            backend,
            identity,
            path=gen_path,
            include_retired=include_retired,
        )
        report = OntologyIndexBuildReport(
            generation_id=identity.generation_id,
            ontology_fingerprint=ontology.fingerprint,
            reused=False,
            total_terms=len(items),
            class_count=class_count,
            property_count=property_count,
            vector_search=identity.vector_search,
            elapsed_ms=elapsed_ms,
            path=gen_path,
        )
        return index, report

    @classmethod
    def open_current(
        cls,
        directory: str | Path,
        ontology: OntologyLike,
        *,
        embeddings: EmbeddingModel | None = None,
        max_items: int | None = None,
    ) -> Self | None:
        """Open the current synced ontology index under ``directory`` if present."""
        onto_hex = ontology.fingerprint.removeprefix("sha256:")
        onto_dir = Path(directory) / onto_hex
        current_file = onto_dir / _CURRENT_MANIFEST
        if not current_file.is_file():
            return None
        data = json.loads(current_file.read_text(encoding="utf-8"))
        gen_id = str(data.get("generation_id") or "")
        if not gen_id:
            return None
        gen_path = onto_dir / gen_id.removeprefix("sha256:")
        if not gen_path.is_dir():
            return None
        return cls.open(
            gen_path,
            ontology,
            embeddings=embeddings,
            include_retired=bool(data.get("include_retired", False)),
            max_items=max_items,
        )

    def resolve_term_id(self, identifier: str) -> str | None:
        """Resolve a canonical ID, CURIE ``external_id``, or native label to canonical ID."""
        if identifier in self._tbox.active_classes or identifier in self._tbox.active_properties:
            return identifier
        cid = self._tbox.external_id_to_class_id.get(identifier)
        if cid is None:
            cid = self._tbox.external_id_to_class_id.get(identifier.casefold())
        if cid is not None:
            return cid
        if identifier in self._tbox.native_label_to_id:
            return self._tbox.native_label_to_id[identifier]
        if identifier in self._tbox.native_predicate_to_id:
            return self._tbox.native_predicate_to_id[identifier]
        return None

    def get_term(self, identifier: str, *, max_children: int = 20) -> OntologyTermCard | None:
        """Return a compact structural card for a class or property in O(1)."""
        resolved = self.resolve_term_id(identifier)
        if resolved is None:
            return None
        cls = self._tbox.active_classes.get(resolved)
        if cls is not None:
            parents = tuple(
                (pid, self._tbox.active_classes[pid].name)
                for pid in cls.parent_ids
                if pid in self._tbox.active_classes
            )
            child_ids = self._tbox.children_by_parent.get(resolved, ())[:max_children]
            children = tuple(
                (cid, self._tbox.active_classes[cid].name)
                for cid in child_ids
                if cid in self._tbox.active_classes
            )
            rels_out = tuple(
                (
                    self._tbox.active_properties[r.predicate_id].name,
                    r.target_class_id,
                    self._tbox.active_classes[r.target_class_id].name,
                )
                for r in self._tbox.relations_out.get(resolved, ())
                if r.predicate_id in self._tbox.active_properties
                and r.target_class_id in self._tbox.active_classes
            )
            rels_in = tuple(
                (
                    self._tbox.active_properties[pid].name,
                    src_id,
                    self._tbox.active_classes[src_id].name,
                )
                for pid, src_id in self._tbox.relations_in.get(resolved, ())[:max_children]
                if pid in self._tbox.active_properties and src_id in self._tbox.active_classes
            )
            all_syns = _dedupe_preserve((*cls.aliases, *(s.text for s in cls.scoped_synonyms)))
            ancestors_and_self = self._tbox.ancestors_of(resolved) | {resolved}
            attrs = tuple(
                (p.property_id, p.name)
                for p in self._tbox.active_properties.values()
                if p.datatype is not None
                and (not p.domains or bool(ancestors_and_self.intersection(p.domains)))
            )
            return OntologyTermCard(
                term_id=cls.class_id,
                term_kind="ontology_class",
                name=cls.name,
                external_id=cls.external_id,
                definition=cls.definition,
                status=cls.status.value,
                namespace=cls.namespace,
                subsets=cls.subsets,
                synonyms=all_syns,
                parents=parents,
                children=children,
                relations_out=rels_out,
                relations_in=rels_in,
                attributes=attrs,
            )

        prop = self._tbox.active_properties.get(resolved)
        if prop is not None:
            parents = tuple(
                (pid, self._tbox.active_properties[pid].name)
                for pid in prop.parent_ids
                if pid in self._tbox.active_properties
            )
            domains = tuple(
                (cid, self._tbox.active_classes[cid].name)
                for cid in prop.domains
                if cid in self._tbox.active_classes
            )
            ranges = tuple(
                (cid, self._tbox.active_classes[cid].name)
                for cid in prop.ranges
                if cid in self._tbox.active_classes
            )
            return OntologyTermCard(
                term_id=prop.property_id,
                term_kind="ontology_property",
                name=prop.name,
                external_id=None,
                definition=prop.definition,
                status=prop.status.value,
                synonyms=_dedupe_preserve(prop.aliases),
                parents=parents,
                domains=domains,
                ranges=ranges,
            )
        return None

    def _branch_filter(self, branch: str) -> tuple[str | None, MetadataFilter | None]:
        resolved = self.resolve_term_id(branch)
        if resolved is not None and resolved in self._tbox.active_classes:
            cls = self._tbox.active_classes[resolved]
            is_root = not any(p in self._tbox.active_classes for p in cls.parent_ids)
            if is_root:
                return f"array_has(col_branch, {_sql_quote(resolved)})", None
            allowed = self._tbox.subclasses_of(resolved)
            if len(allowed) <= _MAX_SQL_IN_IDS:
                quoted = ", ".join(_sql_quote(cid) for cid in sorted(allowed))
                return f"item_id IN ({quoted})", None
            return None, lambda meta: str(meta.get("term_id")) in allowed
        return f"array_has(col_branch, {_sql_quote(branch)})", None

    def search(
        self,
        query: str,
        *,
        top_k: int = 10,
        mode: SearchMode = "hybrid",
        kind: OntologyTermKind | None = None,
        branch: str | None = None,
        subset: str | None = None,
        namespace: str | None = None,
        include_retired: bool = False,
        filters: Mapping[str, Any] | None = None,
        candidate_k: int | None = None,
        nprobes: int | None = None,
        query_vector: Sequence[float] | None = None,
    ) -> tuple[OntologySearchHit, ...]:
        """Search ontology classes and/or properties via BM25, vector, or hybrid RRF."""
        if kind is not None and kind not in ("ontology_class", "ontology_property"):
            raise ValueError(f"Unsupported ontology term kind: {kind!r}")
        filter_spec: dict[str, Any] = dict(filters) if filters else {}
        if not include_retired and "status" not in filter_spec:
            filter_spec["status"] = "active"
        if subset is not None:
            filter_spec["subset"] = subset
        if namespace is not None:
            filter_spec["namespace"] = namespace

        compiled = compile_tbox_filter(filter_spec)
        branch_sql, branch_cb = self._branch_filter(branch) if branch is not None else (None, None)
        sql_filter = combine_sql(compiled.sql_predicate, branch_sql)
        callback = combine_callbacks(compiled.residual_callback(), branch_cb)

        item_kind: ItemKind | None = kind
        if mode == "hybrid":
            eff_k = min(1000, max(20, 2 * top_k)) if candidate_k is None else candidate_k
            if callback is None:
                vec_future = _TBOX_LEG_POOL.submit(
                    self._backend.search,
                    query,
                    top_k=eff_k,
                    mode="vector",
                    kind=item_kind,
                    metadata_filter=None,
                    sql_filter=sql_filter,
                    nprobes=nprobes,
                    query_vector=query_vector,
                )
                try:
                    lex_hits = self._backend.search(
                        query,
                        top_k=eff_k,
                        mode="lexical",
                        kind=item_kind,
                        metadata_filter=None,
                        sql_filter=sql_filter,
                    )
                except BaseException:
                    vec_future.cancel()
                    raise
                vec_hits = vec_future.result()
            else:
                lex_hits = self._backend.search(
                    query,
                    top_k=eff_k,
                    mode="lexical",
                    kind=item_kind,
                    metadata_filter=callback,
                    sql_filter=sql_filter,
                )
                vec_hits = self._backend.search(
                    query,
                    top_k=eff_k,
                    mode="vector",
                    kind=item_kind,
                    metadata_filter=callback,
                    sql_filter=sql_filter,
                    nprobes=nprobes,
                    query_vector=query_vector,
                )
            hits = _fuse_tbox_hits(lex_hits, vec_hits, top_k=top_k, query=query)
        else:
            raw_hits = self._backend.search(
                query,
                top_k=top_k,
                mode=mode,
                kind=item_kind,
                metadata_filter=callback,
                sql_filter=sql_filter,
                candidate_k=candidate_k,
                nprobes=nprobes,
                query_vector=query_vector,
            )
            hits = tuple(_hit_from_search_hit(h) for h in raw_hits)

        if mode in ("lexical", "hybrid"):
            hits = self._promote_exact_matches(
                query,
                hits,
                top_k=top_k,
                kind=kind,
                branch=branch,
                compiled_filter=compiled,
            )
        return hits

    def _promote_exact_matches(
        self,
        query: str,
        hits: tuple[OntologySearchHit, ...],
        *,
        top_k: int,
        kind: OntologyTermKind | None,
        branch: str | None,
        compiled_filter: Any,
    ) -> tuple[OntologySearchHit, ...]:
        key = query.strip().casefold()
        exact_ids = self._exact_lookup.get(key)
        if not exact_ids:
            return hits
        branch_allowed: frozenset[str] | None = None
        if branch is not None:
            resolved_branch = self.resolve_term_id(branch)
            if resolved_branch is not None and resolved_branch in self._tbox.active_classes:
                branch_allowed = self._tbox.subclasses_of(resolved_branch)
        promoted: list[OntologySearchHit] = []
        existing_by_id = {h.term_id: h for h in hits}
        base_score = (hits[0].score + 1.0) if hits else 1.0
        for offset, tid in enumerate(exact_ids):
            item = self._backend.lookup(tid)
            if item is None:
                continue
            if kind is not None and item.kind != kind:
                continue
            if not compiled_filter.matches(item.metadata):
                continue
            if branch is not None:
                if branch_allowed is not None:
                    if tid not in branch_allowed:
                        continue
                elif branch not in (item.metadata.get("branch") or ()):
                    continue
            prev = existing_by_id.get(tid)
            if prev is not None:
                promoted.append(
                    OntologySearchHit(
                        term_id=prev.term_id,
                        term_kind=prev.term_kind,
                        name=prev.name,
                        external_id=prev.external_id,
                        definition=prev.definition,
                        score=base_score - offset * 1e-4,
                        lexical_rank=1,
                        vector_rank=prev.vector_rank,
                        parents=prev.parents,
                        namespace=prev.namespace,
                        subsets=prev.subsets,
                        status=prev.status,
                        synonyms=prev.synonyms,
                        relations=prev.relations,
                    )
                )
            else:
                promoted.append(
                    _hit_from_search_hit(
                        SearchHit(
                            item=item,
                            score=base_score - offset * 1e-4,
                            lexical_rank=1,
                            vector_rank=None,
                        )
                    )
                )
        if not promoted:
            return hits
        promoted_ids = {h.term_id for h in promoted}
        tail = [h for h in hits if h.term_id not in promoted_ids]
        return tuple((promoted + tail)[:top_k])

    def _collect_seed_terms(
        self, seeds: Iterable[OntologySearchHit | str]
    ) -> tuple[list[str], list[str]]:
        seed_classes: list[str] = []
        seed_props: list[str] = []
        seen_c: set[str] = set()
        seen_p: set[str] = set()
        for entry in seeds:
            raw_id = entry.term_id if isinstance(entry, OntologySearchHit) else str(entry)
            resolved = self.resolve_term_id(raw_id)
            if resolved is None:
                continue
            if resolved in self._tbox.active_classes and resolved not in seen_c:
                seen_c.add(resolved)
                seed_classes.append(resolved)
            elif resolved in self._tbox.active_object_properties and resolved not in seen_p:
                seen_p.add(resolved)
                seed_props.append(resolved)
        return seed_classes, seed_props

    def _expand_tbox_neighbors(
        self,
        kept_classes: list[str],
        kept_class_set: set[str],
        discovered_preds: list[str],
        seen_disc_preds: set[str],
        *,
        max_classes: int,
        hops: int,
        allowed_rel_preds: frozenset[str] | None,
    ) -> None:
        frontier = list(kept_classes)
        for _ in range(hops):
            if len(kept_classes) >= max_classes or not frontier:
                break
            next_frontier: list[str] = []
            for cid in frontier:
                for rel in self._tbox.relations_out.get(cid, ()):
                    if allowed_rel_preds is not None and rel.predicate_id not in allowed_rel_preds:
                        continue
                    if (
                        rel.predicate_id in self._tbox.active_object_properties
                        and rel.predicate_id not in seen_disc_preds
                    ):
                        seen_disc_preds.add(rel.predicate_id)
                        discovered_preds.append(rel.predicate_id)
                    if (
                        len(kept_classes) < max_classes
                        and rel.target_class_id in self._tbox.active_classes
                        and rel.target_class_id not in kept_class_set
                    ):
                        kept_class_set.add(rel.target_class_id)
                        kept_classes.append(rel.target_class_id)
                        next_frontier.append(rel.target_class_id)
                for pid, src_id in self._tbox.relations_in.get(cid, ()):
                    if allowed_rel_preds is not None and pid not in allowed_rel_preds:
                        continue
                    if pid in self._tbox.active_object_properties and pid not in seen_disc_preds:
                        seen_disc_preds.add(pid)
                        discovered_preds.append(pid)
                    if (
                        len(kept_classes) < max_classes
                        and src_id in self._tbox.active_classes
                        and src_id not in kept_class_set
                    ):
                        kept_class_set.add(src_id)
                        kept_classes.append(src_id)
                        next_frontier.append(src_id)
            frontier = next_frontier

    def _expand_hierarchy_classes(
        self,
        seed_classes: list[str],
        kept_classes: list[str],
        kept_class_set: set[str],
        *,
        max_classes: int,
        include_ancestors: bool,
        include_children: bool,
        max_children_per_seed: int,
    ) -> None:
        if include_ancestors and len(kept_classes) < max_classes:
            anc_queue = list(kept_classes)
            visited_anc = set(kept_classes)
            while anc_queue and len(kept_classes) < max_classes:
                cid = anc_queue.pop(0)
                for parent in self._tbox.active_classes[cid].parent_ids:
                    if parent not in self._tbox.active_classes or parent in visited_anc:
                        continue
                    visited_anc.add(parent)
                    if parent not in kept_class_set and len(kept_classes) < max_classes:
                        kept_class_set.add(parent)
                        kept_classes.append(parent)
                        anc_queue.append(parent)

        if include_children and len(kept_classes) < max_classes:
            for cid in seed_classes:
                added_here = 0
                for child in self._tbox.children_by_parent.get(cid, ()):
                    if added_here >= max_children_per_seed or len(kept_classes) >= max_classes:
                        break
                    if child in self._tbox.active_classes and child not in kept_class_set:
                        kept_class_set.add(child)
                        kept_classes.append(child)
                        added_here += 1

    def _select_slice_predicates(
        self,
        kept_class_set: set[str],
        discovered_preds: list[str],
        seen_disc_preds: set[str],
        *,
        max_predicates: int,
    ) -> list[str]:
        if max_predicates == 0:
            return []
        full_schema = self._ontology.schema
        full_domains = full_schema.domains.to_dict()
        full_ranges = full_schema.ranges.to_dict()
        for pid in full_schema.allowed_predicates:
            if pid in seen_disc_preds:
                continue
            dom = full_domains.get(pid)
            rng = full_ranges.get(pid)
            dom_ok = dom is None or any(c in kept_class_set for c in dom)
            rng_ok = rng is None or any(c in kept_class_set for c in rng)
            if dom_ok and rng_ok and pid in self._tbox.active_object_properties:
                seen_disc_preds.add(pid)
                discovered_preds.append(pid)
        return discovered_preds[:max_predicates]

    def expand_to_slice(
        self,
        seeds: Iterable[OntologySearchHit | str],
        *,
        max_classes: int = 20,
        max_predicates: int = 8,
        hops: int = 1,
        include_ancestors: bool = True,
        include_children: bool = False,
        max_children_per_seed: int = 2,
        relation_predicates: Iterable[str] | None = None,
        include_domain_range_classes: bool = False,
        selector_spec: ArtifactSpec | None = None,
    ) -> OntologySlice:
        """Deterministically expand seed terms along TBox edges into a budgeted OntologySlice."""
        if type(max_classes) is not int or max_classes < 1:
            raise ValueError("max_classes must be a positive integer")
        if type(max_predicates) is not int or max_predicates < 0:
            raise ValueError("max_predicates must be a non-negative integer")
        if type(hops) is not int or hops < 0:
            raise ValueError("hops must be a non-negative integer")

        allowed_rel_preds: frozenset[str] | None = None
        if relation_predicates is not None:
            resolved_preds = {
                pid for raw in relation_predicates if (pid := self.resolve_term_id(raw)) is not None
            }
            allowed_rel_preds = frozenset(resolved_preds)

        seed_classes, seed_props = self._collect_seed_terms(seeds)
        kept_classes: list[str] = list(seed_classes[:max_classes])
        kept_class_set: set[str] = set(kept_classes)
        discovered_preds: list[str] = list(seed_props)
        seen_disc_preds: set[str] = set(discovered_preds)

        self._expand_tbox_neighbors(
            kept_classes,
            kept_class_set,
            discovered_preds,
            seen_disc_preds,
            max_classes=max_classes,
            hops=hops,
            allowed_rel_preds=allowed_rel_preds,
        )
        self._expand_hierarchy_classes(
            seed_classes,
            kept_classes,
            kept_class_set,
            max_classes=max_classes,
            include_ancestors=include_ancestors,
            include_children=include_children,
            max_children_per_seed=max_children_per_seed,
        )
        chosen_preds = self._select_slice_predicates(
            kept_class_set,
            discovered_preds,
            seen_disc_preds,
            max_predicates=max_predicates,
        )

        if not kept_classes and self._tbox.active_classes:
            kept_classes.append(sorted(self._tbox.active_classes)[0])

        spec = selector_spec or ArtifactSpec(
            implementation="synirmos.processing.ontology.hybrid_index:TBoxGraphExpansion",
            implementation_version="1",
            config_fingerprint=json_fingerprint(
                {
                    "max_classes": max_classes,
                    "max_predicates": max_predicates,
                    "hops": hops,
                    "include_ancestors": include_ancestors,
                    "include_children": include_children,
                    "max_children_per_seed": max_children_per_seed,
                    "relation_predicates": sorted(allowed_rel_preds)
                    if allowed_rel_preds is not None
                    else None,
                }
            ),
        )
        return slice_release(
            self._ontology._release,
            self._ontology.schema,
            class_ids=kept_classes,
            predicate_ids=chosen_preds,
            include_ancestors=False,
            include_domain_range_classes=include_domain_range_classes,
            selector_spec=spec,
        )

    def search_slice(
        self,
        query: str,
        *,
        top_k: int = 10,
        mode: SearchMode = "hybrid",
        branch: str | None = None,
        subset: str | None = None,
        namespace: str | None = None,
        max_classes: int = 20,
        max_predicates: int = 8,
        hops: int = 1,
        include_ancestors: bool = True,
        include_children: bool = False,
        query_vector: Sequence[float] | None = None,
    ) -> tuple[tuple[OntologySearchHit, ...], OntologySlice]:
        """Run hybrid TBox search and expand top hits into a budgeted :class:`OntologySlice`."""
        hits = self.search(
            query,
            top_k=top_k,
            mode=mode,
            branch=branch,
            subset=subset,
            namespace=namespace,
            query_vector=query_vector,
        )
        ontology_slice = self.expand_to_slice(
            hits,
            max_classes=max_classes,
            max_predicates=max_predicates,
            hops=hops,
            include_ancestors=include_ancestors,
            include_children=include_children,
        )
        return hits, ontology_slice


def _build_exact_lookup(tbox: TBoxIndex) -> dict[str, tuple[str, ...]]:
    """Build O(1) lookup from casefolded canonical ID, CURIE, name, or EXACT synonym."""
    buckets: dict[str, list[str]] = {}

    def _add(key: str, term_id: str) -> None:
        norm = key.strip().casefold()
        if not norm:
            return
        lst = buckets.setdefault(norm, [])
        if term_id not in lst:
            lst.append(term_id)

    for cid, cls in sorted(tbox.active_classes.items()):
        _add(cid, cid)
        _add(cls.name, cid)
        if cls.external_id:
            _add(cls.external_id, cid)
            if ":" in cls.external_id:
                _add(cls.external_id.replace(":", "_"), cid)
        for alias in cls.aliases:
            _add(alias, cid)
        for syn in cls.scoped_synonyms:
            if syn.scope == "EXACT":
                _add(_clean_bm25_synonym(syn.text), cid)
    for pid, prop in sorted(tbox.active_properties.items()):
        _add(pid, pid)
        _add(prop.name, pid)
        for alias in prop.aliases:
            _add(alias, pid)
    return {k: tuple(v) for k, v in buckets.items()}


def _fuse_tbox_hits(
    lexical: Sequence[SearchHit],
    vector: Sequence[SearchHit],
    *,
    top_k: int,
    query: str = "",
) -> tuple[OntologySearchHit, ...]:
    """Reciprocal Rank Fusion calibrated for TBox search.

    Uses sharp RRF (``k=4``) so a single-modality Rank #1 hit beats noisy
    low-ranked dual matches while genuine top-rank consensus wins decisively.
    Long descriptive/paraphrase queries (``>= 5`` whitespace tokens) down-weight
    BM25 slightly because full definitions are indexed in dense ``embedding_text``.
    """
    items: dict[str, IndexItem] = {}
    lex_ranks: dict[str, int] = {}
    vec_ranks: dict[str, int] = {}
    for rank, hit in enumerate(lexical, 1):
        items[hit.item.item_id] = hit.item
        lex_ranks[hit.item.item_id] = rank
    for rank, hit in enumerate(vector, 1):
        items[hit.item.item_id] = hit.item
        vec_ranks[hit.item.item_id] = rank

    token_count = len(query.split())
    w_lex = 0.5 if token_count >= 5 else 1.0
    w_vec = 1.0

    def _score(item_id: str) -> float:
        total = 0.0
        if item_id in lex_ranks:
            total += w_lex / (_TBOX_RRF_K + lex_ranks[item_id])
        if item_id in vec_ranks:
            total += w_vec / (_TBOX_RRF_K + vec_ranks[item_id])
        return total

    ranked_ids = sorted(items, key=lambda key: (-_score(key), key))[:top_k]
    return tuple(
        _hit_from_search_hit(
            SearchHit(
                item=items[item_id],
                score=_score(item_id),
                lexical_rank=lex_ranks.get(item_id),
                vector_rank=vec_ranks.get(item_id),
            )
        )
        for item_id in ranked_ids
    )


def _write_current_manifest(
    path: Path,
    *,
    generation_id: str,
    ontology_fingerprint: str,
    embedding_fingerprint: str,
    dimension: int,
    vector_search: VectorSearch,
    include_retired: bool,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generation_id": generation_id,
        "ontology_fingerprint": ontology_fingerprint,
        "embedding_fingerprint": embedding_fingerprint,
        "dimension": dimension,
        "vector_search": vector_search,
        "include_retired": include_retired,
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, sort_keys=True, indent=2), encoding="utf-8")
    tmp.replace(path)
