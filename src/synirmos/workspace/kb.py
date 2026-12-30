"""Thin KnowledgeBase coordinator owning workspace lifetime, locks, and read views."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, Self
from uuid import UUID, uuid4

from ..core.context import ContextRequest, KnowledgeQuery, ResultStatus
from ..core.limits import ReadLimits
from ..core.temporal import ReadPoint
from ..embeddings.hybrid import EmbeddingModel
from ..ontology import Ontology
from ..processing.ontology.hybrid_index import OntologyHybridIndex, OntologyIndexBuildReport
from ..retrieval.local import _local_view
from ..storage.composition import LEGACY_WORKSPACE_MARKER, LOCAL_WORKSPACE_MARKER, open_graph_store
from ..storage.document import document_profile
from ..storage.errors import ReadIntegrityError
from ..storage.index_sync import SyncReport
from ..storage.mappings.document import DocumentMapper
from ..storage.readers import GestaltReadSessionFactory
from . import documents as _documents
from . import ingest as _ingest
from . import lifecycle as _lifecycle
from . import reasoning as _reasoning
from . import retrieval as _retrieval

if TYPE_CHECKING:
    from ..storage.backends.gestaltdb import GestaltGraphStore


class KnowledgeBase:
    """An isolated local workspace; the caller owns and trusts the directory."""

    def __init__(
        self,
        graph: GestaltGraphStore,
        identity: UUID,
        ontology: Ontology | None = None,
        *,
        root: Path | None = None,
        embeddings: EmbeddingModel | None = None,
    ) -> None:
        self._graph = graph
        self._ontology = ontology
        self._root = root
        self._embeddings = embeddings
        self._last_sync: SyncReport | None = None
        self._last_ontology_sync: OntologyIndexBuildReport | None = None
        self._ontology_index_cache: OntologyHybridIndex | None = None
        self._bound_ontologies: dict[str, datetime] = {}
        self._write_lock = RLock()
        self._sync_lock = RLock()
        self._source = f"local:{identity}"
        self._collection_ids = (DocumentMapper(self._source).collection_id,)

    @property
    def graph(self) -> GestaltGraphStore:
        """Underlying embedded graph store."""
        return self._graph

    @property
    def source_instance(self) -> str:
        """Workspace default source instance identifier."""
        return self._source

    @property
    def collection_ids(self) -> tuple[str, ...]:
        """Workspace default document collection identifiers."""
        return self._collection_ids

    @property
    def ontology(self) -> Ontology | None:
        """Currently bound ontology definition, if any."""
        return self._ontology

    @property
    def last_sync(self) -> SyncReport | None:
        """Operational report of the most recent ``sync_index()`` call on this handle."""
        return self._last_sync

    @property
    def last_ontology_sync(self) -> OntologyIndexBuildReport | None:
        """Operational report of the most recent ``sync_ontology_index()`` call."""
        return self._last_ontology_sync

    @property
    def index_ready(self) -> bool:
        """Whether the current view has a ready, unretired LanceDB generation."""
        return _retrieval.index_ready(self)

    @property
    def _index_dir(self) -> Path:
        if self._root is None:
            raise ValueError("Workspace root directory is required for local search indexing")
        return self._root / "index"

    @property
    def _ontology_index_dir(self) -> Path:
        if self._root is None:
            raise ValueError("Workspace root directory is required for ontology indexing")
        return self._root / "ontology_index"

    @classmethod
    @contextmanager
    def open(
        cls,
        path: str | Path,
        *,
        ontology: Ontology | None = None,
        embeddings: EmbeddingModel | None = None,
        run_id: str = "local",
        graph_map_size_bytes: int | None = None,
    ) -> Iterator[Self]:
        """Open a local workspace with an optional ontology and embedding model.

        Opening a workspace never invokes the embedding model or builds an index.
        ``graph_map_size_bytes`` sizes the embedded graph store for larger graphs;
        it is an address-space reservation, so a generous value costs nothing.
        """
        if ontology is not None and not isinstance(ontology, Ontology):
            raise TypeError("ontology must be an Ontology definition")
        if embeddings is not None and not (
            callable(getattr(embeddings, "embed_documents", None))
            and callable(getattr(embeddings, "embed_query", None))
        ):
            raise TypeError("embeddings must implement embed_documents and embed_query")
        root = Path(path)
        if root.is_symlink():
            raise ValueError("Expected a local workspace directory, not a symlink")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        graph = root / "graph"
        manifest = root / LOCAL_WORKSPACE_MARKER
        marker = graph / LOCAL_WORKSPACE_MARKER
        if any(
            (directory / LEGACY_WORKSPACE_MARKER).exists()
            or (directory / LEGACY_WORKSPACE_MARKER).is_symlink()
            for directory in (root, graph)
        ):
            raise ValueError("Unsupported local workspace v1; choose a new workspace directory")
        fresh = not any(root.iterdir())
        if fresh:
            identity = uuid4()
            graph.mkdir(mode=0o700)
        else:
            if (
                graph.is_symlink()
                or not graph.is_dir()
                or marker.is_symlink()
                or not marker.is_file()
                or marker.stat().st_size != 32
                or manifest.is_symlink()
                or not manifest.is_file()
                or manifest.stat().st_size != 32
                or manifest.read_bytes() != marker.read_bytes()
            ):
                raise ValueError("Expected an empty directory or an intact local workspace")
            identity = UUID(hex=marker.read_text(encoding="ascii"))
        with open_graph_store(
            graph,
            profile=document_profile(),
            run_id=run_id,
            reopen=True,
            map_size_bytes=graph_map_size_bytes,
        ) as store:
            if fresh:
                for target in (marker, manifest):
                    with target.open("x", encoding="ascii") as file:
                        file.write(identity.hex)
            yield cls(store, identity, ontology, root=root, embeddings=embeddings)

    # Direct graph reads & pinned neutral ReadView sessions
    def cypher(self, query: str, *, params: dict | None = None):
        """Read the trusted local native graph. Not scoped agent or as-of context."""
        return self._graph.query_local(query, params)

    @contextmanager
    def read_view(
        self,
        *,
        as_of: datetime | None = None,
        valid_time: datetime | None = None,
        info_horizon: datetime | None = None,
        ontology_release: str | None = None,
        rule_pack_id: str | None = None,
        event_end: datetime | None = None,
        through_commit: int | None = None,
        limits: ReadLimits | None = None,
        graph_profile_fingerprint: str | None = None,
    ):
        """Open a pinned neutral ``ReadView`` session over this workspace."""
        from ..core.graph import ReadView
        from ..retrieval.local import resolve_read_point
        from ..storage.document import LOCAL_READ_PROFILE_FINGERPRINT

        point = resolve_read_point(
            as_of=as_of, valid_time=valid_time, info_horizon=info_horizon
        ).point
        active_limits = limits or ReadLimits()
        with GestaltReadSessionFactory(self._graph).open_pinned(
            point=point,
            graph_profile_fingerprint=graph_profile_fingerprint or LOCAL_READ_PROFILE_FINGERPRINT,
            scope_builder=lambda pin: ReadView(snapshot=pin, limits=active_limits),
            through_commit=through_commit,
            ontology_release=ontology_release,
            rule_pack_id=rule_pack_id,
            event_end=event_end,
        ) as session:
            yield session

    @contextmanager
    def _read_at(self, instant: datetime, *, limits: ReadLimits | None = None):
        scope = _local_view(
            self._graph,
            ReadPoint(valid_time=instant, info_horizon=instant),
            limits=limits or ReadLimits(),
        )
        with GestaltReadSessionFactory(self._graph).open(scope) as session:
            yield session.reader

    @staticmethod
    def _record_at(identifier: str, reader):
        result = reader.read(
            ContextRequest(
                scope=reader.scope,
                subject_id=identifier,
                query=KnowledgeQuery(entity_ids=(identifier,), relationship_ids=()),
            )
        )
        if result.status != ResultStatus.COMPLETE or result.gaps:
            raise ReadIntegrityError("Incomplete local record read")
        if not result.entities:
            return None
        (entity,) = result.entities
        return entity

    # Enrichment ingestion, observations & resumable checkpoints (workspace/ingest.py)
    ingest = _ingest.ingest
    _ingest_enrichment = _ingest.ingest_enrichment
    ingest_many = _ingest.ingest_many
    observation = _ingest.read_observation
    withdraw_observation = _ingest.withdraw_observation
    ingest_batches_async = _ingest.ingest_batches_async
    ingest_docling_async = _ingest.ingest_docling_async
    ingest_docling_resumable = _ingest.ingest_docling_resumable
    list_ingest_checkpoints = _ingest.list_ingest_checkpoints
    clear_ingest_checkpoint = _ingest.clear_ingest_checkpoint

    # Text document capture & replacement (workspace/documents.py)
    document = _documents.read_document
    replace_text = _documents.replace_text
    ingest_text = _documents.ingest_text
    ingest_document = _documents.ingest_document

    # Indexing, hybrid search & retrieval (workspace/retrieval.py)
    sync_ontology_index = _retrieval.sync_ontology_index
    ontology_index = _retrieval.ontology_index
    search_service = _retrieval.search_service
    search_ontology = _retrieval.search_ontology
    index_status = _retrieval.index_status
    retire_index = _retrieval.retire_index
    prune_retired_indexes = _retrieval.prune_retired_indexes
    sync_index = _retrieval.sync_index
    retrieve = _retrieval.retrieve
    subgraph = _retrieval.subgraph

    # Opt-in ontology & KG staging (workspace/lifecycle.py)
    publish_ontology = _lifecycle.publish_ontology
    select_ontology = _lifecycle.select_ontology
    stage_ontology_induction = _lifecycle.stage_ontology_induction
    apply_ontology_induction = _lifecycle.apply_ontology_induction
    staging = _lifecycle.open_staging

    # Bounded reasoning & audited graph amendments (workspace/reasoning.py)
    reasoning = _reasoning.open_reasoning
    publish_rule_pack = _reasoning.publish_rule_pack
    publish_world_accessibility = _reasoning.publish_world_accessibility
    merge_entities = _reasoning.merge_entities
    unmerge_entities = _reasoning.unmerge_entities
    record_synthesis = _reasoning.record_synthesis
    retract_synthesis = _reasoning.retract_synthesis
    revise_support = _reasoning.revise_support
