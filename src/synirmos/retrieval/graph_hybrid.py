"""Bounded projection and hit resolution through a trusted, borrowed graph reader."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..core.budgets import BudgetLedger
from ..core.context import ContextRequest, ContextResult, EvidenceRecord, ResultStatus
from ..core.contracts import contract_id, json_fingerprint
from ..core.graph import ApprovalStatus, EntityRecord, RelationshipRecord
from ..core.models import CoverageGap, CoverageStatus
from ..core.ports.knowledge import KnowledgeReader
from ..embeddings.budgeted import BudgetedEmbeddings
from ..embeddings.hybrid import (
    EmbeddingModel,
    HybridIndex,
    IndexIdentity,
    IndexItem,
    ItemKind,
    MetadataFilter,
    SearchMode,
    VectorSearch,
)

GraphRecord = EntityRecord | RelationshipRecord
_PROJECTION = "graph-hybrid-v1"


@dataclass(frozen=True)
class GraphIndexText:
    lexical: str
    embedding: str | None = None


# Trusted pure policy: derive text only from the admitted context. No hidden I/O.
GraphTextProjection = Callable[[ContextResult, GraphRecord, str], GraphIndexText]


@dataclass(frozen=True)
class GraphSearchHit:
    record: GraphRecord
    evidence: tuple[EvidenceRecord, ...]
    score: float
    lexical_rank: int | None
    vector_rank: int | None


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
            "graph_id": edge.relationship_id,
            "graph_version": edge.version_id,
            "predicate_id": edge.predicate_id,
            "source_id": edge.source_id,
            "target_id": edge.target_id,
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


def _identity(
    context: ContextResult,
    projected: dict[str, tuple[IndexItem, GraphRecord]],
    *,
    dimension: int,
    embedding_fingerprint: str,
    vector_search: VectorSearch,
) -> IndexIdentity:
    return IndexIdentity(
        scope_fingerprint=context.request.scope.fingerprint,
        projection_fingerprint=json_fingerprint(
            [
                _PROJECTION,
                context.fingerprint,
                [item.model_dump(mode="json") for item, _ in projected.values()],
            ]
        ),
        dimension=dimension,
        embedding_fingerprint=embedding_fingerprint,
        vector_search=vector_search,
    )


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


def build_graph_hybrid_index(
    path: Path,
    *,
    reader: KnowledgeReader,
    backend: type[HybridIndex],
    embedder: EmbeddingModel,
    embedding_fingerprint: str,
    dimension: int,
    ledger: BudgetLedger,
    vector_search: VectorSearch = "exact",
    text_projection: GraphTextProjection | None = None,
) -> IndexIdentity:
    """Build a new sidecar from one admitted graph read, under the shared ledger."""
    context = _read(reader)
    projected = _project_with_text(context, text_projection)
    identity = _identity(
        context,
        projected,
        dimension=dimension,
        embedding_fingerprint=embedding_fingerprint,
        vector_search=vector_search,
    )
    backend.build(
        path,
        identity,
        [item for item, _ in projected.values()],
        BudgetedEmbeddings(embedder, ledger),
    )
    return identity


def search_graph_hybrid_index(
    path: Path,
    query: str,
    *,
    reader: KnowledgeReader,
    backend: type[HybridIndex],
    embedder: EmbeddingModel,
    embedding_fingerprint: str,
    dimension: int,
    ledger: BudgetLedger,
    top_k: int = 10,
    mode: SearchMode = "hybrid",
    kind: ItemKind | None = None,
    metadata_filter: MetadataFilter | None = None,
    candidate_k: int | None = None,
    vector_search: VectorSearch = "exact",
    text_projection: GraphTextProjection | None = None,
) -> tuple[GraphSearchHit, ...]:
    """Revalidate generation and return authoritative records/evidence, not sidecar data."""
    context = _read(reader)
    projected = _project_with_text(context, text_projection)
    identity = _identity(
        context,
        projected,
        dimension=dimension,
        embedding_fingerprint=embedding_fingerprint,
        vector_search=vector_search,
    )
    evidence = {record.evidence_id: record for record in context.evidence}
    index = backend.open(path, identity, BudgetedEmbeddings(embedder, ledger))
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
        entry = projected.get(hit.item.item_id)
        if entry is None or entry[0] != hit.item:
            raise ValueError("hybrid hit differs from the pinned graph projection")
        record = entry[1]
        resolved.append(
            GraphSearchHit(
                record,
                tuple(evidence[key] for key in record.evidence_ids),
                hit.score,
                hit.lexical_rank,
                hit.vector_rank,
            )
        )
    return tuple(resolved)
