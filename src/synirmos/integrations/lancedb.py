"""Local LanceDB sidecar for one trusted, pre-scoped corpus generation."""

from __future__ import annotations

import json
import math
import os
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Literal, Self

from pydantic import Field

from ..core.contracts import ContractModel, canonical_json
from ..embeddings.hybrid import (
    EmbeddingModel,
    HybridIndex,
    IndexIdentity,
    IndexItem,
    ItemKind,
    MetadataFilter,
    SearchHit,
    SearchMode,
)

if TYPE_CHECKING:
    import lancedb
    import pyarrow as pa
    from lancedb.query import LanceFtsQueryBuilder, LanceVectorQueryBuilder
    from lancedb.table import LanceTable

_MAX_ITEMS = 4096
_MAX_PAYLOAD_BYTES = 32 * 1024 * 1024
_MAX_QUERY_BYTES = 16 * 1024
_MAX_CANDIDATES = 1000
_EMBED_BATCH_SIZE = 32
_RRF_K = 60
_TABLE = "items"
_MANIFEST = "generation.json"
_READY_TAG = "synirmos-ready"
_ANN_INDEX = "synirmos_vector_ann"
_ITEM_FIELDS = ("item_id", "kind", "text", "embedding_text", "metadata")
_KIND_FILTERS = {kind: f"kind = '{kind}'" for kind in ("entity", "relation", "chunk")}


class LanceDBGeneration(ContractModel):
    """Serializable Lance manifest: recipe, scope/projection identity, native version."""

    schema_version: Literal[3] = 3
    identity: IndexIdentity
    table_version: int = Field(strict=True, gt=0)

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


def _schema(pa: pa, dimension: int) -> pa.Schema:
    return pa.schema(
        [
            ("ordinal", pa.int64()),
            *((name, pa.string()) for name in _ITEM_FIELDS),
            ("vector", pa.list_(pa.float32(), dimension)),
        ]
    )


def _normalized(vector: Sequence[float], dimension: int) -> list[float]:
    if len(vector) != dimension:
        raise ValueError("embedding dimension mismatch")
    norm = math.hypot(*vector)
    if not math.isfinite(norm) or norm == 0:
        raise ValueError("embedding must have a finite, nonzero norm")
    return [value / norm for value in vector]


def _project(items: Sequence[IndexItem], dimension: int) -> list[dict]:
    if len(items) > _MAX_ITEMS:
        raise ValueError(f"index accepts at most {_MAX_ITEMS} items")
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
        if size > _MAX_PAYLOAD_BYTES:
            raise ValueError("index logical payload exceeds the byte limit")
        rows.append(
            dict(
                ordinal=ordinal,
                item_id=item.item_id,
                kind=item.kind,
                text=item.text,
                embedding_text=item.embedding_text,
                metadata=metadata,
            )
        )
    return rows


def _write_vectors(table: LanceTable, rows: list[dict], embedder: EmbeddingModel, dim: int) -> None:
    for offset in range(0, len(rows), _EMBED_BATCH_SIZE):
        batch = rows[offset : offset + _EMBED_BATCH_SIZE]
        vectors = embedder.embed_documents([row["embedding_text"] or row["text"] for row in batch])
        if len(vectors) != len(batch):
            raise ValueError("embedding provider returned the wrong number of document vectors")
        table.add(
            [
                dict(row, vector=_normalized(vec, dim))
                for row, vec in zip(batch, vectors, strict=True)
            ]
        )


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

    @classmethod
    def build(
        cls,
        path: Path,
        identity: IndexIdentity,
        items: Sequence[IndexItem],
        embedder: EmbeddingModel,
    ) -> Self:
        lancedb, pa = _dependencies()
        path = path.absolute()
        if os.path.lexists(path):
            raise FileExistsError(f"index path already exists: {path}")
        rows = _project(items, identity.dimension)
        if identity.vector_search == "ann" and len(rows) < 2:
            raise ValueError(
                "ANN requires at least two items; explicitly select exact search instead"
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent, prefix=".synirmos-rag-") as temporary:
            staged = Path(temporary) / "generation"
            table = lancedb.connect(staged).create_table(
                _TABLE, schema=_schema(pa, identity.dimension)
            )
            _write_vectors(table, rows, embedder, identity.dimension)
            if rows:
                table.create_fts_index("text", use_tantivy=False)
            if identity.vector_search == "ann":
                table.create_index(
                    metric="cosine",
                    index_type="IVF_FLAT",
                    name=_ANN_INDEX,
                    replace=False,
                    num_partitions=max(2, math.isqrt(len(rows))),
                )
            manifest = LanceDBGeneration(identity=identity, table_version=table.version)
            table.tags.create(_READY_TAG, manifest.table_version)
            (staged / _MANIFEST).write_text(manifest.model_dump_json(), encoding="utf-8")
            cls.open(staged, identity, embedder)  # verify readiness before publishing
            staged.rename(path)
        return cls.open(path, identity, embedder)

    @classmethod
    def describe(cls, path: Path) -> LanceDBGeneration:
        """Read the sealed manifest without opening LanceDB or authorizing access."""
        return LanceDBGeneration.model_validate_json((path / _MANIFEST).read_bytes())

    @classmethod
    def open(cls, path: Path, identity: IndexIdentity, embedder: EmbeddingModel) -> Self:
        lancedb, pa = _dependencies()
        path = path.absolute()
        manifest = cls.describe(path)
        if manifest.identity != identity:
            raise ValueError("index identity mismatch; select or build the expected generation")
        table = lancedb.connect(path).open_table(_TABLE)
        if table.version != manifest.table_version or table.schema != _schema(
            pa, identity.dimension
        ):
            raise ValueError("index table version or schema mismatch")
        if table.tags.list().get(_READY_TAG, {}).get("version") != manifest.table_version:
            raise ValueError(
                "index readiness tag does not match the sealed version; rebuild at a new path"
            )
        # Numeric checkout remains independent of subsequent edits to the tag.
        table.checkout(manifest.table_version)
        count = table.count_rows()
        if count > _MAX_ITEMS:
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

    def _prefilter(
        self, kind: ItemKind | None, metadata_filter: MetadataFilter | None
    ) -> str | None:
        kind_sql = _KIND_FILTERS[kind] if kind is not None else None
        if metadata_filter is None:
            return kind_sql
        scan = self._table.search().select(["ordinal", "metadata"]).limit(self._count)
        if kind_sql:
            scan = scan.where(kind_sql)
        ordinals = [
            str(int(row["ordinal"]))
            for row in scan.to_list()
            if metadata_filter(json.loads(row["metadata"]))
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
        candidate_k: int | None = None,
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
        prefilter = self._prefilter(kind, metadata_filter)
        if prefilter == "FALSE":
            return ()

        lexical, vector = [], []
        if mode != "vector":
            lexical = self._rank(
                self._table.search(MatchQuery(text, "text")), prefilter, limit, "_score"
            )
        if mode != "lexical":
            embedding = _normalized(self._embedder.embed_query(text), self._identity.dimension)
            query = self._table.search(embedding).distance_type("cosine")
            query = (
                query.nprobes(1)
                if self._identity.vector_search == "ann"
                else query.bypass_vector_index()
            )
            vector = self._rank(query, prefilter, limit, "_distance")
        if mode == "hybrid":
            return _fuse(lexical, vector, top_k)
        if mode == "lexical":
            return tuple(
                SearchHit(_item(row), row["_score"], lexical_rank=i)
                for i, row in enumerate(lexical, 1)
            )
        return tuple(
            SearchHit(_item(row), 1 - row["_distance"], vector_rank=i)
            for i, row in enumerate(vector, 1)
        )
