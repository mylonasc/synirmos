"""Bounded atomic replacement of a local lexical document and its own evidence."""

from itertools import islice

from ..core.context import ContextRequest, KnowledgeQuery, ResultStatus
from ..core.contracts import ArtifactSpec, contract_id, json_fingerprint
from ..core.graph import (
    EntityWrite,
    GraphWriteBatch,
    RelationshipWrite,
    VersionIntent,
    WriteContext,
    WriteLimits,
    WriteOperation,
)
from ..parsing.chunking import ChunkingSettings, LangChainChunker
from ..parsing.text import TextParser
from .document import document_profile
from .errors import ReadIntegrityError
from .evidence import evidence_profile
from .mappings.document import DocumentMapper, chunk_evidence_ids, project_chunk_evidence
from .mappings.evidence import EvidenceMapper
from .profiles import compose_profiles

_MAPPER = ArtifactSpec(
    implementation="synirmos.storage.local_replacement",
    implementation_version="1",
    config_fingerprint=json_fingerprint("local-text-replacement-v1"),
)


def document_records(graph, reader, document_id, revision_id, *, limit):
    """Discover lexical IDs locally, then load and authenticate them at the scoped pin."""

    def select(query, **parameters):
        rows = graph.query_local(query, {**parameters, "limit": limit + 1}).records
        if len(rows) > limit:
            raise ValueError("Existing text exceeds the replacement record limit")
        return rows

    children = select(
        "MATCH (c)-[:PART_OF*1..2]->(d:Document) WHERE d.id = $doc "
        "RETURN DISTINCT c.id AS id LIMIT $limit",
        doc=document_id,
    )
    child_ids = {row["id"] for row in children}
    nodes = tuple(sorted(child_ids | {document_id}))
    parts = select(
        "MATCH (c)-[r:PART_OF]->(d) WHERE c.id IN $children AND d.id IN $nodes "
        "RETURN r.id AS id LIMIT $limit",
        children=sorted(child_ids),
        nodes=list(nodes),
    )
    links = select(
        "MATCH (c:Chunk)-[r:NEXT_CHUNK]->(d:Chunk) WHERE c.id IN $nodes AND d.id IN $nodes "
        "RETURN r.id AS id LIMIT $limit",
        nodes=list(nodes),
    )
    edges = tuple(sorted({row["id"] for row in (*parts, *links)}))
    result = reader.read(
        ContextRequest(
            scope=reader.scope,
            subject_id=document_id,
            query=KnowledgeQuery(entity_ids=nodes, relationship_ids=edges),
        )
    )
    if (
        result.status != ResultStatus.COMPLETE
        or result.gaps
        or {e.entity_id for e in result.entities} != set(nodes)
        or {r.relationship_id for r in result.relationships} != set(edges)
    ):
        raise ReadIntegrityError("Could not select the complete prior text in local scope")
    for record in result.entities:
        if record.labels == ("Section",) and record.entity_id in child_ids:
            props = record.properties.to_dict()
            if contract_id("section", revision_id, str(props.get("ordinal"))) == record.entity_id:
                continue
        expected = ("Document",) if record.entity_id == document_id else ("Chunk",)
        if (
            record.properties.to_dict().get("revision_id") != revision_id
            or record.labels != expected
        ):
            raise ReadIntegrityError("Lexical row does not belong to the prior revision")
    if any(item.span is None or item.span.revision_id != revision_id for item in result.evidence):
        raise ReadIntegrityError("Prior text references evidence outside its revision")
    return result


def lexical_projection(capture, visibility, *, limits):
    """Pure, bounded projection using the same parser, chunker and IDs as ingestion."""
    revision, data = capture.revision, capture.data
    parsed = TextParser().parse(revision, data)
    chunks = tuple(
        islice(LangChainChunker(ChunkingSettings()).chunk(revision, data), limits.max_records + 1)
    )
    if parsed.truncated or len(chunks) > limits.max_records:
        raise ValueError("Replacement does not admit partial or oversized text")
    evidence_ids = chunk_evidence_ids(chunks)
    mapper = DocumentMapper(visibility.source_instance, approval=visibility.approval)
    return (
        parsed,
        chunks,
        (
            *project_chunk_evidence(revision, chunks, data, visibility, evidence_ids),
            *mapper.project(revision, parsed, chunks, data, chunk_evidence_ids=evidence_ids),
        ),
    )


def replacement_batch(capture, visibility, prior, *, run_id, limits: WriteLimits):
    revision_id = capture.revision.revision_id
    parsed, chunks, writes = lexical_projection(capture, visibility, limits=limits)
    profile = compose_profiles(
        (document_profile(), evidence_profile()),
        profile_id="local-text-replacement",
        version="1",
        identity_version="local-text-replacement-v1",
        mapping=_MAPPER,
        allow_mixed_identity_versions=True,
    )

    def retire(record, identifier, model):
        payload = record.model_dump(mode="json", exclude={"version_id", "visibility", "intent"})
        return model(
            **payload,
            visibility=visibility,
            intent=VersionIntent(
                version_key=contract_id("local-replace", revision_id, identifier),
                operation=WriteOperation.RETRACT,
            ),
        )

    document_id = capture.revision.document.document_id
    old_nodes = [
        retire(e, e.entity_id, EntityWrite) for e in prior.entities if e.entity_id != document_id
    ]
    old_edges = [retire(e, e.relationship_id, RelationshipWrite) for e in prior.relationships]
    for evidence in prior.evidence:
        projected = EvidenceMapper().project(evidence)
        old_nodes.append(retire(projected, projected.entity_id, EntityWrite))
    context = WriteContext(
        run_id=run_id,
        operation_id=contract_id("local-replace", revision_id),
        profile_fingerprint=profile.fingerprint,
        mapping=profile.mapping,
    )
    batch = GraphWriteBatch(
        context=context,
        limits=limits,
        entities=(*old_nodes, *(r for r in writes if isinstance(r, EntityWrite))),
        relationships=(*old_edges, *(r for r in writes if isinstance(r, RelationshipWrite))),
    )
    return profile, batch, len(chunks), len(parsed.sections)
