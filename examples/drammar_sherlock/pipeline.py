"""Drammar narrative KG and reasoning over *The Hound of the Baskervilles* (Synirmos 0.6.1).

Demonstrates Synirmos 0.6.1 + GestaltDB 0.18.1 end-to-end with **zero direct
``gestaltdb`` imports**, using a single LMDB store over Arthur Conan Doyle's
complete 15-chapter public-domain novel (360,867 bytes):

1. Full-novel capture, parsing, and deterministic chunking via
   ``Synirmos.open()`` and ``KnowledgeStore.ingest_document()``.
2. Drammar narrative ontology (22 classes, 30 object properties with native
   ``Transitive``, ``Symmetric``, ``InverseOf``, and ``PropertyChain`` axioms,
   plus typed ``DatatypeProperty`` attributes) exported as canonical
   ``drammar.ttl`` + ``drammar.policy.json`` and published via
   ``kg.ontologies.publish()``.
3. Two versioned, pinned ``RulePack`` artifacts published via
   ``kg.publish_rule_pack()`` (narrative BDI/OCC/detective rules and
   spatio-temporal alibi rules).
4. Closed-world extraction validation, explicit invalid-triple rejection, and
   durable staging/review via ``KnowledgePublisher`` (``kg.publisher()``).
5. Single-store bitemporal detective deduction (Ch. 12 vs. Ch. 13 portrait
   revelation) via persisted reviewed ``SameAs`` (``kg.merge_entities()``) and
   read-time ``EqualityPolicy`` — zero second store needed.
6. Graph-backed spatio-temporal alibi reasoning via
   ``Session.reasoning().evaluate_range()`` directly over October 1889
   story-world ``ValidInterval`` edges (Ch. 5 vs. Ch. 15 flashback).
7. Native epistemic dramatic irony via ``epistemic_world`` /
   ``holder_agent_id`` + ``kg.publish_world_accessibility()`` +
   ``Session.reasoning().evaluate_epistemic()``.
8. Reviewed cross-chapter synthesis via ``kg.record_synthesis()`` and scoped
   cited retrieval with opt-in ``include_inferred=True``.
9. Two extraction flows share the identical ``propose`` -> validate -> review
   -> publish -> retrieve seam over the same scene chunks:
   - **Default:** real-model extraction with local GLiNER 2.5 **pinned to
     CPU** — the library ``GlinerExtractor`` proposes under its own
     ``resolution:gliner-cpu`` source instance and the run reports observed
     counts, drops, gaps and a cited-retrieval check. Requires
     ``uv sync --extra gliner``; see the example README and
     ``docs/EXTRACTION_GLINER.md``.
   - **Override (``--fixture``):** the deterministic hard-coded walkthrough —
     curated ``DrammarNarrativeExtractor`` scenes plus the full reasoning,
     alibi, epistemic, synthesis and explorer showcase, which all require
     that curated graph.

Run from the repository root (default CPU GLiNER flow)::

    uv sync --extra gliner
    uv run python examples/drammar_sherlock/pipeline.py

With the deterministic hard-coded flow instead of the model::

    uv run python examples/drammar_sherlock/pipeline.py --fixture
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

try:
    from .annotations import (
        OCT_1,
        OCT_6,
        OCT_15,
        STORY_START,
        WATSON_BELIEF_WORLD,
        SceneAnnotation,
        scene_annotations,
    )
    from .drammar_ontology import (
        build_alibi_rule_pack,
        build_drammar_document,
        build_narrative_rule_pack,
        compile_drammar_native,
    )
    from .viewer import (
        _citation_dict,
        _proof_citations,
        collect_explorer_payload,
        write_explorer_html,
    )
except ImportError:  # pragma: no cover - direct script execution
    from annotations import (  # type: ignore[no-redef]
        OCT_1,
        OCT_6,
        OCT_15,
        STORY_START,
        WATSON_BELIEF_WORLD,
        SceneAnnotation,
        scene_annotations,
    )
    from drammar_ontology import (  # type: ignore[no-redef]
        build_alibi_rule_pack,
        build_drammar_document,
        build_narrative_rule_pack,
        compile_drammar_native,
    )
    from viewer import (  # type: ignore[no-redef]
        _citation_dict,
        _proof_citations,
        collect_explorer_payload,
        write_explorer_html,
    )

from synirmos.core.contracts import ArtifactSpec, json_fingerprint
from synirmos.core.documents import SourceSpan
from synirmos.core.extraction import (
    EntityCandidate,
    EvidenceSpan,
    ExtractionCandidates,
    ExtractionOperation,
    RelationCandidate,
    ReviewDecision,
)
from synirmos.core.graph import ApprovalStatus, ApprovedVersionReview, Properties
from synirmos.core.limits import ReadLimits
from synirmos.core.reasoning import (
    EpistemicQuery,
    EqualityPolicy,
    GroundFact,
    PointReasoningLimits,
    WorldAccessibility,
)
from synirmos.core.supports import ReviewedEqualityMerge
from synirmos.core.synthesis import SynthesisClaim, SynthesisDecision, SynthesisSpan
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.extraction.gliner import CPU_TEST_MODEL_ID
from synirmos.facade import IngestedDocument, KnowledgePublisher, KnowledgeStore
from synirmos.governance import Synirmos, TrustedAccess
from synirmos.parsing.chunking import ChunkingSettings, LangChainChunker
from synirmos.parsing.text import TextParser
from synirmos.processing.ontology.gliner import gliner_for_release
from synirmos.resolution import ResolutionMap
from synirmos.storage.mappings.accessibility import WorldAccessMapper
from synirmos.storage.mappings.equality import EqualityMapper
from synirmos.storage.mappings.rule_pack import RulePackMapper
from synirmos.storage.mappings.synthesis import SynthesisMapper
from synirmos.storage.write_policy import WritePolicy

ASSET_PATH = Path(__file__).resolve().parent / "assets" / "hound_of_the_baskervilles.txt"
NOVEL_SHA256 = "3c3e43511782f4be9a74587b2ffdc4d69fd6b982b572659375b6d41a4acb7f2b"

RUN_ID = "run:drammar_sherlock_061"
DOC_SOURCE = "documents:hound_of_the_baskervilles"
RESOLVED_SOURCE = "resolution:drammar"
GLINER_SOURCE = "resolution:gliner-cpu"
REVIEWER_ID = "reviewer:narrative_analyst"

# Ontology & rule packs exist prior to both 1889 story valid time and 2026 reading clocks.
ONTOLOGY_AT = datetime(1889, 5, 1, tzinfo=UTC)
READING_BASE = datetime(2026, 10, 1, tzinfo=UTC)
CHAPTER_HEADING_RE = re.compile(r"^Chapter (\d+)\.\n(.+)$", re.MULTILINE)


@dataclass(frozen=True)
class ChapterSlice:
    """One chapter sliced verbatim from the pinned novel text."""

    number: int
    title: str
    text: str


@dataclass(frozen=True)
class GlinerOptions:
    """Configures the default local GLiNER 2.5 extraction flow (always CPU-pinned).

    ``backend`` injects a GLiNER-shaped stand-in for offline conformance tests;
    real runs leave it ``None`` and the checkpoint loads lazily on first use
    (requires ``uv sync --extra gliner``). The model flow publishes only its own
    reviewed claims under ``GLINER_SOURCE`` and reports counts, drops, gaps and
    a cited-retrieval check; the deterministic hard-coded walkthrough with the
    curated ``DrammarNarrativeExtractor`` graph and the full reasoning showcase
    is the override (``gliner=None``, CLI ``--fixture``).
    """

    model_id: str = CPU_TEST_MODEL_ID
    threshold: float = 0.3
    backend: Any | None = None


#: The extraction flow used when ``run_example`` gets no explicit ``gliner`` option.
DEFAULT_GLINER_OPTIONS = GlinerOptions()


def _gliner_extra_installed() -> bool:
    """True when the optional gliner2 checkpoint backend is importable."""

    return importlib.util.find_spec("gliner2") is not None


def _require_gliner_extra(options: GlinerOptions) -> None:
    """Fail fast, before any store work, when the default flow cannot load a checkpoint."""

    if options.backend is not None or _gliner_extra_installed():
        return
    raise RuntimeError(
        "the example's default extraction flow needs the optional 'gliner' extra "
        "(uv sync --extra gliner), or an injected GlinerOptions.backend; run with "
        "--fixture for the deterministic hard-coded flow that needs no model"
    )


def load_novel_chapters(novel_path: Path = ASSET_PATH) -> tuple[bytes, tuple[ChapterSlice, ...]]:
    """Load the public-domain novel, verify its SHA-256 digest, and split its 15 chapters."""

    raw = novel_path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != NOVEL_SHA256:
        raise ValueError(f"Unexpected novel SHA-256: {digest} != {NOVEL_SHA256}")
    text = raw.decode("utf-8")
    matches = list(CHAPTER_HEADING_RE.finditer(text))
    chapters = []
    for index, match in enumerate(matches):
        start = match.start()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        chapters.append(
            ChapterSlice(
                number=int(match.group(1)),
                title=match.group(2).strip(),
                text=text[start:end].strip() + "\n",
            )
        )
    return raw, tuple(chapters)


def _evidence_for_quote(operation: ExtractionOperation, quote: str) -> EvidenceSpan:
    """Ground a quote to exact byte offsets inside the ExtractionSubject span."""

    subject = operation.subject
    char_index = subject.text.find(quote)
    if char_index < 0:
        raise ValueError(f"Quote {quote!r} not found in subject {subject.subject_id}")
    byte_start = subject.span.start + len(subject.text[:char_index].encode("utf-8"))
    byte_end = byte_start + len(quote.encode("utf-8"))
    return EvidenceSpan(
        span=SourceSpan(
            revision_id=subject.span.revision_id,
            content=subject.span.content,
            start=byte_start,
            end=byte_end,
        ),
        quote=quote,
        encoding=subject.revision.encoding,
    )


class DrammarNarrativeExtractor:
    """Offline deterministic Extractor port implementer for one curated Drammar scene.

    Replaces a live LLM/GLiNER call so the example stays 100% offline and
    reproducible while exercising Synirmos's exact ``Extractor`` ->
    ``propose_and_validate`` -> ``StagingStore`` -> ``publish_approved`` seam.
    """

    version = "2"

    def __init__(self, scene: SceneAnnotation) -> None:
        self._scene = scene

    @property
    def task_spec(self) -> ArtifactSpec:
        return ArtifactSpec(
            implementation="examples.drammar_sherlock.pipeline:DrammarNarrativeExtractor",
            implementation_version=self.version,
            config_fingerprint=json_fingerprint({"scene_id": self._scene.scene_id}),
        )

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
        entities = tuple(
            EntityCandidate(
                operation_id=operation.operation_id,
                local_key=spec.local_key,
                name=spec.name,
                class_id=spec.class_id,
                evidence=(_evidence_for_quote(operation, spec.quote),),
                attributes=Properties(spec.attributes),
            )
            for spec in self._scene.entities
        )
        relations = tuple(
            RelationCandidate(
                operation_id=operation.operation_id,
                local_key=spec.local_key,
                subject_key=spec.subject_key,
                predicate_id=spec.predicate_id,
                object_key=spec.object_key,
                polarity=spec.polarity,
                epistemic_world=spec.epistemic_world,
                holder_agent_id=spec.holder_agent_id,
                valid_interval=spec.valid_interval,
                evidence=(_evidence_for_quote(operation, spec.quote),),
            )
            for spec in self._scene.relations
        )
        return ExtractionCandidates(
            operation=operation,
            run_id=run_id,
            entities=entities,
            relations=relations,
        )


def _chapter_timing(chapter_number: int) -> RevisionTiming:
    """Discourse clock: chapter N becomes knowable at reading day N; story valid from May 1889."""

    observed = READING_BASE + timedelta(days=chapter_number)
    return RevisionTiming(
        valid=ValidInterval(start=STORY_START),
        observed_at=observed,
        info_horizon=observed,
    )


def _find_chunk_for_scene(ingested: IngestedDocument, scene: SceneAnnotation):
    """Select the exact deterministic chunk containing the scene's verbatim anchor quote."""

    for chunk in ingested.chunks:
        text = chunk.span.extract(ingested.data).decode("utf-8")
        if scene.anchor_quote in text:
            return chunk
    raise LookupError(
        f"Anchor quote {scene.anchor_quote!r} not found in any chunk of Chapter {scene.chapter}"
    )


def _store_sources_and_collections(*, flow: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """All finite source instances and collection IDs owned by this single LMDB store."""

    rule_mapper = RulePackMapper()
    eq_mapper = EqualityMapper()
    access_mapper = WorldAccessMapper()
    synth_mapper = SynthesisMapper()
    # Least privilege: only the resolved source the selected flow actually writes.
    resolved_source = RESOLVED_SOURCE if flow == "fixture" else GLINER_SOURCE
    sources = (
        "ontology:releases",
        DOC_SOURCE,
        resolved_source,
        rule_mapper.source_instance,
        eq_mapper.source_instance,
        access_mapper.source_instance,
        synth_mapper.source_instance,
    )
    collections = (
        *KnowledgeStore.collections_for(
            DOC_SOURCE,
            include_ontology=True,
            include_resolved=True,
            resolved_source=resolved_source,
        ),
        rule_mapper.collection_id,
        eq_mapper.collection_id,
        access_mapper.collection_id,
        synth_mapper.collection_id,
    )
    return sources, collections


def _demo_schema_rejection(
    publisher: KnowledgePublisher,
    ingested_ch2: IngestedDocument,
    scene: SceneAnnotation,
    session,
) -> tuple[str, ...]:
    """Prove Synirmos rejects an invalid Drammar triple (PhysicalClue --[has_goal]--> Goal)."""

    chunk = _find_chunk_for_scene(ingested_ch2, scene)

    class InvalidTripleExtractor:
        version = "1"

        def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
            ev = _evidence_for_quote(operation, "footprints of a gigantic hound")
            return ExtractionCandidates(
                operation=operation,
                run_id=run_id,
                entities=(
                    EntityCandidate(
                        operation_id=operation.operation_id,
                        local_key="clue",
                        name="The Gigantic Hound",
                        class_id="onto:physical_clue",
                        evidence=(ev,),
                    ),
                    EntityCandidate(
                        operation_id=operation.operation_id,
                        local_key="goal",
                        name="Spurious Clue Goal",
                        class_id="onto:goal",
                        evidence=(ev,),
                    ),
                ),
                relations=(
                    RelationCandidate(
                        operation_id=operation.operation_id,
                        local_key="r_bad",
                        subject_key="clue",
                        predicate_id="onto:has_goal",
                        object_key="goal",
                        evidence=(ev,),
                    ),
                ),
            )

    proposal = publisher.propose(
        ingested_ch2, InvalidTripleExtractor(), session=session, span=chunk
    )
    assert proposal.candidates.relations == (), "Invalid domain triple must be rejected"
    assert proposal.gaps, "Rejected triple must emit an explicit CoverageGap"
    return tuple(f"{gap.code}: {gap.message}" for gap in proposal.gaps)


def _link_same_character_mentions(
    resolution: ResolutionMap,
    proposals: list[tuple[SceneAnnotation, object]],
) -> tuple[ResolutionMap, dict[str, str], dict[str, str]]:
    """Unify repeated mentions of each already-known role while keeping Stapleton != Rodger."""

    by_role: dict[str, list[tuple[str, str, str]]] = {}
    role_names: dict[str, str] = {}
    for scene, proposal in proposals:
        source_instance = proposal.candidates.operation.subject.visibility.source_instance
        for spec, candidate in zip(scene.entities, proposal.candidates.entities, strict=True):
            mid = f"{source_instance}:{candidate.candidate_id}"
            by_role.setdefault(spec.role_id, []).append((mid, candidate.class_id, candidate.name))
            role_names[spec.role_id] = spec.name

    canonical_by_role: dict[str, str] = {}
    names_by_id: dict[str, str] = {}
    for role_id, entries in sorted(by_role.items()):
        resolved_ids = [resolution.resolve(mid, cls, name)[0] for mid, cls, name in entries]
        primary = resolved_ids[0]
        for index, other in enumerate(resolved_ids[1:], start=1):
            if other != primary:
                decision = ReviewDecision(
                    decision_id=f"decision:coref:{role_id}:{index}",
                    status=ApprovalStatus.APPROVED,
                    actor_id=REVIEWER_ID,
                    decided_at=READING_BASE + timedelta(days=15),
                    rationale=f"Same narrative role {role_id!r} across chapters.",
                )
                resolution.merge(primary, other, review=decision)
        canonical_by_role[role_id] = primary
        names_by_id[primary] = role_names[role_id]
    return resolution, canonical_by_role, names_by_id


def _run_gliner_pass(
    kg,
    *,
    published,
    policy: WritePolicy,
    access: TrustedAccess,
    scene_chunks: dict[str, tuple[IngestedDocument, object]],
    scenes: tuple[SceneAnnotation, ...],
    options: GlinerOptions,
    root: Path,
) -> dict:
    """Default extraction flow: real local GLiNER 2.5 proposals, pinned to CPU.

    Proposals from the library ``GlinerExtractor`` travel the identical
    ``propose`` -> validate -> review -> publish -> retrieve seam as the
    hard-coded flow, under the model's own ``GLINER_SOURCE`` provenance so
    model claims and curated fixture claims never share a source. Model
    output is not asserted to reproduce the curated Drammar graph; counts,
    drops and gaps are simply reported as observed.
    """

    publisher = kg.publisher(
        ontology=published,
        policy=policy,
        staging_path=root / "staging" / "gliner_staging.jsonl",
        resolution=ResolutionMap(),
        source_instance=GLINER_SOURCE,
    )
    extractor = gliner_for_release(
        # The release's class/predicate names and definitions condition the
        # model's open-vocabulary schema; domain/range stays enforced by
        # closed-world validation, not inference.
        published.release,
        model_id=options.model_id,
        device="cpu",  # Pinned: this example never touches an accelerator.
        threshold=options.threshold,
        backend=options.backend,
    )
    report_totals = {
        "backend_calls": 0,
        "entities_seen": 0,
        "relations_seen": 0,
        "dropped_off_schema": 0,
        "dropped_ungrounded": 0,
        "dropped_low_confidence": 0,
        "dropped_dangling": 0,
        "truncated": 0,
    }
    by_class: dict[str, int] = {}
    by_predicate: dict[str, int] = {}
    gap_codes: list[str] = []
    scenes_with_candidates = 0
    entities_published = 0
    relations_published = 0
    with kg.session(
        ontology=published,
        access=access,
        known_at=ReadPoint(valid_time=OCT_15, info_horizon=READING_BASE + timedelta(days=15)),
    ) as gliner_session:
        for scene in scenes:
            ingested, chunk = scene_chunks[scene.scene_id]
            proposal = publisher.propose(ingested, extractor, session=gliner_session, span=chunk)
            report = extractor.report
            for key in report_totals:
                report_totals[key] += getattr(report, key)
            gap_codes.extend(gap.code for gap in proposal.gaps)
            candidates = proposal.candidates
            if candidates.entities or candidates.relations:
                scenes_with_candidates += 1
                entities_published += len(candidates.entities)
                relations_published += len(candidates.relations)
                for entity in candidates.entities:
                    by_class[entity.class_id] = by_class.get(entity.class_id, 0) + 1
                for relation in candidates.relations:
                    by_predicate[relation.predicate_id] = (
                        by_predicate.get(relation.predicate_id, 0) + 1
                    )
                decision = ReviewDecision(
                    decision_id=f"decision:approve-gliner:{scene.scene_id}",
                    status=ApprovalStatus.APPROVED,
                    actor_id=REVIEWER_ID,
                    decided_at=READING_BASE + timedelta(days=15),
                    rationale=(
                        "Batch-reviewed local GLiNER CPU proposals; every published "
                        "candidate is byte-grounded and schema-admissible."
                    ),
                )
                publisher.publish(proposal, decision=decision, prepare_reads=False)
        publisher.prepare_reads()

    with kg.session(
        ontology=published,
        access=access,
        known_at=ReadPoint(valid_time=OCT_15, info_horizon=READING_BASE + timedelta(days=15)),
    ) as retrieval_session:
        retrieval = retrieval_session.retrieve(
            "Sherlock Holmes", top_k=3, max_hops=2, include_inferred=False
        )
    return {
        "model_id": extractor.model_id,
        "device": extractor.device,
        "threshold": extractor.threshold,
        "scenes_proposed": len(scenes),
        "scenes_with_candidates": scenes_with_candidates,
        "entities_published": entities_published,
        "relations_published": relations_published,
        "by_class": dict(sorted(by_class.items())),
        "by_predicate": dict(sorted(by_predicate.items())),
        "report_totals": report_totals,
        "gap_codes": sorted(set(gap_codes)),
        "retrieval_status": retrieval["status"],
        "retrieval_citations": len(retrieval["citations"]),
        "uncited_record_ids": retrieval["uncited_record_ids"],
    }


def _format_fact(fact: GroundFact, names: dict[str, str]) -> str:
    return (
        f"({names.get(fact.subject, fact.subject)}) "
        f"--[{fact.predicate}]--> "
        f"({names.get(fact.object, fact.object)})"
    )


def _summarize_inferred(item, names: dict[str, str]) -> dict:
    quotes = sorted({c.quote for leaf in item.leaves for c in leaf.citations})
    root_rule = next(
        (step.rule_id for step in item.steps if step.conclusion == item.fact),
        item.steps[0].rule_id if item.steps else None,
    )
    return {
        "inferred": _format_fact(item.fact, names),
        "rule_id": root_rule,
        "supporting_quotes": quotes,
        "gaps": [gap.code for gap in item.gaps],
    }


def run_example(
    workspace_dir: Path | None = None,
    *,
    html_output: str | Path | None = None,
    include_ui_payload: bool = False,
    gliner: GlinerOptions | None = DEFAULT_GLINER_OPTIONS,
) -> dict:
    """Execute the Sherlock Holmes Drammar walkthrough in one store.

    The default extraction flow is the real local GLiNER 2.5 model, always
    pinned to CPU: it proposes over the 14 curated scene chunks through the
    same ``propose`` -> validate -> review -> publish -> retrieve seam,
    publishes reviewed model claims under ``GLINER_SOURCE`` and adds only a
    ``"gliner"`` report (counts, drops, gaps, cited retrieval) to the summary.
    It requires the ``gliner`` extra or an injected ``GlinerOptions.backend``.

    Pass ``gliner=None`` (CLI ``--fixture``) for the deterministic hard-coded
    flow: curated ``DrammarNarrativeExtractor`` proposals plus the full
    showcase — closed-world rejection, reviewed SameAs merges, alibi and
    epistemic reasoning, synthesis, retrieval and the optional HTML explorer.
    The explorer options belong to that flow only.
    """

    if gliner is not None and (html_output is not None or include_ui_payload):
        raise ValueError(
            "html_output/include_ui_payload belong to the hard-coded flow: "
            "pass gliner=None (CLI --fixture) to render the explorer over the curated graph"
        )
    if gliner is not None:
        _require_gliner_extra(gliner)

    flow = "fixture" if gliner is None else "gliner-cpu"
    raw_novel, chapters = load_novel_chapters()
    _, onto_doc = build_drammar_document(at=ONTOLOGY_AT)
    sources, collections = _store_sources_and_collections(flow=flow)
    policy = WritePolicy(
        principal_id=REVIEWER_ID,
        authorization_fingerprint=json_fingerprint(REVIEWER_ID),
        source_instances=sources,
        collection_ids=collections,
        approvals=(ApprovalStatus.APPROVED,),
    )
    access = TrustedAccess(
        principal_id="analyst:holmes",
        authorization_fingerprint=json_fingerprint("analyst:holmes"),
        source_instances=sources,
        collection_ids=collections,
        approvals=(ApprovalStatus.APPROVED,),
        limits=ReadLimits(max_results=10_000, max_output_bytes=32_000_000),
    )

    def _run_in(root: Path) -> dict:
        export_dir = root / "ontology_export"
        store_dir = root / "drammar_sherlock_lmdb"
        staging_path = root / "staging" / "drammar_staging.jsonl"
        reasoning_limits = PointReasoningLimits(
            max_results=2_000,
            max_source_bytes=16 * 1024 * 1024,
        )

        with Synirmos.open(store_dir, run_id=RUN_ID) as kg:
            # 1. Publish Drammar ontology bundle + export canonical Turtle/JSON pair.
            published = kg.ontologies.publish(onto_doc, at=ONTOLOGY_AT, policy=policy)
            compiled = compile_drammar_native(published.release)
            ttl_path, manifest_path = kg.ontologies.export(onto_doc, export_dir, "drammar")

            # 2. Publish both versioned RulePacks (narrative BDI/OCC + spatio-temporal alibi).
            narrative_pack = build_narrative_rule_pack(
                ontology_activation=published.activation_id, created_at=ONTOLOGY_AT
            )
            alibi_pack = build_alibi_rule_pack(
                ontology_activation=published.activation_id, created_at=ONTOLOGY_AT
            )
            narrative_pack_id = kg.publish_rule_pack(narrative_pack, policy=policy)
            alibi_pack_id = kg.publish_rule_pack(alibi_pack, policy=policy)

            # 3. Ingest all 15 chapters of *The Hound of the Baskervilles* via ingest_document().
            parser = TextParser()
            chunker = LangChainChunker(
                ChunkingSettings(chunk_characters=2_600, overlap_characters=240)
            )
            ingested_by_chapter: dict[int, IngestedDocument] = {}
            frozen_reads: dict[str, bytes] = {}
            for chapter in chapters:
                ingested = kg.ingest_document(
                    f"chapter-{chapter.number:02d}",
                    f"Chapter {chapter.number}: {chapter.title}",
                    chapter.text,
                    source_instance=DOC_SOURCE,
                    policy=policy,
                    timing=_chapter_timing(chapter.number),
                    parser=parser,
                    chunker=chunker,
                    approval=ApprovalStatus.APPROVED,
                    media_type="text/plain",
                    prepare_reads=chapter.number == chapters[-1].number,
                )
                ingested_by_chapter[chapter.number] = ingested
                frozen_reads[ingested.revision.revision_id] = ingested.data

            # 4. Locate the 14 curated scene chunks inside the ingested chapters.
            scenes = scene_annotations()
            scene_chunks: dict[str, tuple[IngestedDocument, object]] = {
                scene.scene_id: (
                    ingested_by_chapter[scene.chapter],
                    _find_chunk_for_scene(ingested_by_chapter[scene.chapter], scene),
                )
                for scene in scenes
            }

            if gliner is not None:
                # Default real-model flow: local GLiNER 2.5 on CPU proposes over
                # the same chunks through the same seam. Only observed counts,
                # drops, gaps and a cited-retrieval check are reported; the
                # showcase below needs the curated hard-coded graph (--fixture).
                summary = {
                    "extraction_flow": "gliner-cpu",
                    "novel_sha256": hashlib.sha256(raw_novel).hexdigest(),
                    "chapter_count": len(chapters),
                    "total_chunks": sum(len(doc.chunks) for doc in ingested_by_chapter.values()),
                    "ontology_classes": len(published.release.classes),
                    "ontology_properties": len(published.release.properties),
                    "native_compiled_rules": len(compiled.native.program.rules),
                    "extraction_only_constraints": compiled.binding.extraction_only_constraints,
                    "exported_files": (ttl_path.name, manifest_path.name),
                }
                summary["gliner"] = _run_gliner_pass(
                    kg,
                    published=published,
                    policy=policy,
                    access=access,
                    scene_chunks=scene_chunks,
                    scenes=scenes,
                    options=gliner,
                    root=root,
                )
                return summary

            # ---- Hard-coded flow (CLI --fixture): curated proposals + full showcase ----

            # 5. Propose & validate all 14 Drammar scenes + demonstrate closed-world rejection.
            publisher = kg.publisher(
                ontology=published,
                policy=policy,
                staging_path=staging_path,
                source_instance=RESOLVED_SOURCE,
            )
            proposals: list[tuple[SceneAnnotation, object]] = []
            with kg.session(
                ontology=published,
                access=access,
                known_at=ReadPoint(
                    valid_time=OCT_15, info_horizon=READING_BASE + timedelta(days=15)
                ),
            ) as ingest_session:
                schema_rejection_gaps = _demo_schema_rejection(
                    publisher, ingested_by_chapter[2], scenes[1], ingest_session
                )
                for scene in scenes:
                    ingested, chunk = scene_chunks[scene.scene_id]
                    proposal = publisher.propose(
                        ingested,
                        DrammarNarrativeExtractor(scene),
                        session=ingest_session,
                        span=chunk,
                    )
                    if proposal.gaps:
                        raise AssertionError(
                            f"Unexpected validation gaps for {scene.scene_id}: {proposal.gaps}"
                        )
                    proposals.append((scene, proposal))

            # 6. Register conservative mention resolution (Stapleton != Rodger Baskerville!)
            #    and publish approved proposals at each chapter's reading horizon.
            resolution, canonical_by_role, names_by_id = _link_same_character_mentions(
                publisher.resolution, proposals
            )
            publisher = kg.publisher(
                ontology=published,
                policy=policy,
                staging_path=staging_path,
                resolution=resolution,
                source_instance=RESOLVED_SOURCE,
            )
            for scene, proposal in proposals:
                decision = ReviewDecision(
                    decision_id=f"decision:approve:{scene.scene_id}",
                    status=ApprovalStatus.APPROVED,
                    actor_id=REVIEWER_ID,
                    decided_at=READING_BASE + timedelta(days=scene.chapter),
                    rationale=f"Verified Drammar extraction for {scene.scene_id}.",
                )
                publisher.publish(proposal, decision=decision, prepare_reads=False)

            # 7. Publish Watson's belief accessibility link at Ch. 7's reading clock.
            kg.publish_world_accessibility(
                WorldAccessibility(
                    from_world="world",
                    to_world=WATSON_BELIEF_WORLD,
                    agent="agent:watson",
                    kind="belief",
                ),
                timing=_chapter_timing(7),
                policy=policy,
            )
            publisher.prepare_reads()

            # 8. Chapter 13 Portrait Revelation: persist a reviewed in-store SameAs link
            #    between Jack Stapleton and Rodger Baskerville Line (NO second store!).
            stapleton_id = canonical_by_role["agent:stapleton"]
            rodger_id = canonical_by_role["agent:rodger_baskerville_heir"]
            charles_id = canonical_by_role["agent:sir_charles"]
            henry_id = canonical_by_role["agent:sir_henry"]
            beryl_id = canonical_by_role["agent:beryl_stapleton"]
            barrymore_id = canonical_by_role["agent:barrymore"]
            shadow_id = canonical_by_role["action:regent_street_shadowing"]

            review_policy = policy.model_copy(update={"ontology_release": published.activation_id})
            ch13_review_at = READING_BASE + timedelta(days=13, hours=12)
            merge_decision = ReviewedEqualityMerge(
                left_id=stapleton_id,
                right_id=rodger_id,
                valid=ValidInterval(start=STORY_START),
                review=ApprovedVersionReview(
                    decision_id="decision:ch13_portrait_revelation",
                    actor_id=REVIEWER_ID,
                    decided_at=ch13_review_at,
                    rationale=(
                        "Ch. 13 Hugo Baskerville portrait proves Jack Stapleton "
                        "is the hidden son of Rodger Baskerville."
                    ),
                ),
            )
            with kg.session(
                ontology=published,
                access=access,
                known_at=ReadPoint(valid_time=OCT_15, info_horizon=ch13_review_at),
            ) as merge_session:
                kg.merge_entities(merge_session, merge_decision, policy=review_policy)
            publisher.prepare_reads()

            # 9. Record cross-chapter reviewed synthesis (Ch. 2 footprints + Ch. 13 portrait)
            #    from a fresh head-pinned review session.
            ch2_doc, ch2_chunk = scene_chunks["unit_1b_hound_footprints"]
            ch13_doc, ch13_chunk = scene_chunks["unit_5b_portrait_revelation"]
            synthesis_decision = SynthesisDecision(
                claim=SynthesisClaim(
                    subject_id=stapleton_id,
                    predicate_id="onto:opposes_agent",
                    object_id=charles_id,
                    valid=ValidInterval(start=STORY_START),
                    rationale=(
                        "Ch. 2 hound footprints and Ch. 13 succession revelation jointly "
                        "establish Stapleton's hostility against Sir Charles."
                    ),
                    spans=(
                        SynthesisSpan(
                            evidence_id=ch2_doc.chunk_evidence_ids[ch2_chunk.occurrence_id][0],
                            chunk_occurrence_id=ch2_chunk.occurrence_id,
                            span=ch2_chunk.span,
                            quote=ch2_chunk.span.extract(ch2_doc.data).decode("utf-8"),
                        ),
                        SynthesisSpan(
                            evidence_id=ch13_doc.chunk_evidence_ids[ch13_chunk.occurrence_id][0],
                            chunk_occurrence_id=ch13_chunk.occurrence_id,
                            span=ch13_chunk.span,
                            quote=ch13_chunk.span.extract(ch13_doc.data).decode("utf-8"),
                        ),
                    ),
                ),
                review=ApprovedVersionReview(
                    decision_id="decision:ch13_cross_chapter_synthesis",
                    actor_id=REVIEWER_ID,
                    decided_at=ch13_review_at,
                    rationale="Approved cross-chapter synthesis of Ch. 2 and Ch. 13 spans.",
                ),
            )
            with kg.session(
                ontology=published,
                access=access,
                known_at=ReadPoint(valid_time=OCT_15, info_horizon=ch13_review_at),
            ) as synth_session:
                kg.record_synthesis(
                    synth_session,
                    synthesis_decision,
                    revisions=frozen_reads,
                    policy=review_policy,
                )
            publisher.prepare_reads()

            # 10. Single-store bitemporal reasoning: Ch. 12 (pre-revelation) vs. Ch. 15 (post).
            def _eval_narrative(*, chapter_horizon: int, use_equality: bool):
                point = ReadPoint(
                    valid_time=OCT_15,
                    info_horizon=READING_BASE + timedelta(days=chapter_horizon),
                )
                with kg.session(
                    ontology=published,
                    access=access,
                    known_at=point,
                    rule_pack_id=narrative_pack_id,
                ) as session:
                    res = session.reasoning(
                        frozen_reads=frozen_reads, limits=reasoning_limits
                    ).evaluate(equality=EqualityPolicy() if use_equality else None)
                rep_map = {
                    member: eq_cls.representative
                    for eq_cls in (res.equality.classes if res.equality else ())
                    for member in eq_cls.members
                }
                stap_rep = rep_map.get(stapleton_id, stapleton_id)
                display_names = {
                    **names_by_id,
                    stap_rep: "Jack Stapleton (= Rodger Baskerville Line)"
                    if use_equality and res.equality and res.equality.classes
                    else names_by_id[stapleton_id],
                }
                motives = [
                    _summarize_inferred(item, display_names)
                    for item in res.inferred
                    if item.fact.predicate == "inferred:has_inheritance_motive"
                    and item.fact.subject == stap_rep
                ]
                suspects = [
                    _summarize_inferred(item, display_names)
                    for item in res.inferred
                    if item.fact.predicate == "inferred:prime_suspect_against"
                    and item.fact.subject == stap_rep
                ]
                return {
                    "observed_count": len(res.observed),
                    "inferred_count": len(res.inferred),
                    "inferred_predicates": sorted({item.fact.predicate for item in res.inferred}),
                    "equality_classes": len(res.equality.classes) if res.equality else 0,
                    "stapleton_motive_facts": [m["inferred"] for m in motives],
                    "stapleton_prime_suspect_facts": [s["inferred"] for s in suspects],
                    "stapleton_prime_suspect_proofs": suspects,
                    "gaps": [gap.code for gap in res.gaps],
                }

            pre_revelation = _eval_narrative(chapter_horizon=12, use_equality=True)
            post_without_equality = _eval_narrative(chapter_horizon=15, use_equality=False)
            post_revelation = _eval_narrative(chapter_horizon=15, use_equality=True)

            # 11. Graph-backed spatio-temporal alibi reasoning (Ch. 5 vs. Ch. 15 flashback).
            chapter_by_revision = {
                doc.revision.revision_id: ch_num for ch_num, doc in ingested_by_chapter.items()
            }

            def _eval_alibi(*, chapter_horizon: int) -> list[dict]:
                point = ReadPoint(
                    valid_time=OCT_1,
                    info_horizon=READING_BASE + timedelta(days=chapter_horizon),
                )
                out = []
                with kg.session(
                    ontology=published,
                    access=access,
                    known_at=point,
                    rule_pack_id=alibi_pack_id,
                    event_end=OCT_6,
                ) as session:
                    rng = session.reasoning(
                        frozen_reads=frozen_reads, limits=reasoning_limits
                    ).evaluate_range(window=ValidInterval(start=OCT_1, end=OCT_6))
                    for item in rng.inferred:
                        if item.fact.predicate not in (
                            "inferred:alibi_clears",
                            "inferred:present_for_event",
                        ):
                            continue
                        out.append(
                            {
                                "predicate": item.fact.predicate,
                                "subject": names_by_id.get(item.fact.subject, item.fact.subject),
                                "object": names_by_id.get(item.fact.object, item.fact.object),
                                "valid_start": item.valid.start.date().isoformat(),
                                "valid_end": item.valid.end.date().isoformat()
                                if item.valid.end
                                else None,
                                "quotes": sorted(
                                    {c.quote for leaf in item.leaves for c in leaf.citations}
                                ),
                                "citation_items": _proof_citations(
                                    item.leaves, chapter_by_revision, frozen_reads
                                ),
                            }
                        )
                return sorted(out, key=lambda row: (row["predicate"], row["subject"]))

            alibi_at_ch5 = _eval_alibi(chapter_horizon=5)
            alibi_at_ch15 = _eval_alibi(chapter_horizon=15)

            # 12. Native epistemic dramatic irony (Watson's belief vs. world refutation)
            #     + scoped cited retrieval with opt-in include_inferred=True.
            sibling_fact = GroundFact(
                subject=beryl_id, predicate="onto:sibling_of", object=stapleton_id
            )
            with kg.session(
                ontology=published,
                access=access,
                known_at=ReadPoint(
                    valid_time=OCT_15, info_horizon=READING_BASE + timedelta(days=15)
                ),
            ) as final_session:
                reasoner = final_session.reasoning(
                    frozen_reads=frozen_reads, limits=reasoning_limits
                )
                watson_believes = reasoner.evaluate_epistemic(
                    EpistemicQuery(
                        fact=sibling_fact,
                        world="world",
                        operator="BELIEVES",
                        agent="agent:watson",
                    )
                )
                world_truth = reasoner.evaluate_epistemic(
                    EpistemicQuery(fact=sibling_fact, world="world")
                )
                retrieval_hound = final_session.retrieve(
                    "footprints of a gigantic hound",
                    top_k=3,
                    max_hops=2,
                    include_inferred=True,
                )
                retrieval_portrait = final_session.retrieve(
                    "With designs upon the succession.",
                    top_k=3,
                    max_hops=2,
                    include_inferred=True,
                )

            summary = {
                "extraction_flow": "fixture",
                "novel_sha256": hashlib.sha256(raw_novel).hexdigest(),
                "chapter_count": len(chapters),
                "total_chunks": sum(len(doc.chunks) for doc in ingested_by_chapter.values()),
                "ontology_classes": len(published.release.classes),
                "ontology_properties": len(published.release.properties),
                "native_compiled_rules": len(compiled.native.program.rules),
                "extraction_only_constraints": compiled.binding.extraction_only_constraints,
                "exported_files": (ttl_path.name, manifest_path.name),
                "schema_rejection_gaps": schema_rejection_gaps,
                "merge_decision_id": merge_decision.review.decision_id,
                "synthesis_claim_id": synthesis_decision.claim_id,
                "key_ids": {
                    "stapleton": stapleton_id,
                    "rodger": rodger_id,
                    "sir_charles": charles_id,
                    "sir_henry": henry_id,
                    "barrymore": barrymore_id,
                    "shadowing": shadow_id,
                },
                "pre_revelation_ch12": pre_revelation,
                "post_revelation_no_equality": post_without_equality,
                "post_revelation_ch15": post_revelation,
                "alibi_at_ch5": alibi_at_ch5,
                "alibi_at_ch15": alibi_at_ch15,
                "epistemic": {
                    "watson_believes_sibling": watson_believes.status,
                    "watson_quotes": sorted(
                        {c.quote for s in watson_believes.supports for c in s.leaf.citations}
                    ),
                    "world_sibling_status": world_truth.status,
                    "world_quotes": sorted(
                        {c.quote for s in world_truth.supports for c in s.leaf.citations}
                    ),
                },
                "retrieval_hound": retrieval_hound,
                "retrieval_portrait": retrieval_portrait,
            }

            if html_output is not None or include_ui_payload:
                epistemic_citations = {
                    "watson": _proof_citations(
                        tuple(s.leaf for s in watson_believes.supports),
                        chapter_by_revision,
                        frozen_reads,
                    ),
                    "world": _proof_citations(
                        tuple(s.leaf for s in world_truth.supports),
                        chapter_by_revision,
                        frozen_reads,
                    ),
                }
                synthesis_citations = [
                    _citation_dict(
                        evidence_id=span.evidence_id,
                        quote=span.quote,
                        revision_id=span.span.revision_id,
                        byte_start=span.span.start,
                        byte_end=span.span.end,
                        chapter_by_revision=chapter_by_revision,
                        frozen_reads=frozen_reads,
                    )
                    for span in synthesis_decision.claim.spans
                ]
                ui_payload = collect_explorer_payload(
                    kg=kg,
                    published=published,
                    access=access,
                    narrative_pack_id=narrative_pack_id,
                    reading_base=READING_BASE,
                    oct_15=OCT_15,
                    chapters=chapters,
                    ingested_by_chapter=ingested_by_chapter,
                    frozen_reads=frozen_reads,
                    canonical_by_role=canonical_by_role,
                    names_by_id=names_by_id,
                    reasoning_limits=reasoning_limits,
                    summary=summary,
                    alibi_evidence_by_horizon={5: alibi_at_ch5, 15: alibi_at_ch15},
                    epistemic_citations=epistemic_citations,
                    synthesis_details={"citations": synthesis_citations},
                )
                if html_output is not None:
                    summary["html_output"] = str(write_explorer_html(ui_payload, html_output))
                if include_ui_payload:
                    summary["ui_payload"] = ui_payload

            return summary

    if workspace_dir is not None:
        return _run_in(workspace_dir)
    with TemporaryDirectory(prefix="synirmos-drammar-sherlock-") as tmp:
        return _run_in(Path(tmp))


def _print_gliner_flow(result: dict) -> None:
    """Print the observed report of the default CPU GLiNER extraction flow."""

    gliner = result["gliner"]
    totals = gliner["report_totals"]
    print(
        f"Extraction flow: local GLiNER 2.5 ({gliner['model_id']}, "
        f"device={gliner['device']}, threshold={gliner['threshold']})"
    )
    print()
    print("1. CPU GLiNER propose -> validate -> review -> publish:")
    print(
        f"   - {gliner['scenes_proposed']} scene chunks proposed "
        f"({gliner['scenes_with_candidates']} produced candidates): "
        f"backend_calls={totals['backend_calls']}, "
        f"entities_seen={totals['entities_seen']}, "
        f"relations_seen={totals['relations_seen']}"
    )
    print(
        f"   - published only schema-admissible, byte-grounded candidates after "
        f"review under {GLINER_SOURCE}: {gliner['entities_published']} entities, "
        f"{gliner['relations_published']} relations"
    )
    print(f"   - by class: {gliner['by_class']}")
    print(f"   - by predicate: {gliner['by_predicate']}")
    print(
        f"   - backend drops: off_schema={totals['dropped_off_schema']} "
        f"ungrounded={totals['dropped_ungrounded']} "
        f"low_confidence={totals['dropped_low_confidence']} "
        f"dangling={totals['dropped_dangling']} truncated={totals['truncated']}; "
        f"validation gaps={gliner['gap_codes']}"
    )
    print()
    print("2. Cited retrieval over the model graph:")
    print(
        f"   - 'Sherlock Holmes': status={gliner['retrieval_status']}, "
        f"citations={gliner['retrieval_citations']}, "
        f"uncited={gliner['uncited_record_ids']}"
    )
    print()
    print(
        "The deterministic hard-coded walkthrough (closed-world rejection, SameAs "
        "merges, alibi/epistemic showcase, explorer) needs the curated graph: "
        "run with --fixture."
    )


def main(argv: list[str] | None = None) -> None:
    """Run the example, print the deduction summary, and optionally write the interactive UI."""

    parser = argparse.ArgumentParser(
        description="Drammar Narrative KG & Reasoning over The Hound of the Baskervilles (0.6.1)"
    )
    parser.add_argument(
        "--html",
        type=Path,
        default=None,
        help=(
            "Write a standalone offline interactive HTML explorer to this path "
            "(hard-coded flow only; combine with --fixture)."
        ),
    )
    parser.add_argument(
        "--fixture",
        action="store_true",
        help=(
            "Override the default CPU GLiNER flow with the deterministic hard-coded "
            "walkthrough: curated DrammarNarrativeExtractor scenes, closed-world "
            "rejection, SameAs merges, alibi/epistemic reasoning, synthesis, cited "
            "retrieval and the explorer. Needs no model download."
        ),
    )
    parser.add_argument(
        "--gliner-model",
        default=CPU_TEST_MODEL_ID,
        help=(
            "GLiNER 2.5 checkpoint id for the default flow (default: the 74M CPU "
            "pin %(default)s; e.g. fastino/gliner2.5-base-v1 for higher English quality)."
        ),
    )
    parser.add_argument(
        "--gliner-threshold",
        type=float,
        default=0.3,
        help="Backend confidence threshold in [0, 1] (default: %(default)s).",
    )
    args = parser.parse_args(argv)
    if args.html is not None and not args.fixture:
        parser.error("--html renders the curated hard-coded graph; combine it with --fixture")
    gliner_options: GlinerOptions | None = None
    if not args.fixture:
        gliner_options = GlinerOptions(model_id=args.gliner_model, threshold=args.gliner_threshold)
        try:
            _require_gliner_extra(gliner_options)
        except RuntimeError as exc:
            raise SystemExit(str(exc)) from exc
    result = run_example(html_output=args.html, gliner=gliner_options)
    print("=" * 78)
    print("Drammar Narrative KG & Reasoning — *The Hound of the Baskervilles* (0.6.1)")
    print("=" * 78)
    print(
        f"Novel: 15 chapters, {result['total_chunks']} chunks (SHA-256 {result['novel_sha256'][:12]}...)"
    )
    print(
        f"Ontology: {result['ontology_classes']} classes, {result['ontology_properties']} properties, "
        f"{result['native_compiled_rules']} native compiled rules"
    )
    if result["extraction_flow"] == "gliner-cpu":
        _print_gliner_flow(result)
        return
    print()
    print(f"Closed-world rejection: {result['schema_rejection_gaps'][0]}")
    print()
    print("1. Single-store bitemporal detective deduction (Ch. 12 vs. Ch. 13 SameAs):")
    print(
        f"   - Ch. 12 (pre-revelation):  motives={result['pre_revelation_ch12']['stapleton_motive_facts']}"
    )
    print(
        f"   - Ch. 15 (no EqualityPolicy): motives="
        f"{result['post_revelation_no_equality']['stapleton_motive_facts']}"
    )
    print(
        f"   - Ch. 15 (+ EqualityPolicy):  prime_suspects="
        f"{result['post_revelation_ch15']['stapleton_prime_suspect_facts']}"
    )
    print()
    print("2. Graph-backed spatio-temporal alibi reasoning (Oct 1-6, 1889):")
    print(f"   - At Ch. 5 horizon:  {result['alibi_at_ch5']}")
    print(f"   - At Ch. 15 horizon: {result['alibi_at_ch15']}")
    print()
    print("3. Native epistemic dramatic irony (Beryl sibling_of Stapleton):")
    print(f"   - Watson BELIEVES: {result['epistemic']['watson_believes_sibling']}")
    print(f"   - World truth:     {result['epistemic']['world_sibling_status']}")
    print()
    print(
        f"4. Cross-chapter synthesis recorded: {result['synthesis_claim_id']}\n"
        f"5. Cited retrieval (include_inferred=True): "
        f"hound={len(result['retrieval_hound']['citations'])} citations, "
        f"portrait={len(result['retrieval_portrait']['citations'])} citations, "
        f"uncited={result['retrieval_hound']['uncited_record_ids'] + result['retrieval_portrait']['uncited_record_ids']}"
    )
    if "html_output" in result:
        print(f"6. Interactive explorer written to: {result['html_output']}")


if __name__ == "__main__":
    main()
