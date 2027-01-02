"""Local LanceDB sidecar for one trusted, pre-scoped corpus generation."""

from __future__ import annotations

import json
import math
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import TYPE_CHECKING, Any, Literal, Self

from pydantic import Field

from ..core.contracts import ArtifactSpec, ContractModel, canonical_json
from ..core.logging import get_logger, log_stage
from ..embeddings.hybrid import (
    EmbeddingModel,
    HybridIndex,
    IndexIdentity,
    IndexItem,
    IndexProfile,
    ItemKind,
    MetadataFilter,
    SearchHit,
    SearchMode,
    VectorSearch,
)
from ..retrieval.filters import (
    LIST_COLUMNS,
    SCALAR_COLUMNS,
    TBOX_LIST_COLUMNS,
    TBOX_SCALAR_COLUMNS,
    extract_tbox_typed_columns,
    extract_typed_columns,
)

if TYPE_CHECKING:
    import lancedb
    import pyarrow as pa
    from lancedb.query import LanceFtsQueryBuilder, LanceVectorQueryBuilder
    from lancedb.table import LanceTable

    from ..retrieval.graph_hybrid import GraphHybridIndexer, GraphTextProjection
    from .llm_providers.base import EmbeddingModelConfig, LLMProvider, ModelDescriptor

_MAX_ITEMS = 100_000
_MAX_PAYLOAD_BYTES = 256 * 1024 * 1024
_MAX_QUERY_BYTES = 16 * 1024
_MAX_CANDIDATES = 1000
_EMBED_BATCH_SIZE = 256
_WRITE_CHUNK_SIZE = 4096
_RRF_K = 60
_TABLE = "items"
_MANIFEST = "generation.json"
_READY_TAG = "synirmos-ready"
_ANN_INDEX = "synirmos_vector_ann"
_ITEM_FIELDS = ("item_id", "kind", "text", "embedding_text", "metadata")
_KIND_FILTERS = {
    kind: f"kind = '{kind}'"
    for kind in ("entity", "relation", "chunk", "ontology_class", "ontology_property")
}
_LOGGER = get_logger(__name__)
_OPEN_CACHE_MAX_ENTRIES = 16
_OPEN_CACHE_LOCK = threading.Lock()
_OPEN_CACHE: OrderedDict[
    tuple[str, IndexIdentity, IndexProfile | None, int], tuple[tuple, Any, int]
] = OrderedDict()
_LEG_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="synirmos-lance-leg")


def _dir_stat_entries(directory: Path, *, recurse_one: bool = False) -> tuple | None:
    try:
        entries: list[tuple] = []
        with os.scandir(directory) as it:
            for entry in it:
                st = entry.stat(follow_symlinks=False)
                if recurse_one and entry.is_dir(follow_symlinks=False):
                    sub = _dir_stat_entries(Path(entry.path), recurse_one=False)
                    if sub is None:
                        return None
                    entries.append((entry.name, st.st_ino, st.st_mtime_ns, sub))
                else:
                    entries.append((entry.name, st.st_ino, st.st_mtime_ns, st.st_size))
        entries.sort()
        return tuple(entries)
    except OSError:
        return None


def _generation_stamp(path: Path) -> tuple | None:
    """Fail-closed fingerprint of sealed generation metadata and table state."""
    table_dir = path / f"{_TABLE}.lance"
    try:
        manifest_bytes = (path / _MANIFEST).read_bytes()
        ready_bytes = (table_dir / "_refs" / "tags" / f"{_READY_TAG}.json").read_bytes()
    except OSError:
        return None
    versions = _dir_stat_entries(table_dir / "_versions")
    if versions is None:
        return None
    indices_dir = table_dir / "_indices"
    indices = _dir_stat_entries(indices_dir, recurse_one=True) if indices_dir.is_dir() else ()
    if indices is None:
        return None
    return (manifest_bytes, ready_bytes, versions, indices)


def default_ann_nprobes(row_count: int) -> int:
    """Choose IVF_FLAT probe count balancing ~1.4ms latency with >=0.97 Recall@10."""
    num_partitions = max(2, math.isqrt(max(2, row_count)))
    return min(num_partitions, max(4, math.ceil(num_partitions / 10)))


class LanceDBGeneration(ContractModel):
    """Serializable Lance manifest: recipe, scope/projection identity, native version."""

    schema_version: Literal[4] = 4
    identity: IndexIdentity
    table_version: int = Field(strict=True, gt=0)
    profile: IndexProfile = "abox"

    @property
    def generation_id(self) -> str:
        return self.identity.generation_id


def _dependencies() -> tuple[lancedb, pa]:
    try:
        import lancedb
        import pyarrow as pa
    except ImportError as exc:
        raise ImportError("LanceDB is optional; install synirmos[rag]") from exc
    return lancedb, pa


def _schema(pa: pa, dimension: int, *, profile: IndexProfile = "abox") -> pa.Schema:
    if profile == "tbox":
        return pa.schema(
            [
                ("ordinal", pa.int64()),
                *((name, pa.string()) for name in _ITEM_FIELDS),
                *((col, pa.string()) for col in TBOX_SCALAR_COLUMNS.values()),
                *((col, pa.list_(pa.string())) for col in TBOX_LIST_COLUMNS.values()),
                ("vector", pa.list_(pa.float32(), dimension)),
            ]
        )
    return pa.schema(
        [
            ("ordinal", pa.int64()),
            *((name, pa.string()) for name in _ITEM_FIELDS),
            *((col, pa.string()) for col in SCALAR_COLUMNS.values()),
            *((col, pa.list_(pa.string())) for col in LIST_COLUMNS.values()),
            ("is_positive", pa.bool_()),
            ("vector", pa.list_(pa.float32(), dimension)),
        ]
    )


def _normalized(vector: Sequence[float], dimension: int) -> list[float]:
    if len(vector) != dimension:
        raise ValueError(f"embedding dimension mismatch: got {len(vector)}, expected {dimension}")
    norm = math.hypot(*vector)
    if not math.isfinite(norm) or norm == 0:
        raise ValueError("embedding must have a finite, nonzero norm")
    return [value / norm for value in vector]


def _project(
    items: Sequence[IndexItem],
    dimension: int,
    *,
    profile: IndexProfile = "abox",
    max_items: int = _MAX_ITEMS,
    max_payload_bytes: int = _MAX_PAYLOAD_BYTES,
) -> list[dict]:
    if len(items) > max_items:
        raise ValueError(f"index accepts at most {max_items} items")
    rows, seen, size = [], set(), 0
    for ordinal, item in enumerate(items):
        if item.item_id in seen:
            raise ValueError(f"duplicate index item ID: {item.item_id!r}")
        seen.add(item.item_id)
        metadata = canonical_json(item.metadata)
        size += (
            8
            + 4 * dimension
            + sum(
                len(value.encode("utf-8"))
                for value in (
                    item.item_id,
                    item.kind,
                    item.text,
                    item.embedding_text or "",
                    metadata,
                )
            )
        )
        if size > max_payload_bytes:
            raise ValueError("index logical payload exceeds the byte limit")
        base_row: dict[str, Any] = dict(
            ordinal=ordinal,
            item_id=item.item_id,
            kind=item.kind,
            text=item.text,
            embedding_text=item.embedding_text,
            metadata=metadata,
        )
        if profile == "tbox":
            base_row.update(extract_tbox_typed_columns(item.metadata))
        else:
            base_row["is_positive"] = (
                item.metadata.get("polarity", "positive") == "positive"
                and item.metadata.get("epistemic_world", "world") == "world"
                and item.metadata.get("holder_agent_id") is None
            )
            base_row.update(extract_typed_columns(item.metadata))
        rows.append(base_row)
    return rows


def _write_vectors(
    table: LanceTable,
    rows: list[dict],
    embedder: EmbeddingModel,
    dim: int,
    *,
    schema: pa.Schema,
    pa_mod: pa,
    precomputed_vectors: dict[str, Sequence[float]] | None = None,
    on_embed_progress: Callable[[int, int], None] | None = None,
) -> tuple[int, int]:
    """Write rows reusing matching precomputed vectors; embed only missing items.

    Returns ``(reused_count, embedded_count)``.
    """
    cache = precomputed_vectors or {}
    reused_rows: list[dict] = []
    missing_rows: list[dict] = []
    for row in rows:
        cached = cache.get(row["item_id"])
        if cached is not None:
            reused_rows.append(dict(row, vector=_normalized(cached, dim)))
        else:
            missing_rows.append(row)
    for offset in range(0, len(reused_rows), _WRITE_CHUNK_SIZE):
        chunk = reused_rows[offset : offset + _WRITE_CHUNK_SIZE]
        table.add(pa_mod.Table.from_pylist(chunk, schema=schema))
    total_rows = len(rows)
    completed = len(reused_rows)
    if on_embed_progress is not None and total_rows:
        on_embed_progress(completed, total_rows)
    pending_add: list[dict] = []
    for offset in range(0, len(missing_rows), _EMBED_BATCH_SIZE):
        batch = missing_rows[offset : offset + _EMBED_BATCH_SIZE]
        vectors = embedder.embed_documents([row["embedding_text"] or row["text"] for row in batch])
        if len(vectors) != len(batch):
            raise ValueError("embedding provider returned the wrong number of document vectors")
        pending_add.extend(
            dict(row, vector=_normalized(vec, dim)) for row, vec in zip(batch, vectors, strict=True)
        )
        completed += len(batch)
        if on_embed_progress is not None:
            on_embed_progress(completed, total_rows)
        if len(pending_add) >= _WRITE_CHUNK_SIZE:
            table.add(pa_mod.Table.from_pylist(pending_add, schema=schema))
            pending_add.clear()
    if pending_add:
        table.add(pa_mod.Table.from_pylist(pending_add, schema=schema))
    return len(reused_rows), len(missing_rows)


def _item(row: dict) -> IndexItem:
    return IndexItem(
        item_id=row["item_id"],
        kind=row["kind"],
        text=row["text"],
        embedding_text=row["embedding_text"],
        metadata=json.loads(row["metadata"]),
    )


def _fuse(lexical: list[dict], vector: list[dict], top_k: int) -> tuple[SearchHit, ...]:
    rows = {row["item_id"]: row for row in lexical + vector}
    lex_ranks = {row["item_id"]: rank for rank, row in enumerate(lexical, 1)}
    vec_ranks = {row["item_id"]: rank for rank, row in enumerate(vector, 1)}

    def score(key: str) -> float:
        return sum(1 / (_RRF_K + rank) for rank in (lex_ranks.get(key), vec_ranks.get(key)) if rank)

    keys = sorted(rows, key=lambda key: (-score(key), key))[:top_k]
    return tuple(
        SearchHit(_item(rows[key]), score(key), lex_ranks.get(key), vec_ranks.get(key))
        for key in keys
    )


class LanceDBHybridIndex(HybridIndex):
    """Search a sealed Lance version (BM25, exact or IVF cosine, or rank fusion)."""

    def __init__(
        self, table: LanceTable, identity: IndexIdentity, embedder: EmbeddingModel, count: int
    ) -> None:
        self._table = table
        self._identity = identity
        self._embedder = embedder
        self._count = count
        self._last_query_embedding: tuple[str, list[float]] | None = None
        self.last_prefilter_scans: int = 0

    @classmethod
    def create_indexer(
        cls,
        provider: LLMProvider[Any],
        embedding_config: EmbeddingModelConfig | str,
        *,
        dimension: int | None = None,
        model_revision: str | None = None,
        descriptor: ModelDescriptor | None = None,
        resolve_revision: bool = False,
        projection: ArtifactSpec | None = None,
        text_projection: GraphTextProjection | None = None,
        vector_search: VectorSearch = "exact",
    ) -> GraphHybridIndexer:
        """Create a provider-agnostic :class:`GraphHybridIndexer` backed by LanceDB.

        Decouples LanceDB hybrid indexing from any specific embedding SDK by
        building both the serializable :class:`IndexerConfig` and the runtime
        :class:`EmbeddingModel` through the supplied :class:`LLMProvider`.

        Args:
            provider: Configured :class:`LLMProvider` instance (for example,
                ``OllamaProvider`` or ``OpenAIProvider``).
            embedding_config: Validated :class:`EmbeddingModelConfig` or model
                identifier string.
            dimension: Explicit output vector dimension. Optional when
                ``embedding_config`` already specifies ``dimensions``; when both
                are supplied they must match.
            model_revision: Optional explicit model revision identifier stored
                in :class:`IndexerConfig`.
            descriptor: Optional :class:`ModelDescriptor` previously returned by
                ``provider.resolve_model(...)``. Mutually exclusive with
                ``resolve_revision=True``.
            resolve_revision: When ``True``, explicitly calls
                ``provider.resolve_model(..., require_capability="embedding")``
                to observe the model's canonical name and revision before
                building the indexer.
            projection: Optional versioned graph-to-index projection spec.
                Defaults to :data:`~synirmos.retrieval.graph_hybrid.DEFAULT_PROJECTION`.
            text_projection: Optional custom text projection callable paired
                with a non-default ``projection``.
            vector_search: Vector search mode (``"exact"`` or ``"ann"``).

        Returns:
            A configured :class:`~synirmos.retrieval.graph_hybrid.GraphHybridIndexer`
            using this LanceDB index class and the provider's embedding model.

        Raises:
            ProviderConfigurationError: If ``descriptor`` and
                ``resolve_revision=True`` are both provided, dimensions are
                missing or inconsistent, or the provider does not support
                embeddings.
            ProviderDependencyError: If the provider's optional LangChain
                package is not installed.
        """
        from ..retrieval.graph_hybrid import DEFAULT_PROJECTION, GraphHybridIndexer
        from .llm_providers.base import EmbeddingModelConfig, ProviderConfigurationError

        if descriptor is not None and resolve_revision:
            raise ProviderConfigurationError(
                "Pass either descriptor or resolve_revision=True, not both"
            )
        if isinstance(embedding_config, str):
            try:
                normalized = EmbeddingModelConfig(model=embedding_config, dimensions=dimension)
            except ValueError as exc:
                raise ProviderConfigurationError(str(exc)) from exc
        elif isinstance(embedding_config, EmbeddingModelConfig):
            normalized = embedding_config
        else:
            raise ProviderConfigurationError(
                f"Expected EmbeddingModelConfig or str, got {type(embedding_config).__name__}"
            )

        active_descriptor = (
            provider.resolve_model(normalized.model, require_capability="embedding")
            if resolve_revision
            else descriptor
        )
        if active_descriptor is not None:
            if active_descriptor.provider != provider.name:
                raise ProviderConfigurationError(
                    f"ModelDescriptor belongs to provider {active_descriptor.provider!r}, "
                    f"expected {provider.name!r}"
                )
            normalized = normalized.model_copy(update={"model": active_descriptor.name})

        effective_projection = DEFAULT_PROJECTION if projection is None else projection
        config = provider.build_indexer_config(
            normalized,
            dimension=dimension,
            model_revision=model_revision,
            descriptor=active_descriptor,
            projection=effective_projection,
            vector_search=vector_search,
        )
        embedder = provider.build_embedding_model(normalized)
        return GraphHybridIndexer(
            config=config,
            backend=cls,
            embedder=embedder,
            text_projection=text_projection,
        )

    @classmethod
    def build(
        cls,
        path: Path,
        identity: IndexIdentity,
        items: Sequence[IndexItem],
        embedder: EmbeddingModel,
        *,
        precomputed_vectors: dict[str, Sequence[float]] | None = None,
        profile: IndexProfile = "abox",
        max_items: int | None = None,
        max_payload_bytes: int | None = None,
        on_stage: Callable[[str, int, int | None, str], None] | None = None,
    ) -> Self:
        lancedb, pa = _dependencies()
        path = path.absolute()
        if os.path.lexists(path):
            raise FileExistsError(f"index path already exists: {path}")
        effective_max_items = _MAX_ITEMS if max_items is None else max_items
        effective_max_bytes = _MAX_PAYLOAD_BYTES if max_payload_bytes is None else max_payload_bytes
        rows = _project(
            items,
            identity.dimension,
            profile=profile,
            max_items=effective_max_items,
            max_payload_bytes=effective_max_bytes,
        )
        if identity.vector_search == "ann" and len(rows) < 2:
            raise ValueError(
                "ANN requires at least two items; explicitly select exact search instead"
            )
        started = perf_counter()
        with log_stage(
            "indexing.lancedb",
            vector_search=identity.vector_search,
            items=len(rows),
            profile=profile,
        ):
            _LOGGER.info(
                "Building LanceDB hybrid index: profile=%s items=%d dim=%d vector_search=%s",
                profile,
                len(rows),
                identity.dimension,
                identity.vector_search,
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=path.parent, prefix=".synirmos-rag-") as temporary:
                staged = Path(temporary) / "generation"
                schema = _schema(pa, identity.dimension, profile=profile)
                table = lancedb.connect(staged).create_table(_TABLE, schema=schema)
                _write_vectors(
                    table,
                    rows,
                    embedder,
                    identity.dimension,
                    schema=schema,
                    pa_mod=pa,
                    precomputed_vectors=precomputed_vectors,
                    on_embed_progress=(
                        (
                            lambda done, total: on_stage(
                                "embedding",
                                done,
                                total,
                                f"Embedded {done}/{total} index item(s)",
                            )
                        )
                        if on_stage is not None
                        else None
                    ),
                )
                if on_stage is not None:
                    on_stage(
                        "indexing",
                        len(rows),
                        len(rows),
                        f"Building search indexes for {len(rows)} item(s)",
                    )
                if rows:
                    table.create_fts_index("text", use_tantivy=False)
                    if profile == "abox":
                        table.create_scalar_index("col_source_id", index_type="BTREE")
                        table.create_scalar_index("col_target_id", index_type="BTREE")
                if identity.vector_search == "ann":
                    table.create_index(
                        metric="cosine",
                        index_type="IVF_FLAT",
                        name=_ANN_INDEX,
                        replace=False,
                        num_partitions=max(2, math.isqrt(len(rows))),
                    )
                manifest = LanceDBGeneration(
                    identity=identity,
                    table_version=table.version,
                    profile=profile,
                )
                table.tags.create(_READY_TAG, manifest.table_version)
                (staged / _MANIFEST).write_text(manifest.model_dump_json(), encoding="utf-8")
                cls.open(
                    staged,
                    identity,
                    embedder,
                    profile=profile,
                    max_items=effective_max_items,
                )  # verify readiness before publishing
                staged.rename(path)
            _LOGGER.info(
                "Built LanceDB hybrid index in %.1fms (table_version=%d)",
                (perf_counter() - started) * 1000.0,
                manifest.table_version,
            )
            cls.invalidate_cache(path)
            return cls.open(
                path,
                identity,
                embedder,
                profile=profile,
                max_items=effective_max_items,
            )

    @classmethod
    def invalidate_cache(cls, path: Path | None = None) -> None:
        """Drop cached read-only table handles (for one path or all paths)."""
        with _OPEN_CACHE_LOCK:
            if path is None:
                _OPEN_CACHE.clear()
                return
            prefix = str(path.absolute())
            for key in [k for k in _OPEN_CACHE if k[0] == prefix]:
                _OPEN_CACHE.pop(key, None)

    @classmethod
    def describe(cls, path: Path) -> LanceDBGeneration:
        """Read the sealed manifest without opening LanceDB or authorizing access."""
        return LanceDBGeneration.model_validate_json((path / _MANIFEST).read_bytes())

    @classmethod
    def open(
        cls,
        path: Path,
        identity: IndexIdentity,
        embedder: EmbeddingModel,
        *,
        profile: IndexProfile | None = None,
        max_items: int | None = None,
    ) -> Self:
        path = path.absolute()
        effective_max_items = _MAX_ITEMS if max_items is None else max_items
        cache_key = (str(path), identity, profile, effective_max_items)
        stamp = _generation_stamp(path)
        if stamp is not None:
            with _OPEN_CACHE_LOCK:
                cached = _OPEN_CACHE.get(cache_key)
                if cached is not None:
                    if cached[0] == stamp:
                        _OPEN_CACHE.move_to_end(cache_key)
                        return cls(cached[1], identity, embedder, cached[2])
                    _OPEN_CACHE.pop(cache_key, None)

        lancedb, pa = _dependencies()
        manifest = cls.describe(path)
        if manifest.identity != identity:
            raise ValueError("index identity mismatch; select or build the expected generation")
        if profile is not None and manifest.profile != profile:
            raise ValueError(
                f"index profile mismatch: expected {profile!r}, found {manifest.profile!r}"
            )
        effective_profile = manifest.profile
        table = lancedb.connect(path).open_table(_TABLE)
        if table.version != manifest.table_version or table.schema != _schema(
            pa, identity.dimension, profile=effective_profile
        ):
            raise ValueError("index table version or schema mismatch")
        if table.tags.list().get(_READY_TAG, {}).get("version") != manifest.table_version:
            raise ValueError(
                "index readiness tag does not match the sealed version; rebuild at a new path"
            )
        # Numeric checkout remains independent of subsequent edits to the tag.
        table.checkout(manifest.table_version)
        count = table.count_rows()
        if count > effective_max_items:
            raise ValueError("index exceeds the supported row limit")
        if count and not any(
            i.index_type == "FTS" and i.columns == ["text"] for i in table.list_indices()
        ):
            raise ValueError("index is missing its full-text index")
        if identity.vector_search == "ann":
            stats = table.index_stats(_ANN_INDEX)
            if not (
                any(i.name == _ANN_INDEX and i.columns == ["vector"] for i in table.list_indices())
                and stats
                and stats.index_type == "IVF_FLAT"
                and stats.distance_type == "cosine"
                and stats.num_indexed_rows == count
                and stats.num_unindexed_rows == 0
            ):
                raise ValueError("index is missing complete cosine ANN coverage")
        verified_stamp = _generation_stamp(path)
        if verified_stamp is not None:
            with _OPEN_CACHE_LOCK:
                _OPEN_CACHE[cache_key] = (verified_stamp, table, count)
                _OPEN_CACHE.move_to_end(cache_key)
                while len(_OPEN_CACHE) > _OPEN_CACHE_MAX_ENTRIES:
                    _OPEN_CACHE.popitem(last=False)
        return cls(table, identity, embedder, count)

    def lookup(self, item_id: str) -> IndexItem | None:
        if not self._count:
            return None
        escaped = item_id.replace("'", "''")
        matching = (
            self._table.search()
            .where(f"item_id = '{escaped}'")
            .select(list(_ITEM_FIELDS))
            .limit(1)
            .to_arrow()
            .to_pylist()
        )
        return _item(matching[0]) if matching else None

    def relation_metadata(self) -> tuple[dict, ...]:
        """Read relation pointers from the admitted sidecar, not the graph."""
        if not self._count:
            return ()
        rows = (
            self._table.search()
            .where(_KIND_FILTERS["relation"])
            .select(["metadata"])
            .limit(self._count)
            .to_list()
        )
        return tuple(json.loads(row["metadata"]) for row in rows)

    def relations_for_endpoints(
        self,
        endpoint_ids: Sequence[str],
        *,
        direction: Literal["out", "in"],
        predicates: Sequence[str] | None = None,
    ) -> tuple[dict, ...]:
        """Read positive world-state relation metadata ONLY for matching endpoints via SQL."""
        if not self._count or not endpoint_ids:
            return ()
        col = "col_source_id" if direction == "out" else "col_target_id"
        escaped_ids = ", ".join(
            "'" + eid.replace("'", "''") + "'" for eid in sorted(set(endpoint_ids))
        )
        clauses = [_KIND_FILTERS["relation"], "is_positive = true", f"{col} IN ({escaped_ids})"]
        if predicates is not None:
            pred_list = sorted(set(predicates))
            if not pred_list:
                return ()
            escaped_preds = ", ".join("'" + p.replace("'", "''") + "'" for p in pred_list)
            clauses.append(f"col_predicate IN ({escaped_preds})")
        where_sql = " AND ".join(clauses)
        rows = (
            self._table.search()
            .where(where_sql)
            .select(["metadata"])
            .limit(self._count)
            .to_arrow()
            .to_pylist()
        )
        return tuple(json.loads(row["metadata"]) for row in rows)

    def entity_metadata(self) -> tuple[dict, ...]:
        """Read projected entity metadata (including ReviewedSameAs pointers) from the sidecar."""
        if not self._count:
            return ()
        rows = (
            self._table.search()
            .where(_KIND_FILTERS["entity"])
            .select(["metadata"])
            .limit(self._count)
            .to_list()
        )
        return tuple(json.loads(row["metadata"]) for row in rows)

    def export_items_and_vectors(self) -> tuple[dict[str, IndexItem], dict[str, list[float]]]:
        """Export all projected IndexItems and normalized vectors from this sealed generation."""
        if not self._count:
            return {}, {}
        arrow_tbl = (
            self._table.search()
            .select(["item_id", "kind", "text", "embedding_text", "metadata", "vector"])
            .limit(self._count)
            .to_arrow()
        )
        item_ids = arrow_tbl.column("item_id").to_pylist()
        kinds = arrow_tbl.column("kind").to_pylist()
        texts = arrow_tbl.column("text").to_pylist()
        emb_texts = arrow_tbl.column("embedding_text").to_pylist()
        metas = arrow_tbl.column("metadata").to_pylist()
        vecs = arrow_tbl.column("vector").to_pylist()
        items: dict[str, IndexItem] = {}
        vectors: dict[str, list[float]] = {}
        for item_id, kind, text, emb_text, meta, vec in zip(
            item_ids, kinds, texts, emb_texts, metas, vecs, strict=True
        ):
            items[item_id] = IndexItem(
                item_id=item_id,
                kind=kind,
                text=text,
                embedding_text=emb_text,
                metadata=json.loads(meta),
            )
            vectors[item_id] = vec
        return items, vectors

    def export_vectors(self) -> tuple[dict[str, tuple[str, list[float]]], dict[str, str]]:
        """Read existing item text/metadata hashes and vectors from this sealed generation.

        Returns ``(vectors_by_item, item_hashes)`` where ``vectors_by_item`` maps
        ``item_id -> (effective_embed_text, vector)`` and ``item_hashes`` maps
        ``item_id -> raw metadata JSON`` for exact change classification.
        """
        if not self._count:
            return {}, {}
        arrow_tbl = (
            self._table.search()
            .select(["item_id", "text", "embedding_text", "metadata", "vector"])
            .limit(self._count)
            .to_arrow()
        )
        item_ids = arrow_tbl.column("item_id").to_pylist()
        texts = arrow_tbl.column("text").to_pylist()
        emb_texts = arrow_tbl.column("embedding_text").to_pylist()
        metas = arrow_tbl.column("metadata").to_pylist()
        vecs = arrow_tbl.column("vector").to_pylist()
        vectors: dict[str, tuple[str, list[float]]] = {}
        meta_by_id: dict[str, str] = {}
        for item_id, text, emb_text, meta, vec in zip(
            item_ids, texts, emb_texts, metas, vecs, strict=True
        ):
            vectors[item_id] = (emb_text or text, vec)
            meta_by_id[item_id] = meta
        return vectors, meta_by_id

    def _prefilter(
        self,
        kind: ItemKind | None,
        metadata_filter: MetadataFilter | None,
        sql_filter: str | None = None,
    ) -> str | None:
        self.last_prefilter_scans = 0
        sql_parts = [
            part for part in (_KIND_FILTERS[kind] if kind is not None else None, sql_filter) if part
        ]
        base_sql = " AND ".join(f"({p})" for p in sql_parts) if sql_parts else None
        if metadata_filter is None:
            return base_sql
        scan = self._table.search().select(["ordinal", "metadata"]).limit(self._count)
        if base_sql:
            scan = scan.where(base_sql)
        rows = scan.to_list()
        self.last_prefilter_scans = len(rows)
        ordinals = [
            str(int(row["ordinal"])) for row in rows if metadata_filter(json.loads(row["metadata"]))
        ]
        # Only backend ordinals are interpolated, never metadata or caller expressions.
        return "ordinal IN (" + ",".join(ordinals) + ")" if ordinals else "FALSE"

    @staticmethod
    def _rank(
        query: LanceFtsQueryBuilder | LanceVectorQueryBuilder,
        prefilter: str | None,
        limit: int,
        score_column: str,
    ) -> list[dict]:
        if prefilter is not None:
            query = query.where(prefilter, prefilter=True)
        return query.select([*_ITEM_FIELDS, score_column]).limit(limit).to_list()

    def search(
        self,
        text: str,
        *,
        top_k: int = 10,
        mode: SearchMode = "hybrid",
        kind: ItemKind | None = None,
        metadata_filter: MetadataFilter | None = None,
        sql_filter: str | None = None,
        candidate_k: int | None = None,
        nprobes: int | None = None,
        query_vector: Sequence[float] | None = None,
    ) -> tuple[SearchHit, ...]:
        from lancedb.query import MatchQuery

        if mode not in ("lexical", "vector", "hybrid") or (
            kind is not None and kind not in _KIND_FILTERS
        ):
            raise ValueError("unsupported search mode or item kind")
        if type(top_k) is not int or not 1 <= top_k <= _MAX_CANDIDATES:
            raise ValueError("top_k is outside the supported range")
        limit = top_k if mode != "hybrid" else min(4 * top_k, _MAX_CANDIDATES)
        if candidate_k is not None:
            if (
                mode != "hybrid"
                or type(candidate_k) is not int
                or not top_k <= candidate_k <= _MAX_CANDIDATES
            ):
                raise ValueError(
                    "candidate_k must be at least top_k and within the hybrid candidate limit"
                )
            limit = candidate_k
        if not text.strip() or len(text.encode("utf-8")) > _MAX_QUERY_BYTES:
            raise ValueError("query must be nonblank and within the byte limit")
        if not self._count:
            return ()
        prefilter = self._prefilter(kind, metadata_filter, sql_filter)
        if prefilter == "FALSE":
            return ()

        started = perf_counter()
        with log_stage("indexing.lancedb.search", mode=mode, kind=kind or "all"):
            lexical, vector = [], []
            vector_query = None
            if mode != "lexical":
                if query_vector is not None:
                    embedding = _normalized(query_vector, self._identity.dimension)
                elif (
                    self._last_query_embedding is not None and self._last_query_embedding[0] == text
                ):
                    embedding = self._last_query_embedding[1]
                else:
                    embedding = _normalized(
                        self._embedder.embed_query(text), self._identity.dimension
                    )
                    self._last_query_embedding = (text, embedding)
                query = self._table.search(embedding).distance_type("cosine")
                if self._identity.vector_search == "ann":
                    probes = default_ann_nprobes(self._count) if nprobes is None else nprobes
                    if type(probes) is not int or probes < 1:
                        raise ValueError("nprobes must be a positive integer")
                    query = query.nprobes(probes)
                else:
                    query = query.bypass_vector_index()
                vector_query = query
            if mode == "hybrid" and vector_query is not None:
                vec_future = _LEG_POOL.submit(
                    self._rank, vector_query, prefilter, limit, "_distance"
                )
                try:
                    lexical = self._rank(
                        self._table.search(MatchQuery(text, "text")), prefilter, limit, "_score"
                    )
                except BaseException:
                    vec_future.cancel()
                    raise
                vector = vec_future.result()
            elif mode == "lexical":
                lexical = self._rank(
                    self._table.search(MatchQuery(text, "text")), prefilter, limit, "_score"
                )
            elif vector_query is not None:
                vector = self._rank(vector_query, prefilter, limit, "_distance")
            if mode == "hybrid":
                hits = _fuse(lexical, vector, top_k)
            elif mode == "lexical":
                hits = tuple(
                    SearchHit(_item(row), row["_score"], lexical_rank=i)
                    for i, row in enumerate(lexical, 1)
                )
            else:
                hits = tuple(
                    SearchHit(_item(row), 1 - row["_distance"], vector_rank=i)
                    for i, row in enumerate(vector, 1)
                )
            _LOGGER.debug(
                "LanceDB search finished in %.1fms: hits=%d (lexical=%d vector=%d)",
                (perf_counter() - started) * 1000.0,
                len(hits),
                len(lexical),
                len(vector),
            )
            return hits
