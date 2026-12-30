"""Bounded projection and hit resolution through a trusted, borrowed graph reader."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from ..core.budgets import BudgetLedger
from ..core.context import (
    ContextRequest,
    ContextResult,
    EvidenceRecord,
    ResultStatus,
    record_canonical_bytes,
)
from ..core.contracts import ArtifactSpec, canonical_json, contract_id, json_fingerprint
from ..core.extraction import ClaimPolarity
from ..core.graph import EntityRecord, ReadView, RelationshipRecord
from ..core.limits import ReadLimitError, ReadUsage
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
from .ranking import humanize_term

GraphRecord = EntityRecord | RelationshipRecord
_PROJECTION = "graph-hybrid-v6"
DEFAULT_PROJECTION = ArtifactSpec(
    implementation="synirmos.retrieval.graph_hybrid:default",
    implementation_version="6",
    config_fingerprint=json_fingerprint({}),
)
_RESERVED_META_KEYS: frozenset[str] = frozenset(
    {
        "record_type",
        "graph_id",
        "graph_version",
        "labels",
        "evidence_ids",
        "source_id",
        "target_id",
        "predicate_id",
        "polarity",
        "epistemic_world",
        "holder_agent_id",
        "owner_id",
        "class_id",
        "equivalent_ids",
        "identity_decision_ids",
        "text",
        "quote",
        "locator",
        "revision_id",
        "text_origin",
        "encoding",
    }
)
_MULTI_VALUE_KEYS: tuple[str, ...] = ("project", "repository")
_SCALAR_PROPAGATED_KEYS: tuple[str, ...] = ("path", "language", "author", "source_kind", "date")

_NON_DOMAIN_NODE_LABELS: frozenset[str] = frozenset(
    {
        "Document",
        "Section",
        "Evidence",
        "OntologyRelease",
        "OntologyClass",
        "OntologyProperty",
        "OntologyArtifact",
        "OntologyBundle",
        "OntologyBundleChunk",
        "ReviewedSameAs",
        "ReviewedSynthesis",
        "RulePack",
        "WorldAccessibility",
        "EnrichmentObservation",
        "LocalOntologyDefinition",
        "LocalOntologyDefinitionChunk",
    }
)
_STRUCTURAL_PREDICATES: frozenset[str] = frozenset({"PART_OF", "NEXT_CHUNK"})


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
    source_id: str | None = None
    target_id: str | None = None
    predicate_id: str | None = None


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

    def __init__(
        self,
        result: ContextResult | None,
        *,
        message: str | None = None,
        usage: ReadUsage | None = None,
    ) -> None:
        detail = (
            message
            if message is not None
            else (
                f"Graph read returned {result.status}"
                if result is not None
                else "Graph read returned no complete selection"
            )
        )
        self.gaps = (result.gaps if result is not None and result.gaps else None) or (
            CoverageGap(
                code="graph_hybrid_incomplete",
                source="graph_hybrid",
                status=CoverageStatus.UNAVAILABLE,
                message=detail,
            ),
        )
        self.usage = (
            usage if usage is not None else (result.usage if result is not None else ReadUsage())
        )
        super().__init__("hybrid indexing requires a complete, gap-free graph selection")


@dataclass(frozen=True)
class _AdmittedGraph:
    scope: ReadView
    base_request: ContextRequest
    provider: ArtifactSpec
    entities: tuple[EntityRecord, ...]
    relationships: tuple[RelationshipRecord, ...]
    evidence: tuple[EvidenceRecord, ...]
    single_context: ContextResult | None


def _merge_page_records(
    page: ContextResult,
    entities_by_id: dict[str, EntityRecord],
    relationships_by_id: dict[str, RelationshipRecord],
    evidence_by_id: dict[str, EvidenceRecord],
) -> None:
    for entity in page.entities:
        prev = entities_by_id.get(entity.entity_id)
        if prev is not None and prev != entity:
            raise ValueError(
                f"conflicting entity payload for {entity.entity_id!r} across same-pin pages"
            )
        entities_by_id[entity.entity_id] = entity
    for rel in page.relationships:
        prev = relationships_by_id.get(rel.relationship_id)
        if prev is not None and prev != rel:
            raise ValueError(
                f"conflicting relationship payload for {rel.relationship_id!r} across same-pin pages"
            )
        relationships_by_id[rel.relationship_id] = rel
    for ev in page.evidence:
        prev = evidence_by_id.get(ev.evidence_id)
        if prev is not None and prev != ev:
            raise ValueError(
                f"conflicting evidence payload for {ev.evidence_id!r} across same-pin pages"
            )
        evidence_by_id[ev.evidence_id] = ev


def _read_all(reader: KnowledgeReader) -> _AdmittedGraph:
    scope = reader.scope
    base_request = ContextRequest(subject_id=_PROJECTION, scope=scope)

    entities_by_id: dict[str, EntityRecord] = {}
    relationships_by_id: dict[str, RelationshipRecord] = {}
    evidence_by_id: dict[str, EvidenceRecord] = {}
    seen_continuations: set[str] = set()

    expected_request = base_request
    first_page: ContextResult | None = None
    last_page: ContextResult | None = None
    total_usage: ReadUsage | None = None
    page_count = 0

    def _consume(page: ContextResult) -> bool:
        nonlocal expected_request, first_page, last_page, total_usage, page_count
        page_count += 1
        if page.request != expected_request:
            raise ValueError("graph hybrid reader returned a different request/scope")
        if first_page is None:
            first_page = page
        elif page.provider != first_page.provider:
            raise ValueError("graph hybrid reader changed provider across pages")
        last_page = page
        total_usage = page.usage if total_usage is None else total_usage.add(page.usage)
        if page.gaps:
            raise GraphHybridUnavailable(page, usage=total_usage)
        if page.status == ResultStatus.COMPLETE:
            if page.continuation is not None:
                raise GraphHybridUnavailable(page, usage=total_usage)
            if page_count > 1:
                _merge_page_records(page, entities_by_id, relationships_by_id, evidence_by_id)
            return True
        if page.status == ResultStatus.TRUNCATED and page.continuation is not None:
            if page.continuation in seen_continuations:
                raise GraphHybridUnavailable(page, usage=total_usage)
            seen_continuations.add(page.continuation)
            _merge_page_records(page, entities_by_id, relationships_by_id, evidence_by_id)
            expected_request = base_request.model_copy(update={"continuation": page.continuation})
            return False
        raise GraphHybridUnavailable(page, usage=total_usage)

    try:
        while not _consume(reader.read(expected_request)):
            pass
    except ReadLimitError as exc:
        raise GraphHybridUnavailable(
            last_page,
            message=str(exc),
            usage=total_usage if total_usage is not None else exc.usage,
        ) from exc

    if last_page is None or first_page is None or last_page.status != ResultStatus.COMPLETE:
        raise GraphHybridUnavailable(last_page, usage=total_usage)

    if page_count == 1:
        return _AdmittedGraph(
            scope=scope,
            base_request=base_request,
            provider=first_page.provider,
            entities=first_page.entities,
            relationships=first_page.relationships,
            evidence=first_page.evidence,
            single_context=first_page,
        )
    return _AdmittedGraph(
        scope=scope,
        base_request=base_request,
        provider=first_page.provider,
        entities=tuple(entities_by_id[k] for k in sorted(entities_by_id)),
        relationships=tuple(relationships_by_id[k] for k in sorted(relationships_by_id)),
        evidence=tuple(evidence_by_id[k] for k in sorted(evidence_by_id)),
        single_context=None,
    )


def _text_fields(record: GraphRecord, *fields: str) -> list[str]:
    props = record.properties.to_dict()
    return [value for key in fields if isinstance(value := props.get(key), str) and value.strip()]


def _same_as_groups(
    entities: tuple[EntityRecord, ...],
) -> tuple[dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
    """Compute per-entity ReviewedSameAs peer IDs and decision record IDs."""
    parent: dict[str, str] = {}
    decisions_by_pair: list[tuple[str, str, str]] = []

    def find(node: str) -> str:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for entity in entities:
        if "ReviewedSameAs" not in entity.labels:
            continue
        raw = entity.properties.to_dict().get("decision")
        if not isinstance(raw, dict):
            continue
        left, right = raw.get("left_id"), raw.get("right_id")
        if isinstance(left, str) and isinstance(right, str) and left and right:
            decisions_by_pair.append((left, right, entity.entity_id))
            rl, rr = find(left), find(right)
            if rl != rr:
                if rl < rr:
                    parent[rr] = rl
                else:
                    parent[rl] = rr

    if not decisions_by_pair:
        return {}, {}

    members_by_root: dict[str, set[str]] = {}
    decision_ids_by_root: dict[str, set[str]] = {}
    for left, right, dec_id in decisions_by_pair:
        root = find(left)
        members_by_root.setdefault(root, set()).update((left, right))
        decision_ids_by_root.setdefault(root, set()).add(dec_id)

    peers: dict[str, tuple[str, ...]] = {}
    decision_ids: dict[str, tuple[str, ...]] = {}
    for root, members in members_by_root.items():
        dec_tuple = tuple(sorted(decision_ids_by_root.get(root, ())))
        for member in members:
            others = tuple(sorted(m for m in members if m != member))
            if others:
                peers[member] = others
                decision_ids[member] = dec_tuple
    return peers, decision_ids


def _add_multi(target: set[str], value: object) -> None:
    if isinstance(value, str) and value.strip():
        target.add(value)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            if isinstance(item, str) and item.strip():
                target.add(item)


def _first_scalar(sources: list[dict], *keys: str) -> str | None:
    for src in sources:
        for key in keys:
            val = src.get(key)
            if isinstance(val, str) and val.strip():
                return val
    return None


def _owner_property_chain(
    record_id: str,
    props_by_id: dict[str, dict],
    parent_by_child: dict[str, str],
) -> list[dict]:
    chain: list[dict] = []
    seen: set[str] = set()
    curr = parent_by_child.get(record_id)
    while curr and curr not in seen and len(chain) < 6:
        seen.add(curr)
        props = props_by_id.get(curr)
        if props is None:
            break
        chain.append(props)
        curr = parent_by_child.get(curr)
    return chain


def record_filter_metadata(
    record: GraphRecord,
    evidence_by_id: dict[str, EvidenceRecord],
    *,
    owner_props: list[dict] | None = None,
    record_props: dict | None = None,
    evidence_props_by_id: dict[str, dict] | None = None,
) -> dict[str, object]:
    """Compute unified filterable metadata for a graph entity, chunk, or relationship."""
    props = record.properties.to_dict() if record_props is None else record_props
    if evidence_props_by_id is not None:
        ev_props = [
            ep
            for ev_id in record.evidence_ids
            if (ep := evidence_props_by_id.get(ev_id)) is not None
        ]
    else:
        ev_props = [
            ev.properties.to_dict()
            for ev_id in record.evidence_ids
            if (ev := evidence_by_id.get(ev_id)) is not None
        ]
    sources = [props, *(owner_props or ()), *ev_props]
    meta: dict[str, object] = {}

    # Preserve extra metadata from record & evidence without clobbering reserved fields.
    for src in reversed(sources):
        for key, val in src.items():
            if key not in _RESERVED_META_KEYS and key not in _MULTI_VALUE_KEYS:
                if isinstance(val, (str, int, float, bool)) or (
                    isinstance(val, list)
                    and all(isinstance(x, (str, int, float, bool)) for x in val)
                ):
                    meta[key] = val

    # Multi-owner list fields (e.g. shared entities across Apollo + Hermes).
    for field in _MULTI_VALUE_KEYS:
        vals: set[str] = set()
        for src in sources:
            _add_multi(vals, src.get(field))
        if vals:
            meta[field] = sorted(vals)

    # Scalar typed fields.
    if (path := _first_scalar(sources, "path")) is not None:
        meta["path"] = path
    if (lang := _first_scalar(sources, "language")) is not None:
        meta["language"] = lang
    if (author := _first_scalar(sources, "author")) is not None:
        meta["author"] = author
    if (sk := _first_scalar(sources, "source_kind", "kind")) is not None:
        meta["source_kind"] = sk
    date_val = _first_scalar(sources, "date") or record.visibility.timing.valid.start.isoformat()
    meta["date"] = date_val

    ev_sources = {
        s for ep in ev_props if isinstance(s := ep.get("source_instance"), str) and s.strip()
    }
    meta["source_instance"] = (
        next(iter(ev_sources)) if len(ev_sources) == 1 else record.visibility.source_instance
    )

    if isinstance(record, EntityRecord):
        meta["labels"] = list(record.labels)
        ont_cls = props.get("ontology_class") or props.get("class_id")
        if isinstance(ont_cls, str) and ont_cls.strip():
            meta["ontology_class"] = ont_cls
    else:
        meta["predicate"] = record.predicate_id
    return meta


def evidence_filter_metadata(
    evidence: EvidenceRecord,
    *,
    owner_props: dict | None = None,
) -> dict[str, object]:
    """Compute filterable metadata for one individual EvidenceRecord (support-level isolation)."""
    props = evidence.properties.to_dict()
    sources = [props, *((owner_props,) if owner_props else ())]
    meta: dict[str, object] = {}
    for src in reversed(sources):
        for key, val in src.items():
            if key not in _RESERVED_META_KEYS and key not in _MULTI_VALUE_KEYS:
                if isinstance(val, (str, int, float, bool)) or (
                    isinstance(val, list)
                    and all(isinstance(x, (str, int, float, bool)) for x in val)
                ):
                    meta[key] = val
    for field in _MULTI_VALUE_KEYS:
        vals: set[str] = set()
        for src in sources:
            _add_multi(vals, src.get(field))
        if vals:
            meta[field] = sorted(vals)
    if (path := _first_scalar(sources, "path")) is not None:
        meta["path"] = path
    if (lang := _first_scalar(sources, "language")) is not None:
        meta["language"] = lang
    if (author := _first_scalar(sources, "author")) is not None:
        meta["author"] = author
    if (sk := _first_scalar(sources, "source_kind", "kind")) is not None:
        meta["source_kind"] = sk
    meta["date"] = (
        _first_scalar(sources, "date") or evidence.visibility.timing.valid.start.isoformat()
    )
    meta["source_instance"] = str(
        props.get("source_instance") or evidence.visibility.source_instance
    )
    return meta


def _project_records(
    entity_records: tuple[EntityRecord, ...],
    relationship_records: tuple[RelationshipRecord, ...],
    evidence_records: tuple[EvidenceRecord, ...],
    *,
    include_equivalence: bool = False,
) -> dict[str, tuple[IndexItem, GraphRecord]]:
    entities = {entity.entity_id: entity for entity in entity_records}
    props_by_id = {entity.entity_id: entity.properties.to_dict() for entity in entity_records}
    evidence_by_id = {ev.evidence_id: ev for ev in evidence_records}
    ev_props_by_id = {ev.evidence_id: ev.properties.to_dict() for ev in evidence_records}
    same_as_peers, same_as_decisions = (
        _same_as_groups(entity_records) if include_equivalence else ({}, {})
    )
    parent_by_child: dict[str, str] = {}
    for entity in entity_records:
        owner = props_by_id[entity.entity_id].get("owner")
        if isinstance(owner, str) and owner in entities:
            parent_by_child[entity.entity_id] = owner
    for edge in relationship_records:
        if edge.predicate_id in {"DEFINES", "CONTAINS"} and edge.target_id not in parent_by_child:
            parent_by_child[edge.target_id] = edge.source_id
        elif edge.predicate_id in {"PART_OF", "OF_FILE"} and edge.source_id not in parent_by_child:
            parent_by_child[edge.source_id] = edge.target_id

    projected: dict[str, tuple[IndexItem, GraphRecord]] = {}
    projected_node_ids: set[str] = set()

    for entity in entity_records:
        is_chunk = "Chunk" in entity.labels
        if not is_chunk and any(label in _NON_DOMAIN_NODE_LABELS for label in entity.labels):
            continue
        kind = "chunk" if is_chunk else "entity"
        e_props = props_by_id[entity.entity_id]
        field_names = (
            ("text",)
            if kind == "chunk"
            else ("name", "qualname", "path", "class_id", "description")
        )
        fields = [
            val for fn in field_names if isinstance(val := e_props.get(fn), str) and val.strip()
        ]
        peers = same_as_peers.get(entity.entity_id, ())
        key = contract_id("hybrid-item", "node", entity.entity_id)
        owner_chain = _owner_property_chain(entity.entity_id, props_by_id, parent_by_child)
        metadata: dict[str, object] = {
            **record_filter_metadata(
                entity,
                evidence_by_id,
                owner_props=owner_chain,
                record_props=e_props,
                evidence_props_by_id=ev_props_by_id,
            ),
            "record_type": kind,
            "graph_id": entity.entity_id,
            "graph_version": entity.version_id,
            "labels": list(entity.labels),
            "evidence_ids": list(entity.evidence_ids),
        }
        if kind == "chunk":
            owner = e_props.get("owner")
            if isinstance(owner, str) and owner:
                metadata["owner_id"] = owner
        if kind == "entity":
            class_id = e_props.get("class_id")
            if isinstance(class_id, str) and class_id:
                metadata["class_id"] = class_id
                class_label = humanize_term(class_id)
                if class_label and class_label not in fields:
                    fields.append(class_label)
            if peers:
                metadata["equivalent_ids"] = list(peers)
                metadata["identity_decision_ids"] = list(
                    same_as_decisions.get(entity.entity_id, ())
                )
        text = "\n".join([*fields, *entity.labels]) or entity.entity_id
        projected[key] = (IndexItem(item_id=key, kind=kind, text=text, metadata=metadata), entity)
        projected_node_ids.add(entity.entity_id)

    for edge in relationship_records:
        if edge.predicate_id in _STRUCTURAL_PREDICATES:
            continue
        if edge.source_id not in projected_node_ids or edge.target_id not in projected_node_ids:
            continue
        source = entities[edge.source_id]
        target = entities[edge.target_id]
        src_props = props_by_id[edge.source_id]
        tgt_props = props_by_id[edge.target_id]
        source_label = next(
            (
                v
                for k in ("name", "qualname", "path")
                if isinstance(v := src_props.get(k), str) and v.strip()
            ),
            source.entity_id,
        )
        target_label = next(
            (
                v
                for k in ("name", "qualname", "path")
                if isinstance(v := tgt_props.get(k), str) and v.strip()
            ),
            target.entity_id,
        )
        pred_label = humanize_term(edge.predicate_id) or edge.predicate_id
        key = contract_id("hybrid-item", "edge", edge.relationship_id)
        edge_props = edge.properties.to_dict()
        metadata = {
            **record_filter_metadata(
                edge,
                evidence_by_id,
                record_props=edge_props,
                evidence_props_by_id=ev_props_by_id,
            ),
            "record_type": "relation",
            "graph_id": edge.relationship_id,
            "graph_version": edge.version_id,
            "predicate_id": edge.predicate_id,
            "predicate": edge.predicate_id,
            "source_id": edge.source_id,
            "target_id": edge.target_id,
            "polarity": edge_props.get("polarity", ClaimPolarity.POSITIVE.value),
            "epistemic_world": edge_props.get("epistemic_world", "world"),
            "holder_agent_id": edge_props.get("holder_agent_id"),
            "evidence_ids": list(edge.evidence_ids),
        }
        extra_edge_fields = [
            v
            for k in ("polarity", "description")
            if isinstance(v := edge_props.get(k), str) and v.strip()
        ]
        text = "\n".join(
            [
                f"{source_label} {pred_label} {target_label}",
                edge.predicate_id,
                *extra_edge_fields,
            ]
        )
        projected[key] = (
            IndexItem(item_id=key, kind="relation", text=text, metadata=metadata),
            edge,
        )
    return projected


def _project(
    context: ContextResult, *, include_equivalence: bool = False
) -> dict[str, tuple[IndexItem, GraphRecord]]:
    return _project_records(
        context.entities,
        context.relationships,
        context.evidence,
        include_equivalence=include_equivalence,
    )


def _update_digest(digest, part: bytes) -> None:
    digest.update(f"{len(part)}\n".encode("ascii"))
    digest.update(part)


def _paged_projection_fingerprint(
    base_request: ContextRequest,
    provider: ArtifactSpec,
    entities: tuple[EntityRecord, ...],
    relationships: tuple[RelationshipRecord, ...],
    evidence: tuple[EvidenceRecord, ...],
    items: Iterable[IndexItem],
) -> str:
    digest = sha256()
    _update_digest(digest, b"synirmos:graph-hybrid-paged:v1")
    _update_digest(digest, _PROJECTION.encode("utf-8"))
    _update_digest(digest, canonical_json(base_request.model_dump(mode="json")).encode("utf-8"))
    _update_digest(digest, provider.fingerprint.encode("utf-8"))
    for label, group in (
        (b"entities", entities),
        (b"relationships", relationships),
        (b"evidence", evidence),
    ):
        _update_digest(digest, label)
        _update_digest(digest, str(len(group)).encode("ascii"))
        for record in group:
            _update_digest(digest, record_canonical_bytes(record))
    _update_digest(digest, b"items")
    count = 0
    for item in items:
        count += 1
        _update_digest(digest, canonical_json(item.model_dump(mode="json")).encode("utf-8"))
    _update_digest(digest, str(count).encode("ascii"))
    return "sha256:" + digest.hexdigest()


def _project_with_text(
    admitted: _AdmittedGraph,
    text_projection: GraphTextProjection | None,
    *,
    include_equivalence: bool = False,
):
    if text_projection is not None and admitted.single_context is None:
        raise GraphHybridUnavailable(
            None,
            message="custom text_projection requires a single complete ContextResult",
        )
    projected = _project_records(
        admitted.entities,
        admitted.relationships,
        admitted.evidence,
        include_equivalence=include_equivalence,
    )
    if text_projection is not None:
        assert admitted.single_context is not None
        for key, (item, record) in projected.items():
            text = text_projection(admitted.single_context, record, item.text)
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
    include_equivalence: bool = False

    def __post_init__(self) -> None:
        if (self.config.projection == DEFAULT_PROJECTION) != (self.text_projection is None):
            raise ValueError(
                "supply an explicitly versioned projection spec with a custom projector"
            )

    def _prepare_core(
        self, reader: KnowledgeReader
    ) -> tuple[IndexIdentity, dict[str, tuple[IndexItem, GraphRecord]], tuple[EvidenceRecord, ...]]:
        admitted = _read_all(reader)
        projected = _project_with_text(
            admitted, self.text_projection, include_equivalence=self.include_equivalence
        )
        if admitted.single_context is not None:
            projection_fp = json_fingerprint(
                [
                    _PROJECTION,
                    admitted.single_context.fingerprint,
                    [item.model_dump(mode="json") for item, _ in projected.values()],
                ]
            )
        else:
            projection_fp = _paged_projection_fingerprint(
                admitted.base_request,
                admitted.provider,
                admitted.entities,
                admitted.relationships,
                admitted.evidence,
                (item for item, _ in projected.values()),
            )
        identity = IndexIdentity(
            scope_fingerprint=admitted.scope.fingerprint,
            projection_fingerprint=projection_fp,
            dimension=self.config.dimension,
            embedding_fingerprint=self.config.embedding_fingerprint,
            vector_search=self.config.vector_search,
            configuration=self.config,
        )
        return identity, projected, admitted.evidence

    def prepare(self, reader: KnowledgeReader) -> PreparedGraphIndex:
        identity, projected, evidence = self._prepare_core(reader)
        return PreparedGraphIndex(identity, projected, {r.evidence_id: r for r in evidence})

    def prepare_items(self, reader: KnowledgeReader) -> tuple[IndexIdentity, list[IndexItem]]:
        """Project admitted records into IndexItems without retaining full graph payloads."""
        identity, projected, _evidence = self._prepare_core(reader)
        return identity, [item for item, _ in projected.values()]

    def build(
        self,
        path: Path,
        prepared: PreparedGraphIndex,
        ledger: BudgetLedger,
        *,
        precomputed_vectors: dict[str, list[float]] | None = None,
    ) -> None:
        self._check(prepared)
        kwargs = {"precomputed_vectors": precomputed_vectors} if precomputed_vectors else {}
        self.backend.build(
            path,
            prepared.identity,
            [item for item, _ in prepared.projected.values()],
            BudgetedEmbeddings(self.embedder, ledger),
            **kwargs,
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
