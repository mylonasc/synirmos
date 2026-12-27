"""Lexical Document→Section→Chunk projection into the neutral write path."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import TypeVar

from ...core.context import EvidenceRecord
from ...core.contracts import contract_id, json_fingerprint
from ...core.documents import ChunkOccurrence, DocumentRevision
from ...core.graph import (
    ApprovalStatus,
    EntityValue,
    EntityWrite,
    GraphProfile,
    Properties,
    RelationshipValue,
    RelationshipWrite,
    VersionIntent,
    Visibility,
    WriteContext,
)
from ...core.parsing import ParsedDocument
from ..batches import MappingItem
from ..document import NEXT_CHUNK, PART_OF, document_profile
from .evidence import EvidenceMapper

T = TypeVar("T", EntityValue, RelationshipValue)


def chunk_evidence_ids(chunks: Sequence[ChunkOccurrence]) -> dict[str, tuple[str, ...]]:
    return {
        chunk.occurrence_id: (contract_id("evidence", chunk.occurrence_id),) for chunk in chunks
    }


def project_chunk_evidence(revision, chunks, data, visibility, evidence_ids, *, metadata=None):
    mapper = EvidenceMapper()
    extra = dict(metadata) if metadata else {}
    for chunk in chunks:
        yield mapper.project(
            EvidenceRecord(
                evidence_id=evidence_ids[chunk.occurrence_id][0],
                version_id=contract_id("capture", chunk.occurrence_id, visibility.approval.value),
                visibility=visibility,
                span=chunk.span,
                properties=Properties(
                    {**extra, "quote": chunk.span.extract(data).decode(revision.encoding)}
                ),
            )
        )


@dataclass(frozen=True)
class DocumentMapper:
    """Map one parsed revision plus its chunks; no acquisition or persistence."""

    source_instance: str
    approval: ApprovalStatus = ApprovalStatus.PROPOSED
    profile: GraphProfile = field(default_factory=document_profile)

    @property
    def collection_id(self) -> str:
        return contract_id("collection", self.source_instance, "documents")

    def context(self, *, run_id: str, capture_id: str) -> WriteContext:
        return WriteContext(
            run_id=run_id,
            operation_id=contract_id(
                "operation", self.source_instance, self.profile.fingerprint, capture_id
            ),
            mapping=self.profile.mapping,
            profile_fingerprint=self.profile.fingerprint,
        )

    def project(
        self,
        revision: DocumentRevision,
        parsed: ParsedDocument,
        chunks: Sequence[ChunkOccurrence],
        data: bytes,
        *,
        chunk_evidence_ids: dict[str, tuple[str, ...]] | None = None,
    ) -> Iterator[MappingItem]:
        """Project one revision lazily; caller-supplied chunk evidence is linked verbatim.

        Preconditions are validated up front before returning the streaming
        iterator so invalid inputs fail before any write batch is emitted, while
        entities and edges stream without buffering the entire projection list.
        """
        if revision.revision_id != parsed.revision_id or revision.content != parsed.content:
            raise ValueError("Parsed document must bind this exact revision")
        if revision.document.key.source_instance != self.source_instance:
            raise ValueError("Revision belongs to another source instance")
        revision.content.verify(data)
        chunk_tuple = tuple(chunks)
        for chunk in chunk_tuple:
            if chunk.span.revision_id != revision.revision_id:
                raise ValueError("Chunk occurrence must bind this exact revision")
            chunk.span.extract(data)
        return self._project(
            revision,
            parsed,
            chunk_tuple,
            data,
            chunk_evidence_ids or {},
        )

    def _project(
        self,
        revision: DocumentRevision,
        parsed: ParsedDocument,
        chunks: tuple[ChunkOccurrence, ...],
        data: bytes,
        chunk_evidence_ids: dict[str, tuple[str, ...]],
    ) -> Iterator[MappingItem]:
        timing = revision.timing
        visibility = Visibility(
            source_instance=self.source_instance,
            collection_ids=(self.collection_id,),
            approval=self.approval,
            timing=timing,
        )
        doc_id = revision.document.document_id
        yield self._write(
            EntityValue(
                entity_id=doc_id,
                labels=("Document",),
                properties=Properties(
                    {
                        "title": revision.document.title,
                        "kind": revision.document.kind,
                        "media_type": revision.media_type,
                        "revision_id": revision.revision_id,
                        "content_digest": revision.content.digest,
                        "byte_length": revision.content.byte_length,
                        "parser_implementation": parsed.parser.implementation,
                        "parser_version": parsed.parser.implementation_version,
                        "parser_fingerprint": parsed.parser.fingerprint,
                        **(
                            {"supersedes_revision_id": revision.supersedes_revision_id}
                            if revision.supersedes_revision_id
                            else {}
                        ),
                    }
                ),
                visibility=visibility,
                evidence_ids=revision.evidence_ids,
            )
        )
        section_ids = [
            contract_id("section", revision.revision_id, str(section.ordinal))
            for section in parsed.sections
        ]
        for section_id, section in zip(section_ids, parsed.sections, strict=True):
            yield self._write(
                EntityValue(
                    entity_id=section_id,
                    labels=("Section",),
                    properties=Properties(
                        {
                            "ordinal": section.ordinal,
                            "heading": section.heading,
                            "slug": section.slug,
                            "level": section.level,
                            "span_start": section.span.start,
                            "span_end": section.span.end,
                            "parser_fingerprint": parsed.parser.fingerprint,
                        }
                    ),
                    visibility=visibility,
                    evidence_ids=revision.evidence_ids,
                )
            )
        for chunk in chunks:
            text = chunk.span.extract(data).decode(revision.encoding)
            properties = {
                "chunk_id": chunk.chunk.chunk_id,
                "revision_id": revision.revision_id,
                "span_start": chunk.span.start,
                "span_end": chunk.span.end,
                "text": text,
            }
            yield self._write(
                EntityValue(
                    entity_id=chunk.occurrence_id,
                    labels=("Chunk",),
                    properties=Properties(properties),
                    visibility=visibility,
                    evidence_ids=tuple(
                        chunk_evidence_ids.get(chunk.occurrence_id, revision.evidence_ids)
                    ),
                )
            )
        for section_id in section_ids:
            yield self._edge(section_id, PART_OF, doc_id, visibility)
        for chunk in chunks:
            parent = self._section_for(chunk.span.start, parsed, section_ids) or doc_id
            yield self._edge(chunk.occurrence_id, PART_OF, parent, visibility)
        for first, second in zip(chunks, chunks[1:], strict=False):
            yield self._edge(first.occurrence_id, NEXT_CHUNK, second.occurrence_id, visibility)

    def _section_for(self, offset: int, parsed: ParsedDocument, ids: list[str]) -> str | None:
        for section_id, section in zip(ids, parsed.sections, strict=True):
            if section.span.start <= offset < section.span.end:
                return section_id
        return None

    def _write(self, value: T) -> EntityWrite | RelationshipWrite:
        payload = value.model_dump(mode="json")
        intent = VersionIntent(
            version_key=contract_id(
                "intent", "document-mapper-v1", self.profile.fingerprint, json_fingerprint(payload)
            )
        )
        model = EntityWrite if isinstance(value, EntityValue) else RelationshipWrite
        return model.model_validate(payload | {"intent": intent})

    def _edge(
        self, source: str, predicate: str, target: str, visibility: Visibility
    ) -> RelationshipWrite:
        edge_id = contract_id("edge", source, predicate, target)
        return self._write(
            RelationshipValue(
                relationship_id=edge_id,
                predicate_id=predicate,
                source_id=source,
                target_id=target,
                properties=Properties({}),
                visibility=visibility,
                evidence_ids=(),
            )
        )
