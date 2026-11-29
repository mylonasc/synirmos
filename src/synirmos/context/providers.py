"""Empty, in-memory and graph-delegating context providers without agent/storage ownership."""

from __future__ import annotations

from ..core.context import ContextRequest, ContextResult, EvidenceRecord
from ..core.contracts import ArtifactSpec, json_fingerprint
from ..core.graph import EntityRecord, RelationshipRecord
from ..core.limits import ReadCapabilities
from ..core.ports.knowledge import KnowledgeReader

EMPTY_ARTIFACT = ArtifactSpec(
    implementation="synirmos.context.providers:EmptyContextProvider",
    implementation_version="1",
    config_fingerprint=json_fingerprint({"empty": True}),
)


def _artifact(implementation: str, description: str, fingerprint_data: dict) -> ArtifactSpec:
    return ArtifactSpec(
        implementation=implementation,
        implementation_version="1",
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
        return ContextResult.from_records(request=request, provider=self.artifact)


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
        self._artifact = _artifact(
            "synirmos.context.providers:InMemoryContextProvider",
            description,
            {
                "entities": sorted(e.version_id for e in entities),
                "relationships": sorted(r.version_id for r in relationships),
                "evidence": sorted(e.version_id for e in evidence),
            },
        )

    @property
    def artifact(self) -> ArtifactSpec:
        return self._artifact

    @property
    def capabilities(self) -> ReadCapabilities:
        return ReadCapabilities(candidate_limit=True, read_byte_limit=True)

    def select(
        self, request: ContextRequest, *, reader: KnowledgeReader | None = None
    ) -> ContextResult:
        scope = request.scope
        if scope.is_empty:
            return ContextResult.from_records(request=request, provider=self.artifact)
        self.capabilities.require(scope.limits)
        entities = _matching_entities(self._entities, scope, request)
        relationships = _matching_relationships(self._relationships, scope, request, entities)
        entities, relationships, evidence = _with_visible_evidence(
            entities, relationships, self._evidence, scope
        )
        candidates = len(self._entities) + len(self._relationships) + len(self._evidence)
        return page_records(request, self.artifact, entities, relationships, evidence, candidates)


def _matching_entities(entities, scope, request) -> list:
    query = request.query
    kept = [
        e
        for e in entities
        if scope.includes(e.visibility)
        and (query.entity_ids is None or e.entity_id in query.entity_ids)
        and (not query.text or query.text.lower() in e.model_dump_json().lower())
    ]
    return sorted(kept, key=lambda e: e.entity_id)


def _matching_relationships(relationships, scope, request, entities) -> list:
    query = request.query
    entity_ids = {e.entity_id for e in entities}
    kept = [
        r
        for r in relationships
        if scope.includes(r.visibility)
        and (query.predicate_ids is None or r.predicate_id in query.predicate_ids)
        and (
            query.entity_ids is None
            or r.source_id in query.entity_ids
            or r.target_id in query.entity_ids
        )
        and r.source_id in entity_ids
        and r.target_id in entity_ids
    ]
    return sorted(kept, key=lambda r: r.relationship_id)


def _with_visible_evidence(entities, relationships, evidence, scope):
    by_id = {e.evidence_id: e for e in evidence if scope.includes(e.visibility)}
    entities = [e for e in entities if set(e.evidence_ids) <= set(by_id)]
    entity_ids = {e.entity_id for e in entities}
    relationships = [
        r
        for r in relationships
        if r.source_id in entity_ids
        and r.target_id in entity_ids
        and set(r.evidence_ids) <= set(by_id)
    ]
    needed: set[str] = set()
    for item in (*entities, *relationships):
        needed.update(item.evidence_ids)
    ordered = sorted((by_id[i] for i in needed if i in by_id), key=lambda e: e.evidence_id)
    return entities, relationships, ordered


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
        return reader.read(request)


def page_records(
    request,
    provider,
    entities,
    relationships,
    evidence,
    candidates: int | None,
    *,
    read_bytes: int | None = 0,
):
    _require_candidates(request, candidates)
    ordered = (
        [("entity", e) for e in entities]
        + [("relationship", r) for r in relationships]
        + [("evidence", e) for e in evidence]
    )
    offset = _offset(request, provider)
    kept = _fit_prefix(request, provider, ordered[offset:], candidates)
    if len(kept) < len(ordered[offset:]):
        base = _base_fingerprint(request, provider)
        return ContextResult.from_records(
            request=request,
            provider=provider,
            entities=tuple(e for k, e in kept if k == "entity"),
            relationships=tuple(r for k, r in kept if k == "relationship"),
            evidence=tuple(e for k, e in kept if k == "evidence"),
            status="truncated",
            continuation=f"{base}:{offset + len(kept)}",
            gaps=(),
            candidates=candidates,
            read_bytes=read_bytes,
        )
    return ContextResult.from_records(
        request=request,
        provider=provider,
        entities=tuple(entities),
        relationships=tuple(relationships),
        evidence=tuple(evidence),
        candidates=candidates,
        read_bytes=read_bytes,
    )


def _require_candidates(request: ContextRequest, candidates: int) -> None:
    limit = request.scope.limits.max_candidates
    if limit is not None and candidates > limit:
        from ..core.limits import ReadLimitError, ReadUsage

        raise ReadLimitError(
            "candidates exceed max_candidates",
            usage=ReadUsage(results=0, output_bytes=0, candidates=candidates, read_bytes=0),
        )


def _fit_prefix(request, provider, rest, candidates: int) -> list:
    kept: list = []
    for kind, item in rest:
        trial = [*kept, (kind, item)]
        try:
            ContextResult.from_records(
                request=request,
                provider=provider,
                entities=tuple(e for k, e in trial if k == "entity"),
                relationships=tuple(r for k, r in trial if k == "relationship"),
                evidence=tuple(e for k, e in trial if k == "evidence"),
                candidates=candidates,
                read_bytes=0,
            )
        except Exception as exc:
            if "exceeds" not in str(exc) or not kept:
                raise
            return kept
        kept.append((kind, item))
    return kept


def _base_fingerprint(request: ContextRequest, provider: ArtifactSpec) -> str:
    base = request.model_copy(update={"continuation": None})
    return json_fingerprint(
        {"request": base.model_dump(mode="json"), "provider": provider.fingerprint}
    )


def _offset(request: ContextRequest, provider: ArtifactSpec) -> int:
    if request.continuation is None:
        return 0
    base, _, number = request.continuation.rpartition(":")
    if not number.isdecimal() or base != _base_fingerprint(request, provider):
        raise ValueError("Continuation does not match this request/provider")
    offset = int(number)
    if offset <= 0:
        raise ValueError("Continuation offset outside selection")
    return offset
