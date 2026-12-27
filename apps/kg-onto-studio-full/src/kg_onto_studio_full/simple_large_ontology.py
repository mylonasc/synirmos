"""Large-ontology (OBO 1.4 / OWL / RDF) support, TBox hybrid index & search for Simplified KB Studio."""

from __future__ import annotations

import re
import time
from collections.abc import Mapping
from pathlib import Path
from threading import Lock
from typing import Any

from synirmos import (
    AgenticLoopExtractor,
    AgenticLoopLimits,
    HybridOntologySelector,
    KnowledgeBase,
    Ontology,
    OntologyHybridIndex,
)
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.embeddings.hybrid import EmbeddingModel, SearchMode, VectorSearchPolicy
from synirmos.integrations.llm_providers import EmbeddingModelConfig
from synirmos.processing.agentic.common import AgentCache
from synirmos.processing.ontology.obo import OntologyReadLimits
from synirmos.processing.ontology.vocabulary import OntologySlice, slice_release

from . import models
from .workspace import Missing, Workbench

MAX_ONTOLOGY_BYTES = 25 * 1024 * 1024
LARGE_ONTOLOGY_CLASS_THRESHOLD = 60
SUPPORTED_ONTOLOGY_EXTS = frozenset({".obo", ".owl", ".rdf", ".xml", ".ttl", ".json"})

_ONTOLOGY_CACHE_LOCK = Lock()
_ONTOLOGY_CACHE: dict[tuple[str, int, int], Ontology] = {}

PLANT_ONTOLOGY_SUGGESTED_QUERIES: list[dict[str, Any]] = [
    {
        "label": "Meristem subclasses · PO:0009013",
        "query": "meristem",
        "filters": "",
        "entity_types": "PO:0009013",
        "reasoning": True,
    },
    {
        "label": "Floral development · petal & meristem",
        "query": "petal floral meristem",
        "filters": "",
        "entity_types": "",
        "reasoning": True,
    },
    {
        "label": "Vascular leaf & photosynthesis",
        "query": "vascular leaf mesophyll xylem",
        "filters": "",
        "entity_types": "",
        "reasoning": True,
    },
]

PLANT_ONTOLOGY_SAMPLES: tuple[dict[str, Any], ...] = (
    {
        "id": "po-arabidopsis-floral",
        "title": "Plant Ontology · Arabidopsis floral development",
        "preset": "plant_ontology",
        "key": "arabidopsis-floral",
        "media_type": "text/markdown",
        "metadata": {"domain": "plant-biology", "species": "Arabidopsis thaliana"},
        "text": (
            "# Arabidopsis Floral Meristem Development\n\n"
            "During floral transition, the shoot apical meristem produces a floral meristem "
            "at the apex of the shoot axis. Each petal develops from the floral meristem, "
            "alongside the sepal, stamen, and gynoecium of the angiosperm flower."
        ),
    },
    {
        "id": "po-leaf-vascular",
        "title": "Plant Ontology · Leaf anatomy & vascular tissue",
        "preset": "plant_ontology",
        "key": "leaf-anatomy",
        "media_type": "text/markdown",
        "metadata": {"domain": "plant-biology", "organ": "leaf"},
        "text": (
            "# Vascular Leaf Anatomy\n\n"
            "In a mature vascular leaf, the palisade mesophyll is part of the photosynthetic "
            "ground tissue while the stomatal complex regulates gas exchange across the epidermis. "
            "Xylem transports water from the root apical meristem and phloem distributes assimilates."
        ),
    },
    {
        "id": "po-ambiguous-meristem",
        "title": "Plant Ontology · Ambiguous meristem microscopy note",
        "preset": "plant_ontology",
        "key": "meristem-microscopy",
        "media_type": "text/plain",
        "metadata": {"domain": "plant-biology", "assay": "microscopy"},
        "text": (
            "A petal develops from the floral meristem recorded in the Arabidopsis reference catalog. "
            "A separate microscopy slide labeled “meristem” has no organ annotation and could match "
            "either the shoot apical meristem or the root apical meristem."
        ),
    },
)


def _repo_root() -> Path | None:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "src" / "synirmos").is_dir() and (parent / "tests").is_dir():
            return parent
    return None


def resolve_plant_ontology_paths() -> tuple[Path | None, Path | None]:
    """Return ``(full_po_obo_path, slice_po_obo_path)`` if present on disk."""
    repo = _repo_root()
    if repo is None:
        return None, None
    full_path = repo / "examples" / "plant_ontology" / ".cache" / "ontology" / "po.obo"
    slice_path = repo / "tests" / "fixtures" / "plant_ontology" / "po_slice.obo"
    return (
        full_path if full_path.is_file() else None,
        slice_path if slice_path.is_file() else None,
    )


def load_ontology_file_cached(path: Path) -> Ontology:
    """Load an OBO/OWL/TTL/JSON ontology with mtime+size memoization."""
    resolved = path.resolve()
    st = resolved.stat()
    cache_key = (str(resolved), st.st_mtime_ns, st.st_size)
    with _ONTOLOGY_CACHE_LOCK:
        cached = _ONTOLOGY_CACHE.get(cache_key)
        if cached is not None:
            return cached
    loaded = Ontology.load(resolved, limits=OntologyReadLimits.large())
    with _ONTOLOGY_CACHE_LOCK:
        # Keep cache bounded
        if len(_ONTOLOGY_CACHE) >= 8:
            _ONTOLOGY_CACHE.clear()
        _ONTOLOGY_CACHE[cache_key] = loaded
    return loaded


SIMPLE_ONTOLOGIES_DIR = "simple_ontologies"


def ontologies_dir(ws_root: Path) -> Path:
    return ws_root / SIMPLE_ONTOLOGIES_DIR


def load_active_ontology(ws_root: Path, meta: Mapping[str, Any]) -> Ontology | None:
    """Load either the file-backed large ontology or the inline ``Ontology.from_dict`` schema."""
    source = meta.get("ontology_source")
    if isinstance(source, Mapping) and source.get("kind") == "file":
        rel = source.get("filename")
        if isinstance(rel, str) and rel.strip():
            target = ontologies_dir(ws_root) / rel
            if target.is_file():
                return load_ontology_file_cached(target)
        # Fallback to bundled Plant Ontology if the preset points to it
        preset = str(meta.get("preset") or "")
        if preset.startswith("plant_ontology"):
            full_po, slice_po = resolve_plant_ontology_paths()
            chosen = slice_po if preset == "plant_ontology_slice" else (full_po or slice_po)
            if chosen is not None:
                return load_ontology_file_cached(chosen)
        return None

    raw = meta.get("ontology")
    if not isinstance(raw, Mapping):
        return None
    entities = raw.get("entities") or {}
    relations = raw.get("relations") or {}
    if not entities and not relations:
        return None
    return Ontology.from_dict({"entities": entities, "relations": relations})


def is_large_ontology(ontology: Ontology | None, meta: Mapping[str, Any] | None = None) -> bool:
    source = (meta or {}).get("ontology_source")
    if isinstance(source, Mapping) and source.get("kind") == "file":
        return True
    if ontology is None:
        return False
    return len(ontology.tbox.active_classes) > LARGE_ONTOLOGY_CLASS_THRESHOLD


def ontology_summary(ontology: Ontology | None, meta: Mapping[str, Any]) -> dict[str, Any]:
    """Return a compact, UI-friendly summary of the active ontology (safe at 1,659+ classes)."""
    full_po, slice_po = resolve_plant_ontology_paths()
    source = meta.get("ontology_source") if isinstance(meta.get("ontology_source"), Mapping) else {}
    source_kind = str(source.get("kind") or "dict")
    source_name = source.get("display_name") or source.get("filename")
    fmt = str(source.get("format") or "dict")

    if ontology is None:
        return {
            "mode": "dict",
            "source_kind": source_kind,
            "source_name": source_name,
            "format": fmt,
            "class_count": 0,
            "property_count": 0,
            "tbox_relation_count": 0,
            "fingerprint": None,
            "top_roots": [],
            "full_po_available": full_po is not None,
            "slice_po_available": slice_po is not None,
        }

    tbox = ontology.tbox
    class_count = len(tbox.active_classes)
    prop_count = len(tbox.active_properties)
    tbox_rel_count = sum(len(cls.relations) for cls in tbox.active_classes.values())
    large = source_kind == "file" or class_count > LARGE_ONTOLOGY_CLASS_THRESHOLD

    roots: list[dict[str, Any]] = []
    for cid, cls in tbox.active_classes.items():
        if not any(p in tbox.active_classes for p in cls.parent_ids):
            desc = len(tbox.subclasses_of(cid)) - 1
            roots.append(
                {
                    "id": cid,
                    "external_id": cls.external_id,
                    "name": cls.name,
                    "descendant_count": max(0, desc),
                    "definition": cls.definition[:200],
                }
            )
    roots.sort(key=lambda r: (-r["descendant_count"], r["name"].lower()))

    return {
        "mode": "large" if large else "dict",
        "source_kind": source_kind,
        "source_name": source_name,
        "format": fmt,
        "class_count": class_count,
        "property_count": prop_count,
        "tbox_relation_count": tbox_rel_count,
        "fingerprint": ontology.fingerprint,
        "top_roots": roots[:12],
        "full_po_available": full_po is not None,
        "slice_po_available": slice_po is not None,
    }


def plant_ontology_preset_descriptor() -> dict[str, Any] | None:
    """Return the Plant Ontology preset entry for ``ONTOLOGY_PRESETS`` (compact metadata)."""
    full_po, slice_po = resolve_plant_ontology_paths()
    chosen = full_po or slice_po
    if chosen is None:
        return None
    if full_po is not None:
        label = "Plant Ontology (Planteome OBO · 1,659 classes)"
        description = (
            "Real Planteome Plant Ontology (po.obo) with 1,659 active classes, "
            "1,006 TBox relations, and OBO CURIEs. Uses standalone OntologyHybridIndex, "
            "HybridOntologySelector slicing, and bounded LangChain agentic loops."
        )
        approx_classes = 1659
        approx_relations = 13
    else:
        label = "Plant Ontology (Bundled OBO slice · 176 classes)"
        description = (
            "Bundled Plant Ontology OBO 1.4 slice (176 classes, 6 relations) showcasing "
            "large-ontology TBox hybrid search, ontology slicing, and agentic extraction."
        )
        approx_classes = 176
        approx_relations = 6
    return {
        "label": label,
        "description": description,
        "source_kind": "file",
        "class_count": approx_classes,
        "relation_count": approx_relations,
        "ontology": {"entities": {}, "relations": {}},
        "suggested_queries": PLANT_ONTOLOGY_SUGGESTED_QUERIES,
    }


def import_ontology_source(
    ws_root: Path,
    meta: dict[str, Any],
    *,
    preset_key: str | None = None,
    filename: str | None = None,
    content: bytes | None = None,
) -> tuple[Ontology, dict[str, Any]]:
    """Persist and validate a file-backed ontology from a Plant Ontology preset or upload."""
    full_po, slice_po = resolve_plant_ontology_paths()
    if preset_key in ("plant_ontology", "plant_ontology_full", "plant_ontology_slice"):
        if preset_key == "plant_ontology_slice":
            src_path = slice_po
        elif preset_key == "plant_ontology_full":
            src_path = full_po
            if src_path is None:
                raise ValueError(
                    "Full po.obo is not cached yet. Run "
                    "`uv run python -m examples.plant_ontology.fetch_corpus --only ontology` "
                    "or load the bundled 176-class Plant Ontology slice."
                )
        else:
            src_path = full_po or slice_po
        if src_path is None:
            raise ValueError("Plant Ontology OBO file could not be located in this checkout")
        raw_bytes = src_path.read_bytes()
        display_name = src_path.name
        ext = src_path.suffix.lower() or ".obo"
        resolved_preset = (
            "plant_ontology_slice"
            if src_path == slice_po and preset_key == "plant_ontology_slice"
            else "plant_ontology"
        )
    else:
        if not content:
            raise ValueError("Uploaded ontology file is empty")
        if len(content) > MAX_ONTOLOGY_BYTES:
            raise ValueError(f"Uploaded ontology exceeds {MAX_ONTOLOGY_BYTES} bytes")
        clean_name = Path(filename or "ontology.obo").name
        ext = Path(clean_name).suffix.lower()
        if ext not in SUPPORTED_ONTOLOGY_EXTS:
            raise ValueError(
                f"Unsupported ontology extension {ext!r}; use one of: "
                + ", ".join(sorted(SUPPORTED_ONTOLOGY_EXTS))
            )
        raw_bytes = content
        display_name = clean_name
        resolved_preset = "custom_large"

    onto_dir = ontologies_dir(ws_root)
    onto_dir.mkdir(parents=True, exist_ok=True)
    # Remove any previous ontology.* file so the workspace has one active file-backed ontology
    for old in onto_dir.glob("ontology.*"):
        if old.is_file():
            old.unlink(missing_ok=True)

    stored_name = f"ontology{ext}"
    stored_path = onto_dir / stored_name
    stored_path.write_bytes(raw_bytes)
    try:
        ontology = load_ontology_file_cached(stored_path)
    except Exception:
        stored_path.unlink(missing_ok=True)
        raise

    meta["preset"] = resolved_preset
    meta["ontology"] = {"entities": {}, "relations": {}}
    meta["ontology_source"] = {
        "kind": "file",
        "filename": stored_name,
        "display_name": display_name,
        "format": ext.lstrip("."),
        "fingerprint": ontology.fingerprint,
    }
    return ontology, meta


def list_embedding_providers(w: Workbench) -> list[dict[str, Any]]:
    """Return available embedding choices (offline hash + configured embedding providers)."""
    caps = models.capabilities()
    choices: list[dict[str, Any]] = [
        {
            "id": "hash",
            "label": "Offline Hash Embeddings (32D · local, no API calls)",
            "kind": "hash",
            "model": "hash-32d",
            "needs_consent": False,
            "default_dimension": 32,
        }
    ]
    for item in models.list_providers(w):
        kind = str(item.get("kind") or "")
        if item.get("supports_embeddings") and item.get("embedding_model") and caps.get(kind):
            default_dim = 256 if "text-embedding-3" in str(item["embedding_model"]) else None
            choices.append(
                {
                    "id": item["id"],
                    "label": f"{item['name']} ({kind} · {item['embedding_model']})",
                    "kind": kind,
                    "model": item["embedding_model"],
                    "needs_consent": True,
                    "default_dimension": default_dim,
                }
            )
    return choices


def resolve_embeddings(
    w: Workbench | None,
    meta: Mapping[str, Any],
    *,
    rag_available: bool,
    provider_id: str | None = None,
    dimension: int | None = None,
    consent: bool = False,
) -> tuple[EmbeddingModel | None, dict[str, Any]]:
    """Resolve the active EmbeddingModel + normalized embedding_config metadata."""
    if not rag_available:
        return None, {
            "mode": "none",
            "provider_id": None,
            "dimension": None,
            "label": "Unavailable",
        }

    stored = (
        dict(meta.get("embedding_config") or {})
        if isinstance(meta.get("embedding_config"), Mapping)
        else {}
    )
    requested_id = provider_id if provider_id is not None else stored.get("provider_id")
    requested_dim = dimension if dimension is not None else stored.get("dimension")

    if not requested_id or requested_id == "hash":
        dim = int(requested_dim) if isinstance(requested_dim, int) and requested_dim >= 8 else 32
        cfg = {
            "mode": "hash",
            "provider_id": "hash",
            "dimension": dim,
            "label": f"Offline Hash ({dim}D)",
        }
        return HashEmbeddings(dimension=dim), cfg

    if w is None:
        raise ValueError("Workbench is required to build a configured embedding provider")
    if not consent and not stored.get("consented"):
        raise ValueError(
            "Confirm consent before sending ontology or graph text to an external embedding provider"
        )
    profile = models.get_provider(w, str(requested_id))
    if not profile.supports_embeddings or not profile.embedding_model:
        raise ValueError(f"Provider {profile.name!r} does not have an embedding model configured")
    provider = models.build_llm_provider(w, profile)
    dim_val = int(requested_dim) if isinstance(requested_dim, int) and requested_dim >= 8 else None
    emb_cfg = EmbeddingModelConfig(model=profile.embedding_model, dimensions=dim_val)
    embedder = provider.build_embedding_model(emb_cfg)
    dim_suffix = f" · {dim_val}D" if dim_val else ""
    cfg = {
        "mode": "provider",
        "provider_id": profile.id,
        "provider_kind": profile.kind,
        "model": profile.embedding_model,
        "dimension": dim_val,
        "consented": True,
        "label": f"{profile.name} ({profile.embedding_model}{dim_suffix})",
    }
    return embedder, cfg


def ontology_index_status(
    kb_dir: Path,
    ontology: Ontology | None,
    meta: Mapping[str, Any],
    *,
    rag_available: bool,
) -> dict[str, Any]:
    """Inspect whether an immutable TBox OntologyHybridIndex exists for the active ontology."""
    emb_cfg = (
        dict(meta.get("embedding_config") or {})
        if isinstance(meta.get("embedding_config"), Mapping)
        else {"mode": "hash", "provider_id": "hash", "dimension": 32, "label": "Offline Hash (32D)"}
    )
    if not rag_available or ontology is None:
        return {
            "rag_available": rag_available,
            "ready": False,
            "generation_id": None,
            "total_terms": 0,
            "class_count": len(ontology.tbox.active_classes) if ontology else 0,
            "property_count": len(ontology.tbox.active_properties) if ontology else 0,
            "vector_search": None,
            "embedding_label": emb_cfg.get("label") or "Offline Hash (32D)",
            "embedding_provider_id": emb_cfg.get("provider_id") or "hash",
            "embedding_dimension": emb_cfg.get("dimension"),
        }

    tbox_dir = kb_dir / "ontology_index"
    opened = OntologyHybridIndex.open_current(tbox_dir, ontology, embeddings=None)
    if opened is None:
        return {
            "rag_available": True,
            "ready": False,
            "generation_id": None,
            "total_terms": 0,
            "class_count": len(ontology.tbox.active_classes),
            "property_count": len(ontology.tbox.active_properties),
            "vector_search": None,
            "embedding_label": emb_cfg.get("label") or "Offline Hash (32D)",
            "embedding_provider_id": emb_cfg.get("provider_id") or "hash",
            "embedding_dimension": emb_cfg.get("dimension"),
        }
    return {
        "rag_available": True,
        "ready": True,
        "generation_id": opened.generation_id,
        "total_terms": opened.count,
        "class_count": len(ontology.tbox.active_classes),
        "property_count": len(ontology.tbox.active_properties),
        "vector_search": opened.identity.vector_search,
        "embedding_label": emb_cfg.get("label") or f"{opened.identity.dimension}D",
        "embedding_provider_id": emb_cfg.get("provider_id") or "hash",
        "embedding_dimension": opened.identity.dimension,
    }


def sync_ontology_index(
    w: Workbench,
    kb_dir: Path,
    meta: dict[str, Any],
    *,
    rag_available: bool,
    vector_search: VectorSearchPolicy = "auto",
    embedding_provider_id: str | None = None,
    embedding_dimension: int | None = None,
    consent: bool = False,
    force_rebuild: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build or reuse the standalone TBox OntologyHybridIndex for the active ontology."""
    if not rag_available:
        raise ValueError(
            "LanceDB hybrid ontology indexing requires the optional extra: uv sync --extra indexed"
        )
    ontology = load_active_ontology(w.root, meta)
    if ontology is None:
        raise ValueError("Load or define an ontology before building the ontology hybrid index")
    embedder, emb_cfg = resolve_embeddings(
        w,
        meta,
        rag_available=True,
        provider_id=embedding_provider_id,
        dimension=embedding_dimension,
        consent=consent,
    )
    assert embedder is not None
    t0 = time.perf_counter()
    with KnowledgeBase.open(kb_dir, ontology=ontology, embeddings=embedder) as kb:
        report = kb.sync_ontology_index(
            vector_search=vector_search,
            force_rebuild=force_rebuild,
        )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    meta["embedding_config"] = emb_cfg
    status = ontology_index_status(kb_dir, ontology, meta, rag_available=True)
    return {
        "generation_id": report.generation_id,
        "ontology_fingerprint": report.ontology_fingerprint,
        "reused": report.reused,
        "total_terms": report.total_terms,
        "class_count": report.class_count,
        "property_count": report.property_count,
        "vector_search": report.vector_search,
        "elapsed_ms": elapsed_ms,
        "embedding_config": emb_cfg,
        "ontology_index": status,
    }, meta


def _fallback_tbox_search(
    ontology: Ontology,
    query: str,
    *,
    top_k: int,
    kind: str | None,
    branch: str | None,
) -> list[dict[str, Any]]:
    """Instant zero-index lexical search over TBoxIndex when OntologyHybridIndex isn't built yet."""
    tbox = ontology.tbox
    q = query.strip().casefold()
    tokens = [tok for tok in re.split(r"\W+", q) if tok]
    branch_allowed: frozenset[str] | None = None
    if branch:
        resolved = (
            branch
            if branch in tbox.active_classes
            else tbox.external_id_to_class_id.get(branch)
            or tbox.external_id_to_class_id.get(branch.casefold())
        )
        if resolved:
            branch_allowed = tbox.subclasses_of(resolved)

    scored: list[tuple[float, dict[str, Any]]] = []
    if kind in (None, "ontology_class"):
        for cid, cls in tbox.active_classes.items():
            if branch_allowed is not None and cid not in branch_allowed:
                continue
            name_low = cls.name.casefold()
            ext_low = (cls.external_id or "").casefold()
            syns = [s.text for s in cls.scoped_synonyms] + list(cls.aliases)
            syn_lows = [s.casefold() for s in syns]
            score = 0.0
            if q == name_low or (ext_low and q == ext_low) or q == cid.casefold():
                score = 100.0
            elif any(q == s for s in syn_lows):
                score = 90.0
            elif q in name_low:
                score = 60.0 + (len(q) / max(len(name_low), 1)) * 10.0
            else:
                hay = f"{name_low} {' '.join(syn_lows)} {cls.definition.casefold()}"
                hits = sum(1 for tok in tokens if tok in hay)
                if hits:
                    score = hits * 10.0 + (5.0 if all(tok in hay for tok in tokens) else 0.0)
            if score > 0:
                scored.append(
                    (
                        score,
                        {
                            "term_id": cid,
                            "term_kind": "ontology_class",
                            "name": cls.name,
                            "external_id": cls.external_id,
                            "definition": cls.definition,
                            "score": round(score / 100.0, 4),
                            "lexical_rank": None,
                            "vector_rank": None,
                            "parents": list(cls.parent_ids),
                            "namespace": cls.namespace,
                            "subsets": list(cls.subsets),
                            "status": cls.status.value,
                            "synonyms": syns[:8],
                            "relations": [
                                [r.predicate_id, r.target_class_id] for r in cls.relations
                            ],
                        },
                    )
                )

    if kind in (None, "ontology_property"):
        for pid, prop in tbox.active_properties.items():
            name_low = prop.name.casefold()
            score = 0.0
            if q == name_low or q == pid.casefold():
                score = 100.0
            elif q in name_low or any(tok in name_low for tok in tokens):
                score = 40.0
            if score > 0:
                scored.append(
                    (
                        score,
                        {
                            "term_id": pid,
                            "term_kind": "ontology_property",
                            "name": prop.name,
                            "external_id": None,
                            "definition": prop.definition,
                            "score": round(score / 100.0, 4),
                            "lexical_rank": None,
                            "vector_rank": None,
                            "parents": list(prop.parent_ids),
                            "namespace": None,
                            "subsets": [],
                            "status": prop.status.value,
                            "synonyms": list(prop.aliases),
                            "relations": [],
                        },
                    )
                )

    scored.sort(key=lambda item: (-item[0], item[1]["name"].lower()))
    out = [item for _, item in scored[:top_k]]
    for rank, row in enumerate(out, 1):
        row["lexical_rank"] = rank
    return out


def _serialize_slice(ont_slice: OntologySlice) -> dict[str, Any]:
    return {
        "slice_fingerprint": ont_slice.slice_fingerprint,
        "parent_schema_fingerprint": ont_slice.parent_schema_fingerprint,
        "class_count": len(ont_slice.vocabulary.classes),
        "predicate_count": len(ont_slice.vocabulary.properties),
        "classes": [
            {
                "class_id": c.class_id,
                "external_id": c.external_id,
                "name": c.name,
                "definition": c.definition[:160],
            }
            for c in ont_slice.vocabulary.classes
        ],
        "predicates": [
            {
                "property_id": p.property_id,
                "name": p.name,
            }
            for p in ont_slice.vocabulary.properties
        ],
    }


def search_ontology_terms(
    w: Workbench,
    kb_dir: Path,
    meta: Mapping[str, Any],
    *,
    rag_available: bool,
    query: str,
    mode: SearchMode = "hybrid",
    top_k: int = 12,
    kind: str | None = None,
    branch: str | None = None,
    preview_slice: bool = False,
    max_classes: int = 18,
    max_predicates: int = 6,
    consent: bool = False,
) -> dict[str, Any]:
    """Search the active ontology via OntologyHybridIndex (or lexical fallback if unindexed)."""
    ontology = load_active_ontology(w.root, meta)
    if ontology is None:
        raise ValueError("No active ontology loaded")

    t0 = time.perf_counter()
    norm_kind = kind if kind in ("ontology_class", "ontology_property") else None
    tbox_dir = kb_dir / "ontology_index"
    has_index = (
        rag_available
        and OntologyHybridIndex.open_current(tbox_dir, ontology, embeddings=None) is not None
    )

    if has_index:
        emb_cfg = (
            meta.get("embedding_config")
            if isinstance(meta.get("embedding_config"), Mapping)
            else {}
        )
        need_embedder = mode in ("hybrid", "vector")
        embedder = None
        if need_embedder:
            embedder, _ = resolve_embeddings(
                w,
                meta,
                rag_available=True,
                provider_id=emb_cfg.get("provider_id"),
                dimension=emb_cfg.get("dimension"),
                consent=consent or bool(emb_cfg.get("consented")),
            )
        with KnowledgeBase.open(kb_dir, ontology=ontology, embeddings=embedder) as kb:
            service = kb.search_service()
            hits, ont_slice, receipt = service.search_ontology(
                query,
                top_k=top_k,
                mode=mode,
                kind=norm_kind,  # type: ignore[arg-type]
                branch=branch or None,
                expand_hops=1 if preview_slice else 0,
                max_classes=max_classes,
                max_predicates=max_predicates,
            )
        return {
            "query": query,
            "mode": mode,
            "indexed": True,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "receipt_fingerprint": receipt.fingerprint,
            "hits": [h.to_dict() for h in hits],
            "slice": _serialize_slice(ont_slice) if ont_slice is not None else None,
        }

    # Unindexed fallback: fast in-memory TBox lexical search + deterministic slice preview
    hits_raw = _fallback_tbox_search(ontology, query, top_k=top_k, kind=norm_kind, branch=branch)
    slice_payload = None
    if preview_slice and hits_raw:
        tbox = ontology.tbox
        kept: list[str] = []
        seen: set[str] = set()
        for h in hits_raw:
            if h["term_kind"] != "ontology_class":
                continue
            cid = str(h["term_id"])
            if cid not in seen and len(kept) < max_classes:
                seen.add(cid)
                kept.append(cid)
            for anc in sorted(tbox.ancestors_of(cid)):
                if anc not in seen and len(kept) < max_classes:
                    seen.add(anc)
                    kept.append(anc)
            if len(kept) >= max_classes:
                break
        if kept:
            ont_slice = slice_release(
                ontology._release,
                ontology.schema,
                class_ids=kept,
                include_ancestors=False,
                include_domain_range_classes=False,
            )
            slice_payload = _serialize_slice(ont_slice)
    return {
        "query": query,
        "mode": "lexical-fallback",
        "indexed": False,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "receipt_fingerprint": None,
        "hits": hits_raw,
        "slice": slice_payload,
    }


def get_ontology_term_card(
    ws_root: Path,
    meta: Mapping[str, Any],
    term_id: str,
    *,
    max_children: int = 24,
) -> dict[str, Any]:
    """Return a rich OntologyTermCard for one class or property (works indexed or unindexed)."""
    ontology = load_active_ontology(ws_root, meta)
    if ontology is None:
        raise Missing(f"No active ontology loaded for term {term_id!r}")
    tbox = ontology.tbox
    raw = term_id.strip()
    resolved = (
        raw
        if raw in tbox.active_classes or raw in tbox.active_properties
        else tbox.external_id_to_class_id.get(raw)
        or tbox.external_id_to_class_id.get(raw.casefold())
        or tbox.native_label_to_id.get(raw)
        or tbox.native_predicate_to_id.get(raw)
    )
    if resolved is None:
        raise Missing(f"Unknown ontology term: {term_id!r}")

    if resolved in tbox.active_classes:
        cls = tbox.active_classes[resolved]
        parents = [
            {
                "id": pid,
                "name": tbox.active_classes[pid].name,
                "external_id": tbox.active_classes[pid].external_id,
            }
            for pid in cls.parent_ids
            if pid in tbox.active_classes
        ]
        direct_children = sorted(
            (child for child in tbox.active_classes.values() if resolved in child.parent_ids),
            key=lambda c: c.name.lower(),
        )
        children = [
            {"id": c.class_id, "name": c.name, "external_id": c.external_id}
            for c in direct_children[:max_children]
        ]
        relations_out = [
            {
                "predicate": tbox.active_properties[r.predicate_id].name
                if r.predicate_id in tbox.active_properties
                else r.predicate_id,
                "target_id": r.target_class_id,
                "target_name": tbox.active_classes[r.target_class_id].name
                if r.target_class_id in tbox.active_classes
                else r.target_class_id,
            }
            for r in cls.relations
        ]
        syns = list(dict.fromkeys([*cls.aliases, *(s.text for s in cls.scoped_synonyms)]))
        return {
            "term_id": cls.class_id,
            "term_kind": "ontology_class",
            "name": cls.name,
            "external_id": cls.external_id,
            "definition": cls.definition,
            "status": cls.status.value,
            "namespace": cls.namespace,
            "subsets": list(cls.subsets),
            "synonyms": syns[:16],
            "parents": parents,
            "children": children,
            "total_children": len(direct_children),
            "descendant_count": max(0, len(tbox.subclasses_of(resolved)) - 1),
            "relations_out": relations_out[:20],
            "domains": [],
            "ranges": [],
        }

    prop = tbox.active_properties[resolved]
    return {
        "term_id": prop.property_id,
        "term_kind": "ontology_property",
        "name": prop.name,
        "external_id": None,
        "definition": prop.definition,
        "status": prop.status.value,
        "namespace": None,
        "subsets": [],
        "synonyms": list(prop.aliases),
        "parents": [
            {"id": pid, "name": tbox.active_properties[pid].name, "external_id": None}
            for pid in prop.parent_ids
            if pid in tbox.active_properties
        ],
        "children": [],
        "total_children": 0,
        "descendant_count": 0,
        "relations_out": [],
        "domains": [
            {
                "id": cid,
                "name": tbox.active_classes[cid].name,
                "external_id": tbox.active_classes[cid].external_id,
            }
            for cid in prop.domains
            if cid in tbox.active_classes
        ],
        "ranges": [
            {
                "id": cid,
                "name": tbox.active_classes[cid].name,
                "external_id": tbox.active_classes[cid].external_id,
            }
            for cid in prop.ranges
            if cid in tbox.active_classes
        ],
    }


def build_agentic_loop_extractor(
    w: Workbench,
    kb: KnowledgeBase,
    ontology: Ontology,
    *,
    provider_id: str,
    consent: bool,
    ontology_mode: SearchMode = "hybrid",
    graph_mode: SearchMode = "hybrid",
    slice_max_classes: int = 18,
    slice_max_predicates: int = 6,
    max_tool_steps: int = 8,
    max_repairs: int = 2,
) -> tuple[AgenticLoopExtractor, HybridOntologySelector | None]:
    """Construct a bounded 4-node LangChain AgenticLoopExtractor bound to ``kb.search_service()``."""
    if not consent:
        raise ValueError("Confirm consent before sending passages to an external LLM provider")
    settings = models.get(w)
    prepared = models.prepare_chat_provider(w, settings, provider_id=provider_id)
    _profile, provider, chat_config, _descriptor = models.resolve_prepared_chat(prepared)
    chat_model = provider.build_chat_model(chat_config)

    selector: HybridOntologySelector | None = None
    tbox_idx = kb.ontology_index()
    if tbox_idx is None and kb._embeddings is not None:
        kb.sync_ontology_index()
        tbox_idx = kb.ontology_index()

    service = kb.search_service()
    if tbox_idx is not None:
        selector = HybridOntologySelector(
            service,
            top_k=min(12, slice_max_classes),
            max_classes=slice_max_classes,
            max_predicates=slice_max_predicates,
            hops=1,
            mode=ontology_mode,
        )

    cache = AgentCache(w.root / "simple-agent-cache.json")
    limits = AgenticLoopLimits(
        max_tool_steps=max_tool_steps,
        max_repairs=max_repairs,
        max_tool_output_chars=4000,
    )
    extractor = AgenticLoopExtractor(
        chat_model,
        ontology,
        search_service=service,
        ontology_selector=selector,
        limits=limits,
        ontology_mode=ontology_mode,
        graph_mode=graph_mode,
        cache=cache,
    )
    return extractor, selector


def serialize_agent_report(extractor: Any) -> dict[str, Any] | None:
    """Extract a JSON-safe summary of ``AgenticLoopExtractor.last_report`` when present."""
    report = getattr(extractor, "last_report", None)
    if report is None or not hasattr(report, "tool_trace"):
        return None
    if report.attempts == 0 and not report.cached:
        return None
    return {
        "cached": report.cached,
        "attempts": report.attempts,
        "repairs": report.repairs,
        "tool_steps": report.tool_steps,
        "abstained": report.abstained,
        "reason": report.reason,
        "prompt_chars": report.prompt_chars,
        "exposure_fingerprint": report.exposure_fingerprint,
        "tbox_exposed_count": len(report.tbox_exposed_ids),
        "abox_exposed_count": len(report.abox_exposed_ids),
        "tool_trace": list(report.tool_trace),
        "diagnostics": list(report.diagnostics),
        "link_suggestions": [
            {
                "mention_key": s.mention_key,
                "mention_name": s.mention_name,
                "mention_class": s.mention_class,
                "status": s.status,
                "candidates": [
                    {
                        "entity_id": c.entity_id,
                        "name": c.name,
                        "class_id": c.class_id,
                        "score": c.score,
                    }
                    for c in s.candidates
                ],
            }
            for s in report.link_suggestions
        ],
    }


_PO_OFFLINE_TERMS: tuple[tuple[str, str], ...] = (
    ("shoot apical meristem", "onto:po_0020148"),
    ("root apical meristem", "onto:po_0020147"),
    ("floral meristem", "onto:po_0000229"),
    ("flower meristem", "onto:po_0000229"),
    ("palisade mesophyll", "onto:po_0005648"),
    ("stomatal complex", "onto:po_0002000"),
    ("vascular leaf", "onto:po_0009025"),
    ("vascular cambium", "onto:po_0005598"),
    ("petal", "onto:po_0009032"),
    ("sepal", "onto:po_0009031"),
    ("stamen", "onto:po_0009029"),
    ("gynoecium", "onto:po_0009062"),
    ("xylem", "onto:po_0005352"),
    ("phloem", "onto:po_0005417"),
    ("meristem", "onto:po_0009013"),
)


def extract_plant_ontology_offline(
    text: str, ontology: Ontology
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Deterministic zero-model offline extractor for Plant Ontology sample passages."""
    tbox = ontology.tbox
    if (
        "onto:po_0009013" not in tbox.active_classes
        and "onto:po_0009032" not in tbox.active_classes
    ):
        return [], []
    entities: dict[str, dict[str, str]] = {}
    used_spans: list[tuple[int, int]] = []
    lower = text.casefold()
    for phrase, cid in _PO_OFFLINE_TERMS:
        if cid not in tbox.active_classes:
            continue
        pattern = re.compile(rf"\b{re.escape(phrase)}\b", re.IGNORECASE)
        for match in pattern.finditer(text):
            lo, hi = match.span()
            if any(not (hi <= u0 or lo >= u1) for u0, u1 in used_spans):
                continue
            used_spans.append((lo, hi))
            verbatim = text[lo:hi]
            canonical_key = phrase.lower()
            if canonical_key not in entities:
                entities[canonical_key] = {"name": verbatim, "class_id": cid, "quote": verbatim}
            break

    relations: list[dict[str, str]] = []
    has_dev = "onto:develops_from" in tbox.active_object_properties
    has_part = "onto:part_of" in tbox.active_object_properties

    if has_dev and "petal" in entities and "floral meristem" in entities:
        m = re.search(r"[^.\n]*petal[^.\n]*develops from[^.\n]*floral meristem[^.\n]*", text, re.I)
        if m:
            relations.append(
                {
                    "subject": entities["petal"]["name"],
                    "predicate_id": "onto:develops_from",
                    "object": entities["floral meristem"]["name"],
                    "quote": m.group(0).strip(),
                }
            )
    if has_dev and "floral meristem" in entities and "shoot apical meristem" in entities:
        m = re.search(r"[^.\n]*shoot apical meristem[^.\n]*floral meristem[^.\n]*", text, re.I)
        if m:
            relations.append(
                {
                    "subject": entities["floral meristem"]["name"],
                    "predicate_id": "onto:develops_from",
                    "object": entities["shoot apical meristem"]["name"],
                    "quote": m.group(0).strip(),
                }
            )
    if has_part and "palisade mesophyll" in entities and "vascular leaf" in entities:
        m = re.search(r"[^.\n]*vascular leaf[^.\n]*palisade mesophyll[^.\n]*", text, re.I)
        if m:
            relations.append(
                {
                    "subject": entities["palisade mesophyll"]["name"],
                    "predicate_id": "onto:part_of",
                    "object": entities["vascular leaf"]["name"],
                    "quote": m.group(0).strip(),
                }
            )
    del lower
    return list(entities.values()), relations
