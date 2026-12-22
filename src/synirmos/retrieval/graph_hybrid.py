"""Bounded projection and hit resolution through a trusted, borrowed graph reader."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..core.budgets import BudgetLedger
from ..core.context import ContextRequest, ContextResult, EvidenceRecord, ResultStatus
from ..core.contracts import ArtifactSpec, contract_id, json_fingerprint
from ..core.extraction import ClaimPolarity
from ..core.graph import ApprovalStatus, EntityRecord, RelationshipRecord
from ..core.models import CoverageGap, CoverageStatus
from ..core.ports.knowledge import KnowledgeReader
from ..embeddings.budgeted import BudgetedEmbeddings
from ..embeddings.hybrid import (
    EmbeddingModel,
    HybridIndex,
    IndexerConfig,
    IndexIdentity,
    IndexItem,
    ItemKind,
    MetadataFilter,
    SearchMode,
    VectorReference,
)

GraphRecord = EntityRecord | RelationshipRecord
_PROJECTION = "graph-hybrid-v4"
DEFAULT_PROJECTION = ArtifactSpec(
    implementation="synirmos.retrieval.graph_hybrid:default",
    implementation_version="4",
    config_fingerprint=json_fingerprint({}),
)


@dataclass(frozen=True)
class GraphIndexText:
    lexical: str
    embedding: str | None = None


# Trusted pure policy: derive text only from the admitted context. No hidden I/O.
GraphTextProjection = Callable[[ContextResult, GraphRecord, str], GraphIndexText]


@dataclass(frozen=True)
class GraphSearchHit:
    reference: VectorReference
    record: GraphRecord
    evidence: tuple[EvidenceRecord, ...]
    score: float
    lexical_rank: int | None
    vector_rank: int | None


@dataclass(frozen=True)
class GraphCandidate:
    """Ranked reference, not a hydrated record, citation, or authorization grant."""

    reference: VectorReference
    kind: ItemKind
    record_id: str
    version_id: str
    score: float
    lexical_rank: int | None
    vector_rank: int | None


@dataclass(frozen=True)
class GraphLink:
    """A projected edge pointer; traversal still verifies the pinned graph record."""

    relationship_id: str
    version_id: str
    source_id: str
    target_id: str
    predicate_id: str


class GraphHybridUnavailable(RuntimeError):
    """The graph selection could not be admitted in full; no ranking was run."""

    def __init__(self, result: ContextResult) -> None:
        self.gaps = result.gaps or (
            CoverageGap(
                code="graph_hybrid_incomplete",
                source="graph_hybrid",
                status=CoverageStatus.UNAVAILABLE,
                message=f"Graph read returned {result.status}",
            ),
        )
        self.usage = result.usage
        super().__init__("hybrid indexing requires a complete, gap-free graph selection")


def _read(reader: KnowledgeReader) -> ContextResult:
    scope = reader.scope
    if scope.approvals != (ApprovalStatus.APPROVED,):
        raise ValueError("graph hybrid retrieval requires an approved-only scope")
    request = ContextRequest(subject_id=_PROJECTION, scope=scope)
    result = reader.read(request)
    if result.request != request:
        raise ValueError("graph hybrid reader returned a different request/scope")
    if result.status != ResultStatus.COMPLETE or result.gaps:
        raise GraphHybridUnavailable(result)
    return result


def _text_fields(record: GraphRecord, *fields: str) -> list[str]:
    props = record.properties.to_dict()
    return [value for key in fields if isinstance(value := props.get(key), str) and value.strip()]


def _project(context: ContextResult) -> dict[str, tuple[IndexItem, GraphRecord]]:
    entities = {entity.entity_id: entity for entity in context.entities}
    projected = {}
    for entity in context.entities:
        kind = "chunk" if "Chunk" in entity.labels else "entity"
        fields = (
            _text_fields(entity, "text")
            if kind == "chunk"
            else _text_fields(entity, "name", "class_id", "description")
        )
        key = contract_id("hybrid-item", "node", entity.entity_id)
        metadata = {
            "record_type": kind,
            "graph_id": entity.entity_id,
            "graph_version": entity.version_id,
            "labels": list(entity.labels),
            "evidence_ids": list(entity.evidence_ids),
        }
        text = "\n".join([*fields, *entity.labels]) or entity.entity_id
        projected[key] = (IndexItem(item_id=key, kind=kind, text=text, metadata=metadata), entity)
    for edge in context.relationships:
        source = entities[edge.source_id]
        target = entities[edge.target_id]
        source_label = (_text_fields(source, "name") or [source.entity_id])[0]
        target_label = (_text_fields(target, "name") or [target.entity_id])[0]
        key = contract_id("hybrid-item", "edge", edge.relationship_id)
        metadata = {
            "record_type": "relation",
            "graph_id": edge.relationship_id,
            "graph_version": edge.version_id,
            "predicate_id": edge.predicate_id,
            "source_id": edge.source_id,
            "target_id": edge.target_id,
            "polarity": edge.properties.to_dict().get("polarity", ClaimPolarity.POSITIVE.value),
            "epistemic_world": edge.properties.to_dict().get("epistemic_world", "world"),
            "holder_agent_id": edge.properties.to_dict().get("holder_agent_id"),
            "evidence_ids": list(edge.evidence_ids),
        }
        text = "\n".join(
            [
                source_label,
                edge.predicate_id,
                target_label,
                *_text_fields(edge, "polarity", "description"),
            ]
        )
        projected[key] = (
            IndexItem(item_id=key, kind="relation", text=text, metadata=metadata),
            edge,
        )
    return projected


def _project_with_text(context: ContextResult, text_projection: GraphTextProjection | None):
    projected = _project(context)
    if text_projection is not None:
        for key, (item, record) in projected.items():
            text = text_projection(context, record, item.text)
            projected[key] = (
                IndexItem(
                    item_id=key,
                    kind=item.kind,
                    text=text.lexical,
                    embedding_text=text.embedding,
                    metadata=item.metadata,
                ),
                record,
            )
    return projected


@dataclass(frozen=True)
class PreparedGraphIndex:
    """Runtime-only admitted records; never deserialize this as authority."""

    identity: IndexIdentity
    projected: dict[str, tuple[IndexItem, GraphRecord]]
    evidence: dict[str, EvidenceRecord]

    def resolve(self, item: IndexItem) -> tuple[GraphRecord, tuple[EvidenceRecord, ...]]:
        entry = self.projected.get(item.item_id)
        if entry is None or entry[0] != item:
            raise ValueError("hybrid item differs from the pinned graph projection")
        record = entry[1]
        return record, tuple(self.evidence[key] for key in record.evidence_ids)


@dataclass(frozen=True)
class GraphHybridIndexer:
    """Configured graph projection and hybrid backend; runtime dependencies are injected."""

    config: IndexerConfig
    backend: type[HybridIndex]
    embedder: EmbeddingModel
    text_projection: GraphTextProjection | None = None

    def __post_init__(self) -> None:
        if (self.config.projection == DEFAULT_PROJECTION) != (self.text_projection is None):
            raise ValueError(
                "supply an explicitly versioned projection spec with a custom projector"
            )

    def prepare(self, reader: KnowledgeReader) -> PreparedGraphIndex:
        context = _read(reader)
        projected = _project_with_text(context, self.text_projection)
        identity = IndexIdentity(
            scope_fingerprint=context.request.scope.fingerprint,
            projection_fingerprint=json_fingerprint(
                [
                    _PROJECTION,
                    context.fingerprint,
                    [item.model_dump(mode="json") for item, _ in projected.values()],
                ]
            ),
            dimension=self.config.dimension,
            embedding_fingerprint=self.config.embedding_fingerprint,
            vector_search=self.config.vector_search,
            configuration=self.config,
        )
        return PreparedGraphIndex(identity, projected, {r.evidence_id: r for r in context.evidence})

    def build(self, path: Path, prepared: PreparedGraphIndex, ledger: BudgetLedger) -> None:
        self._check(prepared)
        self.backend.build(
            path,
            prepared.identity,
            [item for item, _ in prepared.projected.values()],
            BudgetedEmbeddings(self.embedder, ledger),
        )

    def open(self, path: Path, prepared: PreparedGraphIndex, ledger: BudgetLedger) -> HybridIndex:
        self._check(prepared)
        return self.backend.open(path, prepared.identity, BudgetedEmbeddings(self.embedder, ledger))

    def _check(self, prepared: PreparedGraphIndex) -> None:
        if prepared.identity.configuration != self.config:
            raise ValueError("prepared graph configuration differs from the indexer")

    def search(
        self,
        index: HybridIndex,
        prepared: PreparedGraphIndex,
        query: str,
        *,
        top_k: int = 10,
        mode: SearchMode = "hybrid",
        kind: ItemKind | None = None,
        metadata_filter: MetadataFilter | None = None,
        candidate_k: int | None = None,
    ) -> tuple[GraphSearchHit, ...]:
        self._check(prepared)
        hits = index.search(
            query,
            top_k=top_k,
            mode=mode,
            kind=kind,
            metadata_filter=metadata_filter,
            candidate_k=candidate_k,
        )
        resolved = []
        for hit in hits:
            record, evidence = prepared.resolve(hit.item)
            resolved.append(
                GraphSearchHit(
                    VectorReference(
                        generation_id=prepared.identity.generation_id, item_id=hit.item.item_id
                    ),
                    record,
                    evidence,
                    hit.score,
                    hit.lexical_rank,
                    hit.vector_rank,
                )
            )
        return tuple(resolved)
