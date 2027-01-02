"""Opt-in two-pass corpus ingestion manifest, index barrier, and cross-document linking (#270 S5)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Event
from time import perf_counter
from typing import TYPE_CHECKING, Any, Literal

from ..core.context import ContextRequest, EvidenceRecord, KnowledgeQuery, ResultStatus
from ..core.contracts import json_fingerprint
from ..core.graph import EntityRecord, ReadView, RelationshipRecord
from ..core.limits import ReadLimits
from ..core.logging import get_logger, log_stage
from ..core.primitives import ensure_utc
from ..core.temporal import ReadPoint
from ..extraction.prior_context import (
    LinkDecisionStatus,
    PriorContextBundle,
    _class_ancestors,
    _classes_compatible,
    _entity_aliases,
    _entity_class_id,
    _entity_projects,
    _neighbor_name_map,
    suggest_links,
)
from ..pipeline import IngestCancelledError
from ..retrieval.common import positive_edge
from ..retrieval.context import display_name
from ..retrieval.local import retrieve_local
from ..storage.document import LOCAL_READ_PROFILE_FINGERPRINT
from ..storage.readers import current_commit
from .progress import (
    ProgressCallback,
    ProgressUpdate,
    emit_progress,
    validate_cancel_event,
    validate_progress_callback,
)

if TYPE_CHECKING:
    from .kb import KnowledgeBase

IngestStrategy = Literal["incremental", "corpus"]

_LOGGER = get_logger(__name__)
_CORPUS_LINKER_VERSION = "corpus-linker-v1"
_CORPUS_READ_LIMITS = ReadLimits(max_results=100_000, max_output_bytes=256 * 1024 * 1024)
_INTERNAL_LABELS: frozenset[str] = frozenset(
    {
        "Chunk",
        "Document",
        "Section",
        "Table",
        "Figure",
        "Evidence",
        "EnrichmentObservation",
        "LocalOntologyDefinition",
        "LocalOntologyDefinitionChunk",
        "OntologyRelease",
        "OntologyClass",
        "OntologyProperty",
        "OntologyArtifact",
        "OntologyBundle",
        "OntologyBundleChunk",
        "RulePack",
        "WorldAccessibility",
    }
)


def corpus_linker_fingerprint(
    *,
    top_k: int = 5,
    hops: int = 1,
    candidate_threshold: float = 0.70,
    ambiguity_margin: float = 0.15,
    allow_same_source_revisions: bool = False,
) -> str:
    """Stable fingerprint of pass-two corpus linking configuration."""
    return json_fingerprint(
        {
            "implementation": _CORPUS_LINKER_VERSION,
            "top_k": top_k,
            "hops": hops,
            "candidate_threshold": round(candidate_threshold, 6),
            "ambiguity_margin": round(ambiguity_margin, 6),
            "allow_same_source_revisions": allow_same_source_revisions,
        }
    )


@dataclass(frozen=True)
class CorpusObservationEntry:
    """Compact manifest entry for one committed (or replayed) pass-one observation."""

    source_instance: str
    source_key: str
    revision_id: str
    observation_id: str
    observed_at: str
    exposure_fingerprint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_instance": self.source_instance,
            "source_key": self.source_key,
            "revision_id": self.revision_id,
            "observation_id": self.observation_id,
            "observed_at": self.observed_at,
            "exposure_fingerprint": self.exposure_fingerprint,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CorpusObservationEntry:
        return cls(
            source_instance=str(data["source_instance"]),
            source_key=str(data["source_key"]),
            revision_id=str(data["revision_id"]),
            observation_id=str(data["observation_id"]),
            observed_at=str(data["observed_at"]),
            exposure_fingerprint=data.get("exposure_fingerprint"),
        )


@dataclass(frozen=True)
class CorpusManifest:
    """Compact, JSON-serializable manifest binding pass-one revisions to pass-two linking."""

    manifest_id: str
    observations: tuple[CorpusObservationEntry, ...]
    skipped: int
    ontology_fingerprint: str | None
    commit_horizon: int
    pinned_at: str
    linker_fingerprint: str
    strategy: Literal["corpus"] = "corpus"

    def to_dict(self) -> dict[str, Any]:
        return {
            "manifest_id": self.manifest_id,
            "strategy": self.strategy,
            "observations": [entry.to_dict() for entry in self.observations],
            "skipped": self.skipped,
            "ontology_fingerprint": self.ontology_fingerprint,
            "commit_horizon": self.commit_horizon,
            "pinned_at": self.pinned_at,
            "linker_fingerprint": self.linker_fingerprint,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CorpusManifest:
        entries = tuple(
            CorpusObservationEntry.from_dict(item) for item in data.get("observations", ())
        )
        return cls(
            manifest_id=str(data["manifest_id"]),
            observations=entries,
            skipped=int(data.get("skipped", 0)),
            ontology_fingerprint=data.get("ontology_fingerprint"),
            commit_horizon=int(data["commit_horizon"]),
            pinned_at=str(data["pinned_at"]),
            linker_fingerprint=str(data["linker_fingerprint"]),
        )


@dataclass(frozen=True)
class CorpusLinkCandidate:
    """One bounded cross-document candidate with score, features, and target evidence."""

    entity_id: str
    name: str
    class_id: str
    score: float
    features: tuple[str, ...]
    revision_id: str | None
    source_key: str | None
    evidence_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "name": self.name,
            "class_id": self.class_id,
            "score": self.score,
            "features": list(self.features),
            "revision_id": self.revision_id,
            "source_key": self.source_key,
            "evidence_ids": list(self.evidence_ids),
        }


@dataclass(frozen=True)
class CorpusLinkSuggestion:
    """Suggestion-only cross-document linking proposal anchored at a resolution-time pin."""

    subject_entity_id: str
    subject_mention_key: str
    subject_name: str
    subject_class: str
    subject_revision_id: str
    subject_source_key: str | None
    subject_passage_id: str | None
    subject_evidence_ids: tuple[str, ...]
    status: LinkDecisionStatus
    candidates: tuple[CorpusLinkCandidate, ...]
    exposure_fingerprint: str
    resolution_pinned_at: str
    resolution_commit: int
    generation_id: str
    supporting_mentions: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "subject_entity_id": self.subject_entity_id,
            "subject_mention_key": self.subject_mention_key,
            "subject_name": self.subject_name,
            "subject_class": self.subject_class,
            "subject_revision_id": self.subject_revision_id,
            "subject_source_key": self.subject_source_key,
            "subject_passage_id": self.subject_passage_id,
            "subject_evidence_ids": list(self.subject_evidence_ids),
            "status": self.status,
            "candidates": [c.to_dict() for c in self.candidates],
            "exposure_fingerprint": self.exposure_fingerprint,
            "resolution_pinned_at": self.resolution_pinned_at,
            "resolution_commit": self.resolution_commit,
            "generation_id": self.generation_id,
            "supporting_mentions": list(self.supporting_mentions),
        }


@dataclass(frozen=True)
class CorpusLinkReport:
    """Bounded operational and review summary of pass-two corpus linking."""

    manifest_id: str
    resolution_pinned_at: str
    resolution_commit: int
    generation_id: str
    ontology_fingerprint: str | None
    linker_fingerprint: str
    subjects_total: int
    subjects_evaluated: int
    matched: int
    ambiguous: int
    unresolved: int
    skipped: int
    failed: int
    suggestions: tuple[CorpusLinkSuggestion, ...]
    incomplete_reasons: tuple[str, ...]
    elapsed_ms: float
    index_elapsed_ms: float
    linking_elapsed_ms: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "manifest_id": self.manifest_id,
            "resolution_pinned_at": self.resolution_pinned_at,
            "resolution_commit": self.resolution_commit,
            "generation_id": self.generation_id,
            "ontology_fingerprint": self.ontology_fingerprint,
            "linker_fingerprint": self.linker_fingerprint,
            "subjects_total": self.subjects_total,
            "subjects_evaluated": self.subjects_evaluated,
            "matched": self.matched,
            "ambiguous": self.ambiguous,
            "unresolved": self.unresolved,
            "skipped": self.skipped,
            "failed": self.failed,
            "suggestions": [s.to_dict() for s in self.suggestions],
            "incomplete_reasons": list(self.incomplete_reasons),
            "elapsed_ms": round(self.elapsed_ms, 2),
            "index_elapsed_ms": round(self.index_elapsed_ms, 2),
            "linking_elapsed_ms": round(self.linking_elapsed_ms, 2),
        }


class CorpusLinkingError(RuntimeError):
    """Raised when pass-two indexing or linking fails after pass-one observations committed.

    Carries ``manifest`` so the caller can retry ``kb.link_corpus(err.manifest, ...)``
    without repeating pass-one extraction or duplicating committed observations.
    """

    def __init__(
        self,
        message: str,
        *,
        phase: Literal["indexing", "linking"],
        manifest: CorpusManifest,
        observations_committed: bool = True,
        resolution_complete: bool = False,
    ) -> None:
        super().__init__(message)
        self.phase = phase
        self.manifest = manifest
        self.observations_committed = observations_committed
        self.resolution_complete = resolution_complete


@dataclass(frozen=True, slots=True)
class _SubjectProxy:
    local_key: str
    name: str
    class_id: str
    reuse_entity_id: str | None = None
    source_id: str | None = None


@dataclass(frozen=True, slots=True)
class _SubjectMention:
    entity: EntityRecord
    mention_key: str
    name: str
    class_id: str
    revision_id: str
    source_instance: str
    source_key: str | None
    passage_id: str | None
    passage_text: str
    project: str | None
    explicit_source_id: str | None


def build_corpus_manifest(
    kb: KnowledgeBase,
    entries: Sequence[CorpusObservationEntry],
    *,
    skipped: int,
    ontology_fingerprint: str | None,
    linker_fingerprint: str,
) -> CorpusManifest:
    """Create a compact pass-one manifest pinned to the post-publication graph boundary."""
    pinned = datetime.now(UTC)
    if entries:
        latest_obs = max(ensure_utc(datetime.fromisoformat(e.observed_at)) for e in entries)
        if latest_obs > pinned:
            pinned = latest_obs
    point = ReadPoint(valid_time=pinned, info_horizon=pinned)
    commit_horizon = current_commit(kb._graph, point, LOCAL_READ_PROFILE_FINGERPRINT)
    manifest_id = json_fingerprint(
        {
            "strategy": "corpus",
            "observations": [e.to_dict() for e in entries],
            "ontology_fingerprint": ontology_fingerprint,
            "commit_horizon": commit_horizon,
            "linker_fingerprint": linker_fingerprint,
        }
    )
    return CorpusManifest(
        manifest_id=manifest_id,
        observations=tuple(entries),
        skipped=skipped,
        ontology_fingerprint=ontology_fingerprint,
        commit_horizon=commit_horizon,
        pinned_at=pinned.isoformat(),
        linker_fingerprint=linker_fingerprint,
    )


def validate_corpus_preflight(
    kb: KnowledgeBase,
    *,
    pipeline: Any,
    top_k: int,
    hops: int,
    page_size: int,
    candidate_threshold: float,
    ambiguity_margin: float,
    allow_same_source_revisions: bool,
    sink: Any,
) -> None:
    """Fail closed before consuming inputs or writing when corpus prerequisites are unmet."""
    if pipeline is not None and pipeline.context in {"graph", "hybrid"}:
        raise ValueError(
            f"strategy='corpus' does not support pipeline context={pipeline.context!r}; "
            "use context='none' or context='structural' for independent two-pass extraction"
        )
    if (
        pipeline is not None
        and pipeline.extractor is not None
        and (pipeline.ontology is None and kb._ontology is None)
    ):
        raise ValueError("Semantic extraction requires an Ontology on KnowledgeBase or Pipeline")
    if kb._root is None:
        raise ValueError("strategy='corpus' requires a workspace root directory for index sync")
    if kb._embeddings is None:
        raise ValueError(
            "strategy='corpus' requires embeddings configured on KnowledgeBase.open(..., embeddings=...)"
        )
    if type(top_k) is not int or top_k < 1:
        raise ValueError("corpus_top_k must be a positive integer")
    if type(hops) is not int or hops < 0:
        raise ValueError("corpus_hops must be a non-negative integer")
    if type(page_size) is not int or page_size < 1:
        raise ValueError("corpus_page_size must be a positive integer")
    if not 0.0 <= candidate_threshold <= 1.0:
        raise ValueError("candidate_threshold must be between 0.0 and 1.0")
    if not 0.0 <= ambiguity_margin <= 1.0:
        raise ValueError("ambiguity_margin must be between 0.0 and 1.0")
    if type(allow_same_source_revisions) is not bool:
        raise TypeError("allow_same_source_revisions must be a boolean")
    if sink is not None and not callable(sink):
        raise TypeError("corpus_sink must be callable")


def _evidence_revisions(
    entity: EntityRecord, evidence_by_id: Mapping[str, EvidenceRecord]
) -> tuple[set[tuple[str, str]], set[str]]:
    pairs: set[tuple[str, str]] = set()
    projects: set[str] = set()
    for ev_id in entity.evidence_ids:
        ev = evidence_by_id.get(ev_id)
        if ev is None:
            continue
        props = ev.properties.to_dict()
        si = props.get("source_instance")
        rid = props.get("revision_id")
        if isinstance(si, str) and isinstance(rid, str):
            pairs.add((si, rid))
        proj = props.get("project")
        if isinstance(proj, str) and proj.strip():
            projects.add(proj.strip())
    return pairs, projects


def _verify_index_barrier(
    kb: KnowledgeBase,
    manifest: CorpusManifest,
    *,
    pinned_at: datetime,
    on_progress: ProgressCallback | None,
) -> tuple[str, float]:
    """Sync and verify the sealed ABox generation exactly matches the manifest pin."""
    t_idx = perf_counter()
    try:
        generation_id = kb.sync_index(as_of=pinned_at, on_progress=on_progress)
        status = kb.index_status(as_of=pinned_at)
    except Exception as exc:
        raise CorpusLinkingError(
            f"Corpus index barrier failed: {exc}",
            phase="indexing",
            manifest=manifest,
        ) from exc
    if not status.ready or status.generation_id != generation_id:
        raise CorpusLinkingError(
            f"Corpus index generation is not ready (reason={status.reason})",
            phase="indexing",
            manifest=manifest,
        )
    if (
        status.indexed_commit != manifest.commit_horizon
        or status.graph_commit != manifest.commit_horizon
    ):
        raise CorpusLinkingError(
            "Workspace commit drifted from corpus manifest pin "
            f"(expected commit {manifest.commit_horizon}, got graph={status.graph_commit}, "
            f"indexed={status.indexed_commit})",
            phase="indexing",
            manifest=manifest,
        )
    return generation_id, (perf_counter() - t_idx) * 1000.0


def _collect_corpus_state(
    kb: KnowledgeBase,
    manifest: CorpusManifest,
    *,
    pinned_at: datetime,
) -> tuple[
    ReadView,
    dict[str, EntityRecord],
    tuple[RelationshipRecord, ...],
    dict[str, EvidenceRecord],
    dict[tuple[str, str], CorpusObservationEntry],
    list[str],
    int,
]:
    """Load the pinned graph slice and verify every manifest observation still exists."""
    obs_by_pair: dict[tuple[str, str], CorpusObservationEntry] = {
        (entry.source_instance, entry.revision_id): entry for entry in manifest.observations
    }
    incomplete: list[str] = []
    skipped = 0
    with kb.read_view(
        as_of=pinned_at,
        through_commit=manifest.commit_horizon,
        limits=_CORPUS_READ_LIMITS,
    ) as session:
        scope = session.scope
        if manifest.observations:
            obs_ids = tuple(entry.observation_id for entry in manifest.observations)
            obs_res = session.reader.read(
                ContextRequest(
                    subject_id="corpus:observations",
                    scope=scope,
                    query=KnowledgeQuery(entity_ids=obs_ids, relationship_ids=()),
                )
            )
            present_obs = {e.entity_id for e in obs_res.entities}
            for entry in manifest.observations:
                if entry.observation_id not in present_obs:
                    obs_by_pair.pop((entry.source_instance, entry.revision_id), None)
                    incomplete.append(f"missing-observation:{entry.revision_id}")
                    skipped += 1

        full = session.reader.read(ContextRequest(subject_id="corpus:snapshot", scope=scope))
        if full.status != ResultStatus.COMPLETE or full.gaps:
            incomplete.append("pinned-snapshot-incomplete")

    entities_by_id = {e.entity_id: e for e in full.entities}
    positive_edges = tuple(r for r in full.relationships if positive_edge(r))
    evidence_by_id = {ev.evidence_id: ev for ev in full.evidence}
    return scope, entities_by_id, positive_edges, evidence_by_id, obs_by_pair, incomplete, skipped


def _extract_subject_mentions(
    entities_by_id: Mapping[str, EntityRecord],
    positive_edges: Sequence[RelationshipRecord],
    evidence_by_id: Mapping[str, EvidenceRecord],
    active_obs: Mapping[tuple[str, str], CorpusObservationEntry],
) -> tuple[list[_SubjectMention], dict[str, set[tuple[str, str]]], dict[str, set[str]]]:
    """Reconstruct subject mentions and corpus entity membership strictly from persisted rows."""
    chunk_text: dict[str, str] = {}
    for ent in entities_by_id.values():
        if "Chunk" in ent.labels:
            txt = ent.properties.to_dict().get("text")
            if isinstance(txt, str):
                chunk_text[ent.entity_id] = txt

    corpus_entity_revs: dict[str, set[tuple[str, str]]] = {}
    corpus_entity_sources: dict[str, set[str]] = {}
    neighbor_map = _neighbor_name_map(tuple(entities_by_id.values()), positive_edges)
    subjects: list[_SubjectMention] = []

    for ent in entities_by_id.values():
        if _INTERNAL_LABELS.intersection(ent.labels):
            continue
        ev_pairs, projects = _evidence_revisions(ent, evidence_by_id)
        active_pairs = ev_pairs & active_obs.keys()
        if not active_pairs:
            continue
        corpus_entity_revs[ent.entity_id] = active_pairs
        corpus_entity_sources[ent.entity_id] = {
            f"{si}\x00{active_obs[(si, rid)].source_key}" for si, rid in active_pairs
        }
        props = ent.properties.to_dict()
        if props.get("origin") != "extracted":
            continue
        mention_rev = props.get("mention_revision_id")
        mention_si = props.get("mention_source_instance")
        if (
            isinstance(mention_si, str)
            and isinstance(mention_rev, str)
            and (mention_si, mention_rev) in active_obs
        ):
            primary_pair = (mention_si, mention_rev)
        else:
            primary_pair = min(active_pairs)
        entry = active_obs[primary_pair]
        passage_id = props.get("mention_passage_id")
        passage_id_str = passage_id if isinstance(passage_id, str) else None
        base_text = chunk_text.get(passage_id_str, "") if passage_id_str else ""
        nbr_names = sorted(neighbor_map.get(ent.entity_id, ()))
        context_text = " ".join(part for part in (base_text, *nbr_names) if part)
        local_key = props.get("mention_local_key")
        mention_key = (
            f"{primary_pair[1]}:{passage_id_str or ''}:{local_key}"
            if isinstance(local_key, str)
            else f"{primary_pair[1]}:{ent.entity_id}"
        )
        raw_skey = props.get("source_key")
        explicit_source_id = (
            raw_skey
            if isinstance(raw_skey, str)
            and not raw_skey.startswith("corpus-mention:")
            and not raw_skey.startswith("semantic:")
            else None
        )
        proj = props.get("project")
        resolved_proj = (
            proj
            if isinstance(proj, str) and proj.strip()
            else (min(projects) if projects else None)
        )
        subjects.append(
            _SubjectMention(
                entity=ent,
                mention_key=mention_key,
                name=display_name(ent),
                class_id=_entity_class_id(ent),
                revision_id=primary_pair[1],
                source_instance=primary_pair[0],
                source_key=entry.source_key,
                passage_id=passage_id_str,
                passage_text=context_text,
                project=resolved_proj,
                explicit_source_id=explicit_source_id,
            )
        )

    subjects.sort(
        key=lambda s: (
            s.revision_id,
            s.passage_id or "",
            s.mention_key,
            s.entity.entity_id,
        )
    )
    return subjects, corpus_entity_revs, corpus_entity_sources


def _evaluate_subject(
    kb: KnowledgeBase,
    subj: _SubjectMention,
    *,
    manifest: CorpusManifest,
    scope: ReadView,
    pinned_at: datetime,
    generation_id: str,
    active_ont_fp: str | None,
    ontology_release: Any,
    ancestors: Mapping[str, frozenset[str]],
    entities_by_id: Mapping[str, EntityRecord],
    corpus_entity_revs: Mapping[str, set[tuple[str, str]]],
    corpus_entity_sources: Mapping[str, set[str]],
    active_obs: Mapping[tuple[str, str], CorpusObservationEntry],
    all_projects: Mapping[str, frozenset[str]],
    all_neighbors: Mapping[str, frozenset[str]],
    same_doc_counts: Mapping[str, int],
    top_k: int,
    candidate_threshold: float,
    ambiguity_margin: float,
    allow_same_source_revisions: bool,
) -> CorpusLinkSuggestion:
    subj_doc_key = f"{subj.source_instance}\x00{subj.source_key or ''}"
    aliases = _entity_aliases(subj.entity)
    query_text = " ".join(aliases)
    same_doc_n = same_doc_counts.get(subj_doc_key, 1)
    fetch_k = min(256, max(top_k * 4, top_k + same_doc_n + 16))
    retrieved = retrieve_local(
        kb._graph,
        kb._index_dir,
        query_text,
        mode="hybrid",
        embedder=kb._embeddings,
        ontology_fingerprint=active_ont_fp,
        ontology_release=ontology_release,
        top_k=fetch_k,
        hops=0,
        seed_kinds=("entity",),
        as_of=pinned_at,
    )
    candidate_records: list[EntityRecord] = []
    for hit in retrieved.entities:
        cid = hit.id
        if cid == subj.entity.entity_id or cid not in corpus_entity_revs:
            continue
        cand_revs = corpus_entity_revs[cid]
        if all(rid == subj.revision_id for _, rid in cand_revs):
            continue
        if not allow_same_source_revisions and corpus_entity_sources.get(cid, set()) <= {
            subj_doc_key
        }:
            continue
        cand_rec = entities_by_id.get(cid)
        if cand_rec is None:
            continue
        if not _classes_compatible(subj.class_id, _entity_class_id(cand_rec), ancestors):
            continue
        candidate_records.append(cand_rec)
        if len(candidate_records) >= max(top_k * 2, 10):
            break

    candidate_records.sort(key=lambda r: r.entity_id)
    exp_fp = json_fingerprint(
        [
            _CORPUS_LINKER_VERSION,
            generation_id,
            manifest.commit_horizon,
            subj.entity.entity_id,
            [[r.entity_id, r.version_id] for r in candidate_records],
        ]
    )
    prior_bundle = PriorContextBundle(
        requested_strategy="corpus",
        effective_strategy="corpus",
        exposure_fingerprint=exp_fp,
        valid_time=pinned_at.isoformat(),
        info_horizon=pinned_at.isoformat(),
        generation_id=generation_id,
        scope=scope,
        exposure_result=None,
        entities=tuple(candidate_records),
        relationships=(),
        passages=(),
        entity_projects={
            r.entity_id: all_projects.get(r.entity_id, frozenset()) for r in candidate_records
        },
        neighbor_names={
            r.entity_id: all_neighbors.get(r.entity_id, frozenset()) for r in candidate_records
        },
    )
    proxy = _SubjectProxy(
        local_key=subj.mention_key,
        name=subj.name,
        class_id=subj.class_id,
        source_id=subj.explicit_source_id,
    )
    (raw_suggestion,) = suggest_links(
        (proxy,),
        prior_bundle,
        ontology_release=ontology_release,
        passage_text=subj.passage_text,
        passage_metadata={"project": subj.project} if subj.project else {},
        candidate_threshold=candidate_threshold,
        ambiguity_margin=ambiguity_margin,
    )
    cand_items: list[CorpusLinkCandidate] = []
    for match in raw_suggestion.candidates[:top_k]:
        crec = entities_by_id.get(match.entity_id)
        c_revs = corpus_entity_revs.get(match.entity_id, set())
        other_revs = sorted((si, rid) for si, rid in c_revs if rid != subj.revision_id)
        c_rev_id = other_revs[0][1] if other_revs else None
        c_src_key = (
            active_obs[other_revs[0]].source_key
            if other_revs and other_revs[0] in active_obs
            else None
        )
        cand_items.append(
            CorpusLinkCandidate(
                entity_id=match.entity_id,
                name=match.name,
                class_id=match.class_id,
                score=match.score,
                features=match.features,
                revision_id=c_rev_id,
                source_key=c_src_key,
                evidence_ids=() if crec is None else crec.evidence_ids,
            )
        )
    return CorpusLinkSuggestion(
        subject_entity_id=subj.entity.entity_id,
        subject_mention_key=subj.mention_key,
        subject_name=subj.name,
        subject_class=subj.class_id,
        subject_revision_id=subj.revision_id,
        subject_source_key=subj.source_key,
        subject_passage_id=subj.passage_id,
        subject_evidence_ids=subj.entity.evidence_ids,
        status=raw_suggestion.status,
        candidates=tuple(cand_items),
        exposure_fingerprint=raw_suggestion.exposure_fingerprint,
        resolution_pinned_at=pinned_at.isoformat(),
        resolution_commit=manifest.commit_horizon,
        generation_id=generation_id,
        supporting_mentions=(subj.mention_key,),
    )


def _record_suggestion(
    suggestion: CorpusLinkSuggestion,
    deduped: dict[tuple[str, tuple[str, ...]], CorpusLinkSuggestion],
    order: list[tuple[str, tuple[str, ...]]],
    sink: Callable[[CorpusLinkSuggestion], None] | None,
) -> None:
    dedupe_key = (
        suggestion.subject_entity_id,
        tuple(c.entity_id for c in suggestion.candidates),
    )
    existing = deduped.get(dedupe_key)
    if existing is not None:
        merged_mentions = tuple(
            dict.fromkeys((*existing.supporting_mentions, *suggestion.supporting_mentions))
        )
        deduped[dedupe_key] = CorpusLinkSuggestion(
            subject_entity_id=existing.subject_entity_id,
            subject_mention_key=existing.subject_mention_key,
            subject_name=existing.subject_name,
            subject_class=existing.subject_class,
            subject_revision_id=existing.subject_revision_id,
            subject_source_key=existing.subject_source_key,
            subject_passage_id=existing.subject_passage_id,
            subject_evidence_ids=existing.subject_evidence_ids,
            status=existing.status,
            candidates=existing.candidates,
            exposure_fingerprint=existing.exposure_fingerprint,
            resolution_pinned_at=existing.resolution_pinned_at,
            resolution_commit=existing.resolution_commit,
            generation_id=existing.generation_id,
            supporting_mentions=merged_mentions,
        )
    else:
        deduped[dedupe_key] = suggestion
        order.append(dedupe_key)
        if sink is not None:
            sink(suggestion)


def link_corpus(
    kb: KnowledgeBase,
    manifest: CorpusManifest,
    *,
    top_k: int = 5,
    hops: int = 1,
    page_size: int = 64,
    max_suggestions: int | None = None,
    candidate_threshold: float = 0.70,
    ambiguity_margin: float = 0.15,
    allow_same_source_revisions: bool = False,
    sink: Callable[[CorpusLinkSuggestion], None] | None = None,
    on_progress: ProgressCallback | None = None,
    cancel_event: Event | None = None,
) -> CorpusLinkReport:
    """Run (or retry) the pinned pass-two index barrier and cross-document linker.

    Suggestion-only: never merges, renames, or rewrites facts. Safe to retry after a
    transient indexing or linking failure without repeating pass-one extraction.
    """
    validate_progress_callback(on_progress)
    validate_cancel_event(cancel_event)
    validate_corpus_preflight(
        kb,
        pipeline=None,
        top_k=top_k,
        hops=hops,
        page_size=page_size,
        candidate_threshold=candidate_threshold,
        ambiguity_margin=ambiguity_margin,
        allow_same_source_revisions=allow_same_source_revisions,
        sink=sink,
    )
    if max_suggestions is not None and (type(max_suggestions) is not int or max_suggestions < 1):
        raise ValueError("max_suggestions must be a positive integer")
    active_ont_fp = None if kb._ontology is None else kb._ontology.fingerprint
    if manifest.ontology_fingerprint != active_ont_fp:
        raise CorpusLinkingError(
            "Workspace ontology fingerprint does not match corpus manifest "
            f"(expected {manifest.ontology_fingerprint!r}, got {active_ont_fp!r})",
            phase="linking",
            manifest=manifest,
        )

    t_start = perf_counter()
    pinned_at = ensure_utc(datetime.fromisoformat(manifest.pinned_at))
    linker_fp = corpus_linker_fingerprint(
        top_k=top_k,
        hops=hops,
        candidate_threshold=candidate_threshold,
        ambiguity_margin=ambiguity_margin,
        allow_same_source_revisions=allow_same_source_revisions,
    )
    emit_progress(
        on_progress,
        ProgressUpdate(
            operation="link_corpus",
            phase="started",
            message=f"Starting corpus linking for manifest {manifest.manifest_id[:16]}",
        ),
    )

    try:
        if cancel_event is not None and cancel_event.is_set():
            raise IngestCancelledError("Corpus linking cancelled before index barrier")
        generation_id, index_elapsed_ms = _verify_index_barrier(
            kb, manifest, pinned_at=pinned_at, on_progress=on_progress
        )
        t_link = perf_counter()
        (
            scope,
            entities_by_id,
            positive_edges,
            evidence_by_id,
            active_obs,
            incomplete_reasons,
            skipped_obs,
        ) = _collect_corpus_state(kb, manifest, pinned_at=pinned_at)
        subjects, corpus_entity_revs, corpus_entity_sources = _extract_subject_mentions(
            entities_by_id, positive_edges, evidence_by_id, active_obs
        )
        ontology_release = None if kb._ontology is None else kb._ontology._release
        ancestors = _class_ancestors(ontology_release)
        all_projects = _entity_projects(tuple(entities_by_id.values()), evidence_by_id)
        all_neighbors = _neighbor_name_map(tuple(entities_by_id.values()), positive_edges)
        same_doc_counts: dict[str, int] = {}
        for sources_set in corpus_entity_sources.values():
            for dkey in sources_set:
                same_doc_counts[dkey] = same_doc_counts.get(dkey, 0) + 1

        matched = ambiguous = unresolved = failed = 0
        evaluated = 0
        deduped: dict[tuple[str, tuple[str, ...]], CorpusLinkSuggestion] = {}
        suggestions_order: list[tuple[str, tuple[str, ...]]] = []

        with log_stage(
            "kb.link_corpus",
            manifest=manifest.manifest_id[:16],
            subjects=len(subjects),
            commit=manifest.commit_horizon,
        ):
            for page_start in range(0, len(subjects), page_size):
                for subj in subjects[page_start : page_start + page_size]:
                    if cancel_event is not None and cancel_event.is_set():
                        raise IngestCancelledError(
                            f"Corpus linking cancelled after {evaluated}/{len(subjects)} subject(s)"
                        )
                    try:
                        suggestion = _evaluate_subject(
                            kb,
                            subj,
                            manifest=manifest,
                            scope=scope,
                            pinned_at=pinned_at,
                            generation_id=generation_id,
                            active_ont_fp=active_ont_fp,
                            ontology_release=ontology_release,
                            ancestors=ancestors,
                            entities_by_id=entities_by_id,
                            corpus_entity_revs=corpus_entity_revs,
                            corpus_entity_sources=corpus_entity_sources,
                            active_obs=active_obs,
                            all_projects=all_projects,
                            all_neighbors=all_neighbors,
                            same_doc_counts=same_doc_counts,
                            top_k=top_k,
                            candidate_threshold=candidate_threshold,
                            ambiguity_margin=ambiguity_margin,
                            allow_same_source_revisions=allow_same_source_revisions,
                        )
                    except Exception as exc:
                        failed += 1
                        incomplete_reasons.append(f"retrieval-failed:{subj.mention_key}:{exc}")
                        continue

                    evaluated += 1
                    if suggestion.status in {"candidate", "reused_exact_id"}:
                        matched += 1
                    elif suggestion.status == "ambiguous":
                        ambiguous += 1
                    else:
                        unresolved += 1
                    _record_suggestion(suggestion, deduped, suggestions_order, sink)
                    emit_progress(
                        on_progress,
                        ProgressUpdate(
                            operation="link_corpus",
                            phase="linking",
                            item_index=evaluated - 1,
                            source_key=subj.source_key,
                            revision_id=subj.revision_id,
                            completed_items=evaluated,
                            processed_items=evaluated,
                            total_items=len(subjects),
                            elapsed_ms=(perf_counter() - t_start) * 1000.0,
                            message=(
                                f"Linked {evaluated}/{len(subjects)} mention(s): "
                                f"{subj.name} -> {suggestion.status}"
                            ),
                        ),
                    )

        ordered_suggestions = [deduped[key] for key in suggestions_order]
        if max_suggestions is not None and len(ordered_suggestions) > max_suggestions:
            ordered_suggestions = ordered_suggestions[:max_suggestions]
            incomplete_reasons.append(f"suggestions-capped:{max_suggestions}")

        linking_elapsed_ms = (perf_counter() - t_link) * 1000.0
        total_elapsed_ms = (perf_counter() - t_start) * 1000.0
        report = CorpusLinkReport(
            manifest_id=manifest.manifest_id,
            resolution_pinned_at=pinned_at.isoformat(),
            resolution_commit=manifest.commit_horizon,
            generation_id=generation_id,
            ontology_fingerprint=active_ont_fp,
            linker_fingerprint=linker_fp,
            subjects_total=len(subjects),
            subjects_evaluated=evaluated,
            matched=matched,
            ambiguous=ambiguous,
            unresolved=unresolved,
            skipped=skipped_obs,
            failed=failed,
            suggestions=tuple(ordered_suggestions),
            incomplete_reasons=tuple(incomplete_reasons),
            elapsed_ms=total_elapsed_ms,
            index_elapsed_ms=index_elapsed_ms,
            linking_elapsed_ms=linking_elapsed_ms,
        )
        emit_progress(
            on_progress,
            ProgressUpdate(
                operation="link_corpus",
                phase="completed",
                completed_items=evaluated,
                skipped_items=skipped_obs,
                processed_items=evaluated + skipped_obs,
                total_items=len(subjects),
                elapsed_ms=total_elapsed_ms,
                message=(
                    f"Corpus linking finished ({matched} matched, {ambiguous} ambiguous, "
                    f"{unresolved} unresolved) in {total_elapsed_ms:.1f}ms"
                ),
            ),
        )
        _LOGGER.info(
            "Corpus linking finished in %.1fms (index=%.1fms link=%.1fms): "
            "subjects=%d matched=%d ambiguous=%d unresolved=%d skipped=%d failed=%d",
            total_elapsed_ms,
            index_elapsed_ms,
            linking_elapsed_ms,
            evaluated,
            matched,
            ambiguous,
            unresolved,
            skipped_obs,
            failed,
        )
        return report
    except IngestCancelledError as exc:
        emit_progress(
            on_progress,
            ProgressUpdate(
                operation="link_corpus",
                phase="cancelled",
                elapsed_ms=(perf_counter() - t_start) * 1000.0,
                message=str(exc),
                error=str(exc),
            ),
        )
        raise
    except CorpusLinkingError as exc:
        emit_progress(
            on_progress,
            ProgressUpdate(
                operation="link_corpus",
                phase="failed",
                elapsed_ms=(perf_counter() - t_start) * 1000.0,
                message=f"Failed: {exc}",
                error=f"{type(exc).__name__}: {exc}",
            ),
        )
        raise
    except Exception as exc:
        emit_progress(
            on_progress,
            ProgressUpdate(
                operation="link_corpus",
                phase="failed",
                elapsed_ms=(perf_counter() - t_start) * 1000.0,
                message=f"Failed: {exc}",
                error=f"{type(exc).__name__}: {exc}",
            ),
        )
        raise CorpusLinkingError(
            f"Corpus linking failed: {exc}",
            phase="linking",
            manifest=manifest,
        ) from exc


__all__ = [
    "CorpusLinkCandidate",
    "CorpusLinkReport",
    "CorpusLinkSuggestion",
    "CorpusLinkingError",
    "CorpusManifest",
    "CorpusObservationEntry",
    "IngestStrategy",
    "build_corpus_manifest",
    "corpus_linker_fingerprint",
    "link_corpus",
    "validate_corpus_preflight",
]
