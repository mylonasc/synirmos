"""Empty, in-memory and graph-delegating context providers without agent/storage ownership."""

from __future__ import annotations

from ..core.context import ContextRequest, ContextResult, EvidenceRecord
from ..core.contracts import ArtifactSpec, json_fingerprint
from ..core.graph import EntityRecord, RelationshipRecord
from ..core.limits import ReadCapabilities, ReadLimitError, ReadUsage
from ..core.paging import page_records, visible_winners, with_visible_evidence
from ..core.ports.knowledge import KnowledgeReader

__all__ = [
    "EMPTY_ARTIFACT",
    "EmptyContextProvider",
    "GraphContextProvider",
    "InMemoryContextProvider",
    "page_records",
    "with_visible_evidence",
]

EMPTY_ARTIFACT = ArtifactSpec(
    implementation="synirmos.context.providers:EmptyContextProvider",
    implementation_version="1",
    config_fingerprint=json_fingerprint({"empty": True}),
)


def _artifact(implementation: str, description: str, fingerprint_data: dict) -> ArtifactSpec:
    return ArtifactSpec(
        implementation=implementation,
        implementation_version="2",
        config_fingerprint=json_fingerprint({"description": description, **fingerprint_data}),
    )


class EmptyContextProvider:
    """Always empty COMPLETE; proves truncation is distinct from empty."""

    @property
    def artifact(self) -> ArtifactSpec:
        return EMPTY_ARTIFACT

    def select(
        self, request: ContextRequest, *, reader: KnowledgeReader | None = None
    ) -> ContextResult:
        if request.continuation is not None:
            raise ValueError("Continuation offset outside empty selection")
        return ContextResult.from_records(
            request=request, provider=self.artifact, candidates=0, read_bytes=0
        )


class InMemoryContextProvider:
    """Scope/query/limit filtering over caller-supplied records; no reader needed."""

    def __init__(
        self,
        entities: tuple[EntityRecord, ...] = (),
        relationships: tuple[RelationshipRecord, ...] = (),
        evidence: tuple[EvidenceRecord, ...] = (),
        *,
        description: str = "in-memory",
    ) -> None:
        self._entities = tuple(entities)
        self._relationships = tuple(relationships)
        self._evidence = tuple(evidence)
        records = {
            "entities": [e.model_dump(mode="json") for e in self._entities],
            "relationships": [r.model_dump(mode="json") for r in self._relationships],
            "evidence": [e.model_dump(mode="json") for e in self._evidence],
        }
        self._artifact = _artifact(
            "synirmos.context.providers:InMemoryContextProvider",
            description,
            records,
        )

    @property
    def artifact(self) -> ArtifactSpec:
        return self._artifact

    @property
    def capabilities(self) -> ReadCapabilities:
        return ReadCapabilities(candidate_limit=True)

    def select(
        self, request: ContextRequest, *, reader: KnowledgeReader | None = None
    ) -> ContextResult:
        scope = request.scope
        if scope.is_empty:
            if request.continuation is not None:
                raise ValueError("Continuation offset outside empty selection")
            return ContextResult.from_records(
                request=request, provider=self.artifact, candidates=0, read_bytes=0
            )
        self.capabilities.require(scope.limits)
        candidates = len(self._entities) + len(self._relationships) + len(self._evidence)
        # Admit the entire frozen corpus before selection. This bounds candidate
        # records, not repeated serialization, Python heap, CPU time or RSS.
        _admit_corpus(request, candidates)
        entities = _matching_entities(self._entities, request)
        entities, relationships = _matching_relationships(
            self._relationships, request, entities, all_entities=self._entities
        )
        entities, relationships, evidence, gaps = with_visible_evidence(
            entities, relationships, self._evidence, scope
        )
        return page_records(
            request,
            self.artifact,
            entities,
            relationships,
            evidence,
            candidates,
            gaps=gaps,
        )


def _matching_entities(entities, request) -> list:
    query = request.query
    kept = [
        e
        for e in visible_winners(entities, request.includes, "entity_id")
        if (query.entity_ids is None or e.entity_id in query.entity_ids)
        and request.admits_entity(e)
        and (not query.text or query.text.lower() in e.model_dump_json().lower())
    ]
    return sorted(kept, key=lambda e: e.entity_id)


def _matching_relationships(
    relationships, request, entities, *, all_entities=()
) -> tuple[list, list]:
    query = request.query
    matched_entities = {e.entity_id: e for e in entities}
    visible_rels = visible_winners(relationships, request.includes, "relationship_id")
    kept_rels = []
    if query.direction == "any":
        for r in visible_rels:
            if (
                (query.predicate_ids is None or r.predicate_id in query.predicate_ids)
                and request.admits_relationship(r)
                and (query.relationship_ids is None or r.relationship_id in query.relationship_ids)
                and (
                    query.entity_ids is None
                    or r.source_id in query.entity_ids
                    or r.target_id in query.entity_ids
                )
                and r.source_id in matched_entities
                and r.target_id in matched_entities
            ):
                kept_rels.append(r)
    else:
        by_id = {
            e.entity_id: e for e in visible_winners(all_entities, request.includes, "entity_id")
        }
        anchors = (
            set(matched_entities)
            if query.entity_ids is not None
            else ({request.subject_id} if request.subject_id in matched_entities else set())
        )
        for r in visible_rels:
            if (
                (query.predicate_ids is None or r.predicate_id in query.predicate_ids)
                and request.admits_relationship(r)
                and (query.relationship_ids is None or r.relationship_id in query.relationship_ids)
            ):
                if query.direction == "out":
                    if r.source_id not in anchors:
                        continue
                    peer_id = r.target_id
                else:
                    if r.target_id not in anchors:
                        continue
                    peer_id = r.source_id
                if peer_id in matched_entities:
                    kept_rels.append(r)
                elif query.entity_ids is not None:
                    peer = by_id.get(peer_id)
                    if peer is not None and request.admits_entity(peer):
                        matched_entities[peer_id] = peer
                        kept_rels.append(r)
    return (
        sorted(matched_entities.values(), key=lambda e: e.entity_id),
        sorted(kept_rels, key=lambda r: r.relationship_id),
    )


class GraphContextProvider:
    """Borrow a live reader with the identical scope; never broaden it."""

    def __init__(self, *, description: str = "graph") -> None:
        self._artifact = _artifact(
            "synirmos.context.providers:GraphContextProvider", description, {}
        )

    @property
    def artifact(self) -> ArtifactSpec:
        return self._artifact

    def select(
        self, request: ContextRequest, *, reader: KnowledgeReader | None = None
    ) -> ContextResult:
        if reader is None:
            raise ValueError("Graph provider requires a borrowed reader with the same scope")
        if reader.scope != request.scope:
            raise ValueError("Graph provider cannot broaden the borrowed reader scope")
        prefix = self.artifact.fingerprint + ":"
        inner_request = request
        if request.continuation is not None:
            if not request.continuation.startswith(prefix):
                raise ValueError("Continuation does not match this selection provider")
            inner_request = request.model_copy(
                update={"continuation": request.continuation[len(prefix) :]}
            )
        result = reader.read(inner_request)
        artifact = _artifact(
            self.artifact.implementation,
            "borrowed-selection",
            {"selector": self.artifact.fingerprint, "reader": result.provider.fingerprint},
        )
        return ContextResult.from_records(
            request=request,
            provider=artifact,
            entities=result.entities,
            relationships=result.relationships,
            evidence=result.evidence,
            status=result.status,
            continuation=None if result.continuation is None else prefix + result.continuation,
            gaps=result.gaps,
            candidates=result.usage.candidates,
            read_bytes=result.usage.read_bytes,
        )


def _admit_corpus(request, candidates):
    limit = request.scope.limits.max_candidates
    if limit is not None and candidates > limit:
        raise ReadLimitError(
            "candidates exceed max_candidates (corpus admission)",
            usage=ReadUsage(candidates=0, read_bytes=0),
        )
