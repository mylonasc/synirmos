"""Own scoped GestaltDB/LanceDB generation selection and retirement."""

from collections.abc import Sequence
from contextlib import contextmanager
from pathlib import Path
from threading import RLock

from pydantic import TypeAdapter

from ..core.budgets import BudgetLedger
from ..core.contracts import SHA256
from ..core.extraction import is_positive_world_claim
from ..core.graph import ReadView
from ..core.ports.knowledge import KnowledgeReader, ReadSessionClosedError
from ..embeddings.budgeted import BudgetedEmbeddings
from ..embeddings.hybrid import IndexIdentity, ItemKind, MetadataFilter, SearchMode, VectorReference
from ..integrations.lancedb import LanceDBGeneration, LanceDBHybridIndex
from ..retrieval.graph_hybrid import (
    GraphCandidate,
    GraphHybridIndexer,
    GraphLink,
    GraphRecord,
    GraphSearchHit,
)
from .backends.gestaltdb import GestaltGraphStore
from .readers import GestaltReadSessionFactory

_GENERATION_ID = TypeAdapter(SHA256)


class StaleIndexError(ValueError):
    """A generation is missing, retired, or incompatible with the selected scope/recipe."""


class ScopedGraphCandidates:
    """Borrow a sealed index and a reader at the same exact authorized pin."""

    def __init__(self, reader: KnowledgeReader, index: LanceDBHybridIndex, generation_id, check):
        self.reader = reader
        self._index, self._generation_id, self._check = index, generation_id, check
        self._closed = False
        self._links: dict[str, tuple[GraphLink, ...]] = {}
        self._inlinks: dict[str, tuple[GraphLink, ...]] = {}
        self._equivalents: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] | None = None
        self.metadata_scans: int = 0

    def close(self) -> None:
        """Invalidate this borrowed candidate session once its scope exits."""
        self._closed = True

    def _ensure(self):
        if self._closed:
            raise ReadSessionClosedError("borrowed candidate session is closed")
        self._check()

    def search(
        self,
        query: str,
        *,
        top_k: int = 10,
        mode: SearchMode = "hybrid",
        kind: ItemKind | None = None,
        metadata_filter: MetadataFilter | None = None,
        sql_filter: str | None = None,
        candidate_k: int | None = None,
        query_vector: Sequence[float] | None = None,
    ) -> tuple[GraphCandidate, ...]:
        self._ensure()
        hits = self._index.search(
            query,
            top_k=top_k,
            mode=mode,
            kind=kind,
            metadata_filter=metadata_filter,
            sql_filter=sql_filter,
            candidate_k=candidate_k,
            query_vector=query_vector,
        )
        self.metadata_scans += self._index.last_prefilter_scans
        self._ensure()
        return tuple(
            GraphCandidate(
                VectorReference(generation_id=self._generation_id, item_id=hit.item.item_id),
                hit.item.kind,
                hit.item.metadata["graph_id"],
                hit.item.metadata["graph_version"],
                hit.score,
                hit.lexical_rank,
                hit.vector_rank,
                source_id=hit.item.metadata.get("source_id"),
                target_id=hit.item.metadata.get("target_id"),
                predicate_id=hit.item.metadata.get("predicate_id"),
            )
            for hit in hits
        )

    def _fetch_endpoint_links(
        self,
        endpoint_ids: tuple[str, ...],
        *,
        direction: str,
    ) -> None:
        cache = self._links if direction == "out" else self._inlinks
        missing = [eid for eid in sorted(set(endpoint_ids)) if eid not in cache]
        if not missing:
            return
        rows = self._index.relations_for_endpoints(
            missing,
            direction="out" if direction == "out" else "in",
        )
        grouped: dict[str, list[GraphLink]] = {eid: [] for eid in missing}
        for row in rows:
            if not is_positive_world_claim(row):
                continue
            link = GraphLink(
                row["graph_id"],
                row["graph_version"],
                row["source_id"],
                row["target_id"],
                row["predicate_id"],
            )
            key = link.source_id if direction == "out" else link.target_id
            if key in grouped:
                grouped[key].append(link)
        for eid, items in grouped.items():
            cache[eid] = tuple(sorted(items, key=lambda link: link.relationship_id))
        self.metadata_scans += len(rows)

    def outgoing(
        self, source_ids: tuple[str, ...], predicates: tuple[str, ...] | None, *, fanout: int
    ) -> tuple[GraphLink, ...]:
        self._ensure()
        if type(fanout) is not int or fanout < 1:
            raise ValueError("fanout must be a positive integer")
        if not source_ids or (predicates is not None and not predicates):
            return ()
        self._fetch_endpoint_links(source_ids, direction="out")
        selected = tuple(
            link
            for source in sorted(set(source_ids))
            for link in [
                link
                for link in self._links.get(source, ())
                if predicates is None or link.predicate_id in predicates
            ][:fanout]
        )
        self._ensure()
        return selected

    def incoming(
        self, target_ids: tuple[str, ...], predicates: tuple[str, ...] | None, *, fanout: int
    ) -> tuple[GraphLink, ...]:
        """Reverse fanout over the same positive world-state adjacency."""
        self._ensure()
        if type(fanout) is not int or fanout < 1:
            raise ValueError("fanout must be a positive integer")
        if not target_ids or (predicates is not None and not predicates):
            return ()
        self._fetch_endpoint_links(target_ids, direction="in")
        selected = tuple(
            link
            for target in sorted(set(target_ids))
            for link in [
                link
                for link in self._inlinks.get(target, ())
                if predicates is None or link.predicate_id in predicates
            ][:fanout]
        )
        self._ensure()
        return selected

    def equivalent_members(
        self, entity_ids: tuple[str, ...]
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Return ReviewedSameAs peer entity IDs and decision IDs from the sealed sidecar."""
        self._ensure()
        if not entity_ids:
            return (), ()
        if self._equivalents is None:
            mapping: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {}
            for row in self._index.entity_metadata():
                graph_id = row.get("graph_id")
                peers = row.get("equivalent_ids")
                dec_ids = row.get("identity_decision_ids")
                if isinstance(graph_id, str) and isinstance(peers, list) and peers:
                    mapping[graph_id] = (
                        tuple(str(item) for item in peers),
                        tuple(str(item) for item in (dec_ids or ())),
                    )
            self._equivalents = mapping
        peers_out: set[str] = set()
        decisions_out: set[str] = set()
        for entity_id in entity_ids:
            entry = self._equivalents.get(entity_id)
            if entry is not None:
                peers_out.update(entry[0])
                decisions_out.update(entry[1])
        peers_out.difference_update(entity_ids)
        self._ensure()
        return tuple(sorted(peers_out)), tuple(sorted(decisions_out))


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

    def build(self, scope: ReadView, ledger: BudgetLedger) -> LanceDBGeneration:
        """Build or verify the exact generation; never reuse a retired generation."""
        with self._lock, self._readers.open(scope) as session:
            prepared = self.indexer.prepare(session.reader)
            path = self._available(prepared.identity.generation_id)
            if path.exists():
                self.indexer.open(path, prepared, ledger)
            else:
                self.indexer.build(path, prepared, ledger)
            return LanceDBHybridIndex.describe(path)

    @contextmanager
    def open_candidates_pinned(
        self,
        *,
        point,
        graph_profile_fingerprint: str,
        scope_builder,
        generation_id: str,
        ledger: BudgetLedger,
        through_commit: int | None = None,
        expected_commit: int | None = None,
    ):
        """Pin and open candidate session in a single native temporal view."""
        with (
            self._lock,
            self._readers.open_pinned(
                point=point,
                graph_profile_fingerprint=graph_profile_fingerprint,
                scope_builder=scope_builder,
                through_commit=None if expected_commit is not None else through_commit,
            ) as session,
        ):
            scope = session.scope
            if expected_commit is not None and scope.snapshot.commit_horizon != expected_commit:
                raise StaleIndexError(
                    "Workspace changed since index was built; call kb.sync_index()"
                )
            path = self._available(generation_id)
            if not path.is_dir():
                raise StaleIndexError("index generation is missing; build it explicitly")
            backend = self.indexer.backend
            identity = backend.describe(path).identity
            if (
                identity.generation_id != generation_id
                or identity.scope_fingerprint != scope.fingerprint
                or identity.configuration != self.indexer.config
            ):
                raise StaleIndexError(
                    "index generation differs from the requested graph scope or recipe"
                )
            index = backend.open(path, identity, BudgetedEmbeddings(self.indexer.embedder, ledger))
            candidates = ScopedGraphCandidates(
                session.reader, index, generation_id, lambda: self._available(generation_id)
            )
            try:
                yield candidates
            finally:
                candidates.close()

    @contextmanager
    def open_candidates(self, scope: ReadView, generation_id: str, *, ledger: BudgetLedger):
        """Rank without rebuilding the graph projection. Trust the private, sealed sidecar."""
        with self._lock, self._readers.open(scope) as session:
            path = self._available(generation_id)
            if not path.is_dir():
                raise StaleIndexError("index generation is missing; build it explicitly")
            backend = self.indexer.backend
            identity = backend.describe(path).identity
            if (
                identity.generation_id != generation_id
                or identity.scope_fingerprint != scope.fingerprint
                or identity.configuration != self.indexer.config
            ):
                raise StaleIndexError(
                    "index generation differs from the requested graph scope or recipe"
                )
            index = backend.open(path, identity, BudgetedEmbeddings(self.indexer.embedder, ledger))
            candidates = ScopedGraphCandidates(
                session.reader, index, generation_id, lambda: self._available(generation_id)
            )
            try:
                yield candidates
            finally:
                candidates.close()

    def search(
        self,
        scope: ReadView,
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
        self, scope: ReadView, reference: VectorReference, *, ledger: BudgetLedger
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
            target = self._path(generation_id)
            marker = self._path(generation_id, retired=True)
            if not target.is_dir() and not marker.exists():
                raise KeyError(generation_id)
            marker.touch(exist_ok=True)
            LanceDBHybridIndex.invalidate_cache(target)
