"""Pure deterministic winner selection, evidence closure, and dependency-closed paging."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256

from .context import (
    ContextRequest,
    ContextResult,
    payload_bytes_from,
    record_canonical_bytes,
)
from .contracts import ArtifactSpec, canonical_json, json_fingerprint
from .limits import ReadLimitError, ReadUsage
from .primitives import CoverageGap, CoverageStatus

__all__ = [
    "PreparedPages",
    "page_records",
    "prepare_pages",
    "visible_winners",
    "with_visible_evidence",
]

_ID_FIELDS = {"entity": "entity_id", "relationship": "relationship_id", "evidence": "evidence_id"}


def visible_winners(records, includes, id_field: str) -> list:
    """Select the newest visible record version per logical ID."""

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


def with_visible_evidence(entities, relationships, evidence, scope):
    """Remove unavailable dependency closures with an explicit incomplete outcome."""

    before = len(entities) + len(relationships)
    by_id = {
        e.evidence_id: e for e in visible_winners(evidence, scope.includes_evidence, "evidence_id")
    }
    entities = [e for e in entities if all(i in by_id for i in e.evidence_ids)]
    entity_ids = {e.entity_id for e in entities}
    relationships = [
        r
        for r in relationships
        if r.source_id in entity_ids
        and r.target_id in entity_ids
        and all(i in by_id for i in r.evidence_ids)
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


@dataclass(frozen=True)
class PreparedPages:
    """Prepared dependency-closed selection for zero-rediscovery continuation paging."""

    base_request: ContextRequest
    provider: ArtifactSpec
    groups: list[list[tuple[str, object]]]
    sizes: dict[tuple[str, str], int]
    gaps: tuple[CoverageGap, ...]
    candidates: int | None
    read_bytes: int | None
    _payloads: dict[tuple[str, str], bytes] | None = None
    _base_value: str | None = None

    @property
    def base(self) -> str:
        if self._base_value is None:
            payloads = self._payloads
            if payloads is None:
                payloads = {}
                for group in self.groups:
                    for kind, item in group:
                        key = (kind, getattr(item, _ID_FIELDS[kind]))
                        if key not in payloads:
                            payloads[key] = record_canonical_bytes(item)
            selection = _selection_digest(self.groups, payloads, self.gaps)
            computed = _base_fingerprint(self.base_request, self.provider, selection)
            object.__setattr__(self, "_base_value", computed)
        return self._base_value

    def page(self, request: ContextRequest) -> ContextResult:
        offset = (
            0 if request.continuation is None else _offset(request, self.base, len(self.groups))
        )
        kept, consumed, output_bytes = _fit_groups(
            request, self.groups, self.candidates, self.read_bytes, self.sizes, start=offset
        )
        next_offset = offset + consumed
        continuation = f"{self.base}:{next_offset}" if next_offset < len(self.groups) else None
        return _build_page(
            request,
            self.provider,
            kept,
            continuation,
            self.gaps,
            self.candidates,
            self.read_bytes,
            output_bytes,
        )


def prepare_pages(
    request: ContextRequest,
    provider: ArtifactSpec,
    entities,
    relationships,
    evidence,
    candidates: int | None,
    *,
    read_bytes: int | None = None,
    gaps: tuple[CoverageGap, ...] = (),
) -> PreparedPages:
    """Prepare dependency-closed groups and canonical-byte sizes once for paged reads."""

    groups = _dependency_groups(entities, relationships, evidence)
    payloads: dict[tuple[str, str], bytes] = {}
    for group in groups:
        for kind, item in group:
            key = (kind, getattr(item, _ID_FIELDS[kind]))
            if key not in payloads:
                payloads[key] = record_canonical_bytes(item)
    sizes = {key: len(raw) for key, raw in payloads.items()}
    return PreparedPages(
        base_request=request.model_copy(update={"continuation": None}),
        provider=provider,
        groups=groups,
        sizes=sizes,
        gaps=gaps,
        candidates=candidates,
        read_bytes=read_bytes,
        _payloads=payloads,
    )


def _build_page(
    page_request: ContextRequest,
    provider: ArtifactSpec,
    kept: list[tuple[str, object]],
    continuation: str | None,
    gaps: tuple[CoverageGap, ...],
    candidates: int | None,
    read_bytes: int | None,
    output_bytes: int,
) -> ContextResult:
    return ContextResult.from_records(
        request=page_request,
        provider=provider,
        entities=tuple(e for k, e in kept if k == "entity"),
        relationships=tuple(r for k, r in kept if k == "relationship"),
        evidence=tuple(e for k, e in kept if k == "evidence"),
        status="truncated" if continuation or gaps else "complete",
        continuation=continuation,
        gaps=gaps,
        candidates=candidates,
        read_bytes=read_bytes,
        output_bytes=output_bytes,
    )


def page_records(
    request: ContextRequest,
    provider: ArtifactSpec,
    entities,
    relationships,
    evidence,
    candidates: int | None,
    *,
    read_bytes: int | None = None,
    gaps: tuple[CoverageGap, ...] = (),
) -> ContextResult:
    """Page visible records in dependency-closed groups with exact canonical-byte accounting."""

    return prepare_pages(
        request,
        provider,
        entities,
        relationships,
        evidence,
        candidates,
        read_bytes=read_bytes,
        gaps=gaps,
    ).page(request)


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


def _selection_digest(groups, payloads: dict[tuple[str, str], bytes], gaps) -> str:
    """Identity of the ordered dependency-closed selection.

    Length-prefixed kind, id and canonical record bytes per group entry, a group
    separator, then the canonical gaps list: any change to record content, order,
    grouping or gaps changes the digest, while reusing each record's already
    computed canonical bytes.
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


def _fit_groups(request, groups, candidates, read_bytes, payload_sizes, *, start: int = 0):
    kept, count = {}, 0
    sections = {"entities": [0, 0], "evidence": [0, 0], "relationships": [0, 0]}
    section_of = {"entity": "entities", "evidence": "evidence", "relationship": "relationships"}
    limits = request.scope.limits
    for index in range(start, len(groups)):
        group = groups[index]
        added: dict[tuple[str, str], tuple[str, object]] = {}
        deltas = {"entities": [0, 0], "evidence": [0, 0], "relationships": [0, 0]}
        for kind, item in group:
            dedup_key = (kind, getattr(item, _ID_FIELDS[kind]))
            if dedup_key in kept or dedup_key in added:
                continue
            added[dedup_key] = (kind, item)
            delta = deltas[section_of[kind]]
            delta[0] += 1
            delta[1] += payload_sizes[dedup_key]
        trial_sections = {
            name: (sections[name][0] + deltas[name][0], sections[name][1] + deltas[name][1])
            for name in sections
        }
        try:
            ReadUsage(
                results=len(kept) + len(added),
                output_bytes=payload_bytes_from(trial_sections),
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
        kept.update(added)
        for name, pair in trial_sections.items():
            sections[name][0], sections[name][1] = pair
        count += 1
    return list(kept.values()), count, payload_bytes_from(sections)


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
