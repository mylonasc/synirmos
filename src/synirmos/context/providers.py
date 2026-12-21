"""Empty, in-memory and graph-delegating context providers without agent/storage ownership."""

from __future__ import annotations

from hashlib import sha256

from ..core.context import (
    ContextRequest,
    ContextResult,
    EvidenceRecord,
    payload_bytes_from,
    record_canonical_bytes,
)
from ..core.contracts import ArtifactSpec, canonical_json, json_fingerprint
from ..core.graph import EntityRecord, RelationshipRecord
from ..core.limits import ReadCapabilities, ReadLimitError, ReadUsage
from ..core.models import CoverageGap, CoverageStatus
from ..core.ports.knowledge import KnowledgeReader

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
        relationships = _matching_relationships(self._relationships, request, entities)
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


def _visible_winners(records, includes, id_field):
    winners = {}
    for item in records:
        if not includes(item.visibility):
            continue
        timing = item.visibility.timing
        key = (timing.valid.start, timing.info_horizon, timing.observed_at)
        identity = getattr(item, id_field)
        old = winners.get(identity)
        if old is None or key > old[0]:
            winners[identity] = key, item
        elif key == old[0] and item != old[1]:
            raise ValueError("ambiguous equal-time versions lack a recorded ordering")
    return [winners[k][1] for k in sorted(winners)]


def _matching_entities(entities, request) -> list:
    query = request.query
    kept = [
        e
        for e in _visible_winners(entities, request.includes, "entity_id")
        if (query.entity_ids is None or e.entity_id in query.entity_ids)
        and request.admits_entity(e)
        and (not query.text or query.text.lower() in e.model_dump_json().lower())
    ]
    return sorted(kept, key=lambda e: e.entity_id)


def _matching_relationships(relationships, request, entities) -> list:
    query = request.query
    entity_ids = {e.entity_id for e in entities}
    kept = [
        r
        for r in _visible_winners(relationships, request.includes, "relationship_id")
        if (query.predicate_ids is None or r.predicate_id in query.predicate_ids)
        and request.admits_relationship(r)
        and (query.relationship_ids is None or r.relationship_id in query.relationship_ids)
        and (
            query.entity_ids is None
            or r.source_id in query.entity_ids
            or r.target_id in query.entity_ids
        )
        and r.source_id in entity_ids
        and r.target_id in entity_ids
    ]
    return sorted(kept, key=lambda r: r.relationship_id)


def with_visible_evidence(entities, relationships, evidence, scope):
    """Remove unavailable dependency closures with an explicit incomplete outcome."""
    before = len(entities) + len(relationships)
    by_id = {
        e.evidence_id: e for e in _visible_winners(evidence, scope.includes_evidence, "evidence_id")
    }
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
    gaps = ()
    if len(entities) + len(relationships) < before:
        gaps = (
            CoverageGap(
                code="context-evidence-unavailable",
                status=CoverageStatus.PARTIAL,
                source="context",
                message="Visible candidates omitted because scoped evidence or endpoints are unavailable",
            ),
        )
    return entities, relationships, ordered, gaps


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


def page_records(
    request,
    provider,
    entities,
    relationships,
    evidence,
    candidates: int | None,
    *,
    read_bytes: int | None = None,
    gaps: tuple[CoverageGap, ...] = (),
):
    groups = _dependency_groups(entities, relationships, evidence)
    payloads: dict[tuple[str, str], bytes] = {}
    for group in groups:
        for kind, item in group:
            key = (kind, getattr(item, _ID_FIELDS[kind]))
            if key not in payloads:
                payloads[key] = record_canonical_bytes(item)
    selection = _selection_digest(groups, payloads, gaps)
    base = _base_fingerprint(request, provider, selection)
    offset = _offset(request, base, len(groups))
    kept, consumed = _fit_groups(request, groups[offset:], candidates, read_bytes, payloads)
    continuation = f"{base}:{offset + consumed}" if offset + consumed < len(groups) else None
    return ContextResult.from_records(
        request=request,
        provider=provider,
        entities=tuple(e for k, e in kept if k == "entity"),
        relationships=tuple(r for k, r in kept if k == "relationship"),
        evidence=tuple(e for k, e in kept if k == "evidence"),
        status="truncated" if continuation or gaps else "complete",
        continuation=continuation,
        gaps=gaps,
        candidates=candidates,
        read_bytes=read_bytes,
    )


def _admit_corpus(request, candidates):
    limit = request.scope.limits.max_candidates
    if limit is not None and candidates > limit:
        raise ReadLimitError(
            "candidates exceed max_candidates (corpus admission)",
            usage=ReadUsage(candidates=0, read_bytes=0),
        )


def _dependency_groups(entities, relationships, evidence):
    by_entity = {e.entity_id: e for e in entities}
    by_evidence = {e.evidence_id: e for e in evidence}

    def group(nodes, edges):
        needed = {i for item in (*nodes, *edges) for i in item.evidence_ids}
        try:
            return (
                [("entity", e) for e in nodes]
                + [("relationship", r) for r in edges]
                + [("evidence", by_evidence[i]) for i in sorted(needed)]
            )
        except KeyError as exc:
            raise ValueError("referenced evidence must be visible and delivered") from exc

    groups = [group((e,), ()) for e in entities]
    for rel in relationships:
        try:
            nodes = tuple(by_entity[i] for i in sorted({rel.source_id, rel.target_id}))
        except KeyError as exc:
            raise ValueError("relationship endpoints must be visible and delivered") from exc
        groups.append(group(nodes, (rel,)))
    used = {i for item in (*entities, *relationships) for i in item.evidence_ids}
    groups.extend([[("evidence", e)] for e in evidence if e.evidence_id not in used])
    return groups


_ID_FIELDS = {"entity": "entity_id", "relationship": "relationship_id", "evidence": "evidence_id"}


def _selection_digest(groups, payloads: dict[tuple[str, str], bytes], gaps) -> str:
    """Identity of the ordered dependency-closed selection.

    Length-prefixed kind, id and canonical record bytes per group entry, a group
    separator, then the canonical gaps list: any change to record content, order,
    grouping or gaps changes the digest, exactly as the previous whole-structure
    canonicalization did, but a record shared by several groups contributes its
    already-computed bytes instead of being re-serialized per occurrence.
    """

    digest = sha256()
    digest.update(b"synirmos:selection:v2\n")
    for group in groups:
        for kind, item in group:
            identifier = getattr(item, _ID_FIELDS[kind])
            for part in (
                kind.encode("utf-8"),
                identifier.encode("utf-8"),
                payloads[(kind, identifier)],
            ):
                digest.update(f"{len(part)}\n".encode("ascii"))
                digest.update(part)
        digest.update(b"#\n")
    gaps_json = canonical_json([g.model_dump(mode="json") for g in gaps]).encode("utf-8")
    digest.update(f"{len(gaps_json)}\n".encode("ascii"))
    digest.update(gaps_json)
    return "sha256:" + digest.hexdigest()


def _fit_groups(request, groups, candidates, read_bytes, payloads):
    # Accumulate usage incrementally: the delivered set only grows and every
    # limit in ReadUsage.check is monotone, so the first group whose addition
    # breaches a ceiling is exactly where full-result accounting would raise.
    # Per-record canonical bytes compose exactly (see payload_bytes_from), and
    # page_records already serialized each record once for the selection
    # digest, so accounting reuses those bytes instead of re-serializing.
    kept, count = {}, 0
    sections = {"entities": [0, 0], "evidence": [0, 0], "relationships": [0, 0]}
    section_of = {"entity": "entities", "evidence": "evidence", "relationship": "relationships"}
    limits = request.scope.limits
    for group in groups:
        trial = dict(kept)
        for kind, item in group:
            trial[kind, getattr(item, _ID_FIELDS[kind])] = kind, item
        for dedup_key, (kind, _) in trial.items():
            if dedup_key not in kept:
                section = sections[section_of[kind]]
                section[0] += 1
                section[1] += len(payloads[dedup_key])
        try:
            ReadUsage(
                results=len(trial),
                output_bytes=payload_bytes_from({k: tuple(v) for k, v in sections.items()}),
                candidates=candidates,
                read_bytes=read_bytes,
            ).check(limits)
        except ReadLimitError as exc:
            if not kept:
                raise ReadLimitError(
                    "dependency-closed group exceeds output limits",
                    usage=ReadUsage(candidates=candidates, read_bytes=read_bytes),
                ) from exc
            break
        kept, count = trial, count + 1
    return list(kept.values()), count


def _base_fingerprint(request: ContextRequest, provider: ArtifactSpec, selection: str) -> str:
    base = request.model_copy(update={"continuation": None})
    return json_fingerprint(
        {
            "request": base.model_dump(mode="json"),
            "provider": provider.fingerprint,
            "selection": selection,
        }
    )


def _offset(request: ContextRequest, fingerprint: str, size: int) -> int:
    if request.continuation is None:
        return 0
    base, _, number = request.continuation.rpartition(":")
    if not number.isdecimal() or len(number) > 20 or base != fingerprint:
        raise ValueError("Continuation does not match this request/provider")
    offset = int(number)
    if offset <= 0 or offset >= size:
        raise ValueError("Continuation offset outside selection")
    return offset
