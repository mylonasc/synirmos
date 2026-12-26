"""Bounded, cited agent retrieval context with JSON and Markdown renderers."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from ..core.context import EvidenceRecord
from ..core.graph import EntityRecord, RelationshipRecord

RetrievalMode = Literal["lexical", "vector", "hybrid", "graph"]
RetrievalStatus = Literal["complete", "partial", "empty"]
_ALLOWED_ENCODINGS = frozenset({"utf-8", "utf-8-sig", "ascii", "latin-1"})


def estimate_tokens(text: str) -> int:
    """Deterministic character-based token estimate (~4 chars/token), not a model tokenizer."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


@dataclass(frozen=True)
class RetrievedCitation:
    evidence_id: str
    version_id: str
    quote: str | None
    locator: str | None
    span: dict[str, Any] | None
    source_instance: str
    text_origin: str


@dataclass(frozen=True)
class RetrievedPassage:
    id: str
    text: str
    owner_id: str | None
    score: float | None
    why: str
    status: str
    locator: str | None
    citation_ids: tuple[str, ...]
    metadata: dict[str, Any]


@dataclass(frozen=True)
class RetrievedEntity:
    id: str
    labels: tuple[str, ...]
    name: str
    score: float | None
    why: str
    status: str
    citation_ids: tuple[str, ...]
    properties: dict[str, Any]


@dataclass(frozen=True)
class RetrievedRelation:
    id: str
    source_id: str
    predicate: str
    target_id: str
    score: float | None
    hop: int
    why: str
    status: str
    citation_ids: tuple[str, ...]
    properties: dict[str, Any]


@dataclass(frozen=True)
class RetrievedInference:
    derivation: str
    source_id: str
    predicate: str
    target_id: str
    base_relationship_ids: tuple[str, ...]
    citation_ids: tuple[str, ...]
    why: str


@dataclass(frozen=True)
class RetrievalDiagnostics:
    mode: RetrievalMode
    valid_time: str
    info_horizon: str
    token_budget: int | None
    estimated_tokens: int
    truncated: bool
    metadata_scans: int
    hydrated_records: int
    embed_calls: int
    gaps: tuple[str, ...]
    uncited_record_ids: tuple[str, ...]
    generation_id: str | None = None


@dataclass(frozen=True)
class RetrievalContext:
    """Bounded, task-specific context returned by ``KnowledgeBase.retrieve``."""

    query: str
    mode: RetrievalMode
    status: RetrievalStatus
    passages: tuple[RetrievedPassage, ...]
    entities: tuple[RetrievedEntity, ...]
    relations: tuple[RetrievedRelation, ...]
    inferences: tuple[RetrievedInference, ...]
    citations: tuple[RetrievedCitation, ...]
    diagnostics: RetrievalDiagnostics

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "mode": self.mode,
            "status": self.status,
            "passages": [
                {
                    "id": p.id,
                    "text": p.text,
                    "owner_id": p.owner_id,
                    "score": p.score,
                    "why": p.why,
                    "status": p.status,
                    "locator": p.locator,
                    "citation_ids": list(p.citation_ids),
                    "metadata": p.metadata,
                }
                for p in self.passages
            ],
            "entities": [
                {
                    "id": e.id,
                    "labels": list(e.labels),
                    "name": e.name,
                    "score": e.score,
                    "why": e.why,
                    "status": e.status,
                    "citation_ids": list(e.citation_ids),
                    "properties": e.properties,
                }
                for e in self.entities
            ],
            "relations": [
                {
                    "id": r.id,
                    "source_id": r.source_id,
                    "predicate": r.predicate,
                    "target_id": r.target_id,
                    "score": r.score,
                    "hop": r.hop,
                    "why": r.why,
                    "status": r.status,
                    "citation_ids": list(r.citation_ids),
                    "properties": r.properties,
                }
                for r in self.relations
            ],
            "inferences": [
                {
                    "derivation": inf.derivation,
                    "source_id": inf.source_id,
                    "predicate": inf.predicate,
                    "target_id": inf.target_id,
                    "base_relationship_ids": list(inf.base_relationship_ids),
                    "citation_ids": list(inf.citation_ids),
                    "why": inf.why,
                }
                for inf in self.inferences
            ],
            "citations": [
                {
                    "evidence_id": c.evidence_id,
                    "version_id": c.version_id,
                    "quote": c.quote,
                    "locator": c.locator,
                    "span": c.span,
                    "source_instance": c.source_instance,
                    "text_origin": c.text_origin,
                }
                for c in self.citations
            ],
            "diagnostics": {
                "mode": self.diagnostics.mode,
                "valid_time": self.diagnostics.valid_time,
                "info_horizon": self.diagnostics.info_horizon,
                "token_budget": self.diagnostics.token_budget,
                "estimated_tokens": self.diagnostics.estimated_tokens,
                "truncated": self.diagnostics.truncated,
                "metadata_scans": self.diagnostics.metadata_scans,
                "hydrated_records": self.diagnostics.hydrated_records,
                "embed_calls": self.diagnostics.embed_calls,
                "gaps": list(self.diagnostics.gaps),
                "uncited_record_ids": list(self.diagnostics.uncited_record_ids),
                "generation_id": self.diagnostics.generation_id,
            },
        }

    def to_json(self, *, indent: int | None = None) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=True, ensure_ascii=False)

    def to_markdown(self) -> str:
        """Render a concise, cited Markdown summary suitable for an agent prompt."""
        entity_names = {e.id: e.name for e in self.entities}
        cite_index = {c.evidence_id: idx for idx, c in enumerate(self.citations, start=1)}

        def refs(citation_ids: tuple[str, ...]) -> str:
            nums = [f"[{cite_index[cid]}]" for cid in citation_ids if cid in cite_index]
            return " ".join(nums)

        lines = [
            f"# Context ({self.mode}, status: {self.status})",
        ]
        if self.query:
            lines.append(f"Query: {self.query}")
        if self.status == "empty":
            lines.append("\n_No matching records in scope._")
        if self.relations:
            lines.append("\n## Relations")
            for rel in self.relations:
                src = entity_names.get(rel.source_id, rel.source_id)
                dst = entity_names.get(rel.target_id, rel.target_id)
                tag = refs(rel.citation_ids)
                lines.append(
                    f"- {src} -[{rel.predicate}]-> {dst} ({rel.status}; {rel.why})"
                    + (f" {tag}" if tag else "")
                )
        if self.passages:
            lines.append("\n## Passages")
            for passage in self.passages:
                tag = refs(passage.citation_ids)
                loc = f" @ {passage.locator}" if passage.locator else ""
                lines.append(f"- ({passage.status}; {passage.why}{loc}) {tag}\n  > {passage.text}")
        if self.entities:
            lines.append("\n## Entities")
            for entity in self.entities:
                labels = ":".join(entity.labels)
                tag = refs(entity.citation_ids)
                lines.append(
                    f"- {entity.name} ({labels}; {entity.status}; {entity.why})"
                    + (f" {tag}" if tag else "")
                )
        if self.inferences:
            lines.append("\n## Inferences")
            for inf in self.inferences:
                src = entity_names.get(inf.source_id, inf.source_id)
                dst = entity_names.get(inf.target_id, inf.target_id)
                tag = refs(inf.citation_ids)
                lines.append(
                    f"- {src} -[{inf.predicate}]-> {dst} (inferred: {inf.derivation}; {inf.why})"
                    + (f" {tag}" if tag else "")
                )
        if self.citations:
            lines.append("\n## Citations")
            for idx, cite in enumerate(self.citations, start=1):
                origin = cite.locator or (
                    f"bytes[{cite.span['start']}:{cite.span['end']}]" if cite.span else "native"
                )
                snippet = f": {cite.quote!r}" if cite.quote else ""
                lines.append(f"[{idx}] {cite.evidence_id} ({cite.text_origin}, {origin}){snippet}")
        if self.diagnostics.truncated or self.diagnostics.gaps:
            notes = []
            if self.diagnostics.truncated:
                notes.append(
                    f"truncated to ~{self.diagnostics.estimated_tokens}/"
                    f"{self.diagnostics.token_budget} tokens"
                )
            notes.extend(self.diagnostics.gaps)
            lines.append("\n## Diagnostics")
            for note in notes:
                lines.append(f"- {note}")
        return "\n".join(lines) + "\n"


def build_citations(
    records: Iterable[EntityRecord | RelationshipRecord],
    evidence_by_id: Mapping[str, EvidenceRecord],
) -> tuple[dict[str, RetrievedCitation], set[str]]:
    """Build deduplicated citations supporting both exact byte spans and native locators."""
    resolved: dict[str, RetrievedCitation] = {}
    uncited: set[str] = set()
    for record in records:
        rec_id = record.entity_id if isinstance(record, EntityRecord) else record.relationship_id
        if not record.evidence_ids:
            uncited.add(rec_id)
            continue
        for ev_id in record.evidence_ids:
            item = evidence_by_id.get(ev_id)
            if item is None:
                uncited.add(rec_id)
                continue
            props = item.properties.to_dict()
            quote = props.get("quote")
            locator = props.get("locator")
            if item.span is not None:
                encoding = props.get("encoding", "utf-8")
                if (
                    not isinstance(quote, str)
                    or not isinstance(encoding, str)
                    or encoding.lower() not in _ALLOWED_ENCODINGS
                ):
                    uncited.add(rec_id)
                    continue
                byte_encoding = "utf-8" if encoding.lower() == "utf-8-sig" else encoding
                try:
                    qlen = len(quote.encode(byte_encoding))
                except UnicodeEncodeError:
                    uncited.add(rec_id)
                    continue
                slen = item.span.end - item.span.start
                if qlen != slen and not (encoding.lower() == "utf-8-sig" and slen == qlen + 3):
                    uncited.add(rec_id)
                    continue
                resolved[ev_id] = RetrievedCitation(
                    evidence_id=ev_id,
                    version_id=item.version_id,
                    quote=quote,
                    locator=locator if isinstance(locator, str) else None,
                    span=item.span.model_dump(mode="json"),
                    source_instance=item.visibility.source_instance,
                    text_origin="original-bytes",
                )
            elif isinstance(locator, str) and locator.strip():
                resolved[ev_id] = RetrievedCitation(
                    evidence_id=ev_id,
                    version_id=item.version_id,
                    quote=quote if isinstance(quote, str) else None,
                    locator=locator,
                    span=None,
                    source_instance=item.visibility.source_instance,
                    text_origin=str(props.get("text_origin", "native-locator")),
                )
            else:
                uncited.add(rec_id)
    return resolved, uncited


def display_name(entity: EntityRecord) -> str:
    props = entity.properties.to_dict()
    for key in ("name", "qualname", "path", "heading", "source_key"):
        value = props.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return entity.entity_id


def _citation_cost(cite: RetrievedCitation) -> int:
    return estimate_tokens(f"{cite.evidence_id} {cite.locator or ''} {cite.quote or ''}")


def _entity_cost(entity: RetrievedEntity) -> int:
    return estimate_tokens(f"{entity.name} {' '.join(entity.labels)} {entity.why}")


def _relation_cost(rel: RetrievedRelation) -> int:
    return estimate_tokens(f"{rel.source_id} {rel.predicate} {rel.target_id} {rel.why}")


def _passage_cost(passage: RetrievedPassage) -> int:
    return estimate_tokens(f"{passage.locator or ''} {passage.why} {passage.text}")


def _inference_cost(inf: RetrievedInference) -> int:
    return estimate_tokens(
        f"{inf.derivation} {inf.source_id} {inf.predicate} {inf.target_id} {inf.why}"
    )


class _ContextBudget:
    """Track token budget and deduplicated citations during context assembly."""

    def __init__(
        self,
        *,
        query: str,
        max_tokens: int | None,
        citations_by_id: Mapping[str, RetrievedCitation],
    ) -> None:
        self.max_tokens = max_tokens
        self.citations_by_id = citations_by_id
        self.used_tokens = estimate_tokens(query)
        self.truncated = False
        self.entities: dict[str, RetrievedEntity] = {}
        self.relations: list[RetrievedRelation] = []
        self._seen_relation_ids: set[str] = set()
        self.inferences: list[RetrievedInference] = []
        self._seen_inference_keys: set[tuple[str, str, str, str]] = set()
        self.passages: list[RetrievedPassage] = []
        self.citations: dict[str, RetrievedCitation] = {}

    def _fits(self, extra_cost: int, *, cap: int | None = None) -> bool:
        limit = self.max_tokens if cap is None else cap
        if self.max_tokens is not None and limit is not None:
            limit = min(self.max_tokens, limit)
        return limit is None or self.used_tokens + extra_cost <= limit

    def _citation_delta(self, cids: tuple[str, ...]) -> int:
        return sum(
            _citation_cost(cite)
            for cid in cids
            if cid not in self.citations and (cite := self.citations_by_id.get(cid)) is not None
        )

    def _commit_citations(self, cids: tuple[str, ...]) -> None:
        for cid in cids:
            if cid not in self.citations and (cite := self.citations_by_id.get(cid)) is not None:
                self.citations[cid] = cite
                self.used_tokens += _citation_cost(cite)

    def add_relations(
        self,
        relations: list[RetrievedRelation],
        entities_by_id: Mapping[str, RetrievedEntity],
        *,
        cap: int | None = None,
        mark_truncated: bool = True,
    ) -> None:
        ordered = sorted(
            relations,
            key=lambda r: (0 if r.citation_ids else 1, r.hop, -(r.score or 0.0), r.id),
        )
        for rel in ordered:
            if rel.id in self._seen_relation_ids:
                continue
            src = entities_by_id.get(rel.source_id)
            dst = entities_by_id.get(rel.target_id)
            if src is None or dst is None:
                continue  # Never emit a dangling relation missing either endpoint.
            needed = [e for e in (src, dst) if e.id not in self.entities]
            cids = tuple(
                dict.fromkeys((*rel.citation_ids, *(c for e in needed for c in e.citation_ids)))
            )
            cost = (
                _relation_cost(rel)
                + sum(_entity_cost(e) for e in needed)
                + self._citation_delta(cids)
            )
            if not self._fits(cost, cap=cap):
                if mark_truncated:
                    self.truncated = True
                continue
            for ent in needed:
                self.entities[ent.id] = ent
                self.used_tokens += _entity_cost(ent)
            self.relations.append(rel)
            self._seen_relation_ids.add(rel.id)
            self.used_tokens += _relation_cost(rel)
            self._commit_citations(cids)

    def add_inferences(
        self,
        inferences: list[RetrievedInference],
        entities_by_id: Mapping[str, RetrievedEntity],
        *,
        cap: int | None = None,
        mark_truncated: bool = True,
    ) -> None:
        ordered = sorted(
            inferences,
            key=lambda i: (
                0 if i.citation_ids else 1,
                i.derivation,
                i.source_id,
                i.predicate,
                i.target_id,
            ),
        )
        for inf in ordered:
            inf_key = (inf.derivation, inf.source_id, inf.predicate, inf.target_id)
            if inf_key in self._seen_inference_keys:
                continue
            src = entities_by_id.get(inf.source_id)
            dst = entities_by_id.get(inf.target_id)
            if src is None or dst is None:
                continue
            needed = [e for e in (src, dst) if e.id not in self.entities]
            cids = tuple(
                dict.fromkeys((*inf.citation_ids, *(c for e in needed for c in e.citation_ids)))
            )
            cost = (
                _inference_cost(inf)
                + sum(_entity_cost(e) for e in needed)
                + self._citation_delta(cids)
            )
            if not self._fits(cost, cap=cap):
                if mark_truncated:
                    self.truncated = True
                continue
            for ent in needed:
                self.entities[ent.id] = ent
                self.used_tokens += _entity_cost(ent)
            self.inferences.append(inf)
            self._seen_inference_keys.add(inf_key)
            self.used_tokens += _inference_cost(inf)
            self._commit_citations(cids)

    def add_passages(self, passages: list[RetrievedPassage]) -> None:
        ordered = sorted(
            passages, key=lambda p: (0 if p.citation_ids else 1, -(p.score or 0.0), p.id)
        )
        for passage in ordered:
            cost = _passage_cost(passage) + self._citation_delta(passage.citation_ids)
            if not self._fits(cost):
                self.truncated = True
                continue
            self.passages.append(passage)
            self.used_tokens += _passage_cost(passage)
            self._commit_citations(passage.citation_ids)

    def add_entities(self, entities: list[RetrievedEntity]) -> None:
        ordered = sorted(
            entities, key=lambda e: (0 if e.citation_ids else 1, -(e.score or 0.0), e.id)
        )
        for ent in ordered:
            if ent.id in self.entities:
                continue
            cost = _entity_cost(ent) + self._citation_delta(ent.citation_ids)
            if not self._fits(cost):
                self.truncated = True
                continue
            self.entities[ent.id] = ent
            self.used_tokens += _entity_cost(ent)
            self._commit_citations(ent.citation_ids)


def assemble_context(
    *,
    query: str,
    mode: RetrievalMode,
    valid_time: str,
    info_horizon: str,
    passages: list[RetrievedPassage],
    entities: list[RetrievedEntity],
    relations: list[RetrievedRelation],
    inferences: list[RetrievedInference],
    citations_by_id: Mapping[str, RetrievedCitation],
    uncited_record_ids: set[str],
    max_tokens: int | None,
    metadata_scans: int,
    hydrated_records: int,
    embed_calls: int,
    generation_id: str | None = None,
    extra_gaps: tuple[str, ...] = (),
    passage_budget_ratio: float = 0.35,
) -> RetrievalContext:
    """Assemble bounded context, balancing cited graph statements with grounding passages.

    When both graph relations/inferences and grounding passages compete for a tight
    ``max_tokens`` budget, reserves ``passage_budget_ratio`` (default 35%) of remaining
    tokens for passages in pass 1, admits passages in pass 2, and backfills any unused
    spillover budget with remaining relations, inferences, and entities in pass 3.
    """
    if max_tokens is not None and (type(max_tokens) is not int or max_tokens < 1):
        raise ValueError("max_tokens must be a positive integer when provided")
    if (
        isinstance(passage_budget_ratio, bool)
        or not isinstance(passage_budget_ratio, (int, float))
        or not 0.0 <= float(passage_budget_ratio) <= 0.8
    ):
        raise ValueError("passage_budget_ratio must be a float between 0.0 and 0.8")

    budget = _ContextBudget(query=query, max_tokens=max_tokens, citations_by_id=citations_by_id)
    entities_by_id = {e.id: e for e in entities}

    has_graph_statements = bool(relations or inferences)
    if max_tokens is not None and passages and has_graph_statements and passage_budget_ratio > 0.0:
        available = max(0, max_tokens - budget.used_tokens)
        passage_reserve = int(available * float(passage_budget_ratio))
        graph_cap = max(budget.used_tokens, max_tokens - passage_reserve)
        # Pass 1: admit primary cited graph statements up to graph_cap (deferring spillover).
        budget.add_relations(relations, entities_by_id, cap=graph_cap, mark_truncated=False)
        budget.add_inferences(inferences, entities_by_id, cap=graph_cap, mark_truncated=False)
        # Pass 2: admit grounding passages using the reserved share + any unused graph tokens.
        budget.add_passages(passages)
        # Pass 3: backfill any remaining unused tokens with spillover relations, inferences, entities.
        budget.add_relations(relations, entities_by_id)
        budget.add_inferences(inferences, entities_by_id)
        budget.add_entities(entities)
    else:
        budget.add_relations(relations, entities_by_id)
        budget.add_inferences(inferences, entities_by_id)
        budget.add_passages(passages)
        budget.add_entities(entities)

    kept_inferences = tuple(budget.inferences)
    ordered_entities = tuple(
        sorted(budget.entities.values(), key=lambda e: (-(e.score or 0.0), e.id))
    )
    ordered_citations = tuple(budget.citations[k] for k in sorted(budget.citations))
    gaps = list(extra_gaps)
    if uncited_record_ids:
        gaps.append("some selected records lack complete cited source evidence")
    if budget.truncated:
        gaps.append("context truncated to fit max_tokens budget")
    has_items = bool(budget.passages or ordered_entities or budget.relations or kept_inferences)
    status: RetrievalStatus = (
        "empty"
        if not has_items and not budget.truncated
        else "partial"
        if (budget.truncated or gaps)
        else "complete"
    )
    return RetrievalContext(
        query=query,
        mode=mode,
        status=status,
        passages=tuple(budget.passages),
        entities=ordered_entities,
        relations=tuple(budget.relations),
        inferences=kept_inferences,
        citations=ordered_citations,
        diagnostics=RetrievalDiagnostics(
            mode=mode,
            valid_time=valid_time,
            info_horizon=info_horizon,
            token_budget=max_tokens,
            estimated_tokens=budget.used_tokens,
            truncated=budget.truncated,
            metadata_scans=metadata_scans,
            hydrated_records=hydrated_records,
            embed_calls=embed_calls,
            gaps=tuple(dict.fromkeys(gaps)),
            uncited_record_ids=tuple(sorted(uncited_record_ids)),
            generation_id=generation_id,
        ),
    )
