"""Own scoped GestaltDB/LanceDB generation selection and retirement."""

from pathlib import Path
from threading import RLock

from pydantic import TypeAdapter

from ..core.budgets import BudgetLedger
from ..core.contracts import SHA256
from ..core.graph import GraphScope
from ..embeddings.hybrid import IndexIdentity, ItemKind, MetadataFilter, SearchMode, VectorReference
from ..integrations.lancedb import LanceDBGeneration, LanceDBHybridIndex
from ..retrieval.graph_hybrid import GraphHybridIndexer, GraphRecord, GraphSearchHit
from .backends.gestaltdb import GestaltGraphStore
from .readers import GestaltReadSessionFactory

_GENERATION_ID = TypeAdapter(SHA256)


class StaleIndexError(ValueError):
    """A generation is missing, retired, or incompatible with the selected scope/recipe."""


class HybridVectorGraphStore:
    """Compose a caller-owned graph handle with a private, local vector directory.

    Use one live owner per root. Retirement is durable logical invalidation, not
    file erasure or authorization issuance. No implicit writes on a query.
    """

    def __init__(self, graph: GestaltGraphStore, root: Path, indexer: GraphHybridIndexer) -> None:
        if not issubclass(indexer.backend, LanceDBHybridIndex):
            raise ValueError("HybridVectorGraphStore requires the LanceDB adapter")
        self.graph = graph
        self.indexer = indexer
        self._root = root.absolute()
        self._readers = GestaltReadSessionFactory(graph)
        self._lock = RLock()

    def _path(self, generation_id: str, *, retired: bool = False) -> Path:
        key = _GENERATION_ID.validate_python(generation_id).removeprefix("sha256:")
        return self._root / (f"{key}.retired" if retired else key)

    def _available(self, generation_id: str) -> Path:
        path = self._path(generation_id)
        if self._path(generation_id, retired=True).exists():
            raise StaleIndexError("index generation is retired")
        return path

    def _require(self, expected: IndexIdentity, generation_id: str) -> Path:
        path = self._available(generation_id)
        if generation_id != expected.generation_id:
            raise StaleIndexError(
                "index generation differs from the requested graph scope or recipe"
            )
        if not path.is_dir():
            raise StaleIndexError("index generation is missing; build it explicitly")
        return path

    def build(self, scope: GraphScope, ledger: BudgetLedger) -> LanceDBGeneration:
        """Build or verify the exact generation; never reuse a retired generation."""
        with self._lock, self._readers.open(scope) as session:
            prepared = self.indexer.prepare(session.reader)
            path = self._available(prepared.identity.generation_id)
            if path.exists():
                self.indexer.open(path, prepared, ledger)
            else:
                self.indexer.build(path, prepared, ledger)
            return LanceDBHybridIndex.describe(path)

    def search(
        self,
        scope: GraphScope,
        generation_id: str,
        query: str,
        *,
        ledger: BudgetLedger,
        top_k: int = 10,
        mode: SearchMode = "hybrid",
        kind: ItemKind | None = None,
        metadata_filter: MetadataFilter | None = None,
        candidate_k: int | None = None,
    ) -> tuple[GraphSearchHit, ...]:
        with self._lock, self._readers.open(scope) as session:
            prepared = self.indexer.prepare(session.reader)
            path = self._require(prepared.identity, generation_id)
            index = self.indexer.open(path, prepared, ledger)
            hits = self.indexer.search(
                index,
                prepared,
                query,
                top_k=top_k,
                mode=mode,
                kind=kind,
                metadata_filter=metadata_filter,
                candidate_k=candidate_k,
            )
            self._available(generation_id)
            return hits

    def resolve(
        self, scope: GraphScope, reference: VectorReference, *, ledger: BudgetLedger
    ) -> GraphRecord:
        """Resolve a generation-qualified item without an embedding model call."""
        with self._lock, self._readers.open(scope) as session:
            prepared = self.indexer.prepare(session.reader)
            path = self._require(prepared.identity, reference.generation_id)
            item = self.indexer.open(path, prepared, ledger).lookup(reference.item_id)
            if item is None:
                raise KeyError(reference.item_id)
            return prepared.resolve(item)[0]

    def retire(self, generation_id: str) -> None:
        """Trusted administrative operation; fail closed for this ID even after restart."""
        with self._lock:
            marker = self._path(generation_id, retired=True)
            if not self._path(generation_id).is_dir() and not marker.exists():
                raise KeyError(generation_id)
            marker.touch(exist_ok=True)
