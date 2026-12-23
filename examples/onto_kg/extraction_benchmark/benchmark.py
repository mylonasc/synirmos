"""Reproducible multi-chunk extraction benchmark over the 4-chapter Aurora field report.

Evaluates every Synirmos extraction strategy end-to-end through the real
neutral pipeline: immutable Markdown capture -> section-aligned chunking ->
Extractor -> ontology schema & verbatim-evidence validation -> progressive
pipeline Entity Linking -> GestaltDB publication -> precision/recall/F1 and
computational latency reporting.

Usage (from repository root):
    # Offline / local CPU strategies (lexical + GLiNER2.5 + GLiNER-Relex):
    CUDA_VISIBLE_DEVICES="" uv run --extra gliner --extra gliner-relex \
        python examples/onto_kg/extraction_benchmark/benchmark.py

    # Include OpenAI gpt-4.1 and local Strata (OpenAI-compatible) JERE:
    CUDA_VISIBLE_DEVICES="" uv run --extra gliner --extra gliner-relex --extra openai \
        python examples/onto_kg/extraction_benchmark/benchmark.py \
        --strategies lexical,gliner-small,gliner-multi,gliner-relex,jere-strata,jere-gpt41 \
        --strata-url http://10.8.0.6:8080/v1 \
        --strata-model qwen3.8-flash-next-iq3_s
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import tempfile
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import uuid4

from pydantic import SecretStr

from synirmos.context.providers import GraphContextProvider
from synirmos.core.context import ContextRequest, ExposureSet, KnowledgeQuery
from synirmos.core.contracts import json_fingerprint
from synirmos.core.extraction import ExtractionLimits, ReviewDecision
from synirmos.core.graph import ApprovalStatus
from synirmos.core.limits import ReadLimits
from synirmos.core.linking import LinkingContext, LinkingPolicy
from synirmos.core.models import LLMSettings
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.extraction.correction import CorrectingExtractor
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.extraction.profiles import allowlist_for_schema
from synirmos.facade import KnowledgeStore, TrustedAccess, ValidatedProposal
from synirmos.integrations.llm_providers import (
    ChatModelConfig,
    LLMProviderFactory,
    OpenAIProviderConfig,
)
from synirmos.parsing.chunking import ChunkingSettings, LangChainChunker
from synirmos.parsing.text import TextParser
from synirmos.processing.agentic import JereExtractor, ProposerVocabulary
from synirmos.processing.agentic.common import AgentCache
from synirmos.processing.agentic.limits import JereLimits
from synirmos.processing.ontology.compiler import compile_schema, correction_policy_for_release
from synirmos.processing.ontology.document import OntologyDocument
from synirmos.processing.ontology.gliner import gliner_for_release, relex_for_release
from synirmos.processing.ontology.models import (
    OntologyClass,
    OntologyProperty,
    PropertyEntailment,
)
from synirmos.resolution import (
    CompositeEntityLinker,
    ExactNameEntityLinker,
    FuzzyNameEntityLinker,
    apply_link_proposals,
)
from synirmos.storage.composition import open_graph_store
from synirmos.storage.ontology import ontology_bundle_profile
from synirmos.storage.write_policy import WritePolicy

# -- Self-contained 4-chapter Aurora field report corpus & ground truth ------

PERSON = "onto:person"
ORG = "onto:organization"
METHOD = "onto:method"
DATASET = "onto:dataset"

WORKS = "onto:works_for"
EMPLOYS = "onto:employs"
DEVELOPS = "onto:develops"
VALIDATES = "onto:validates"
PUBLISHES = "onto:publishes"
USES = "onto:uses_dataset"
COLLABORATES = "onto:collaborates_with"

ADA = ("Ada Vale", PERSON)
MIRA = ("Mira Chen", PERSON)
LEON = ("Leon Ortiz", PERSON)
NORTH = ("North Observatory", ORG)
COASTAL = ("Coastal Institute", ORG)
AURORA = ("Aurora method", METHOD)
HARBOR = ("Harbor Signal Archive", DATASET)

CHAPTERS: tuple[
    tuple[str, str, tuple[tuple[tuple[str, str], str, tuple[str, str], str], ...]], ...
] = (
    (
        "Chapter 1 — Field team",
        "The first field season began on a foggy coast.",
        (
            (ADA, WORKS, NORTH, "Ada Vale works for North Observatory."),
            (MIRA, WORKS, COASTAL, "Mira Chen works for Coastal Institute."),
            (LEON, WORKS, NORTH, "Leon Ortiz works for North Observatory."),
            (ADA, COLLABORATES, MIRA, "Ada Vale collaborates with Mira Chen."),
        ),
    ),
    (
        "Chapter 2 — Method development",
        "After a week of noisy measurements, the team met to plan the next calibration.",
        (
            (ADA, DEVELOPS, AURORA, "Ada Vale develops the Aurora method."),
            (LEON, DEVELOPS, AURORA, "Leon Ortiz develops the Aurora method."),
            (AURORA, USES, HARBOR, "The Aurora method uses the Harbor Signal Archive."),
        ),
    ),
    (
        "Chapter 3 — Independent validation",
        "The review took place away from the field station to keep the tests independent.",
        (
            (MIRA, VALIDATES, AURORA, "Mira Chen validates the Aurora method."),
            (COASTAL, PUBLISHES, HARBOR, "Coastal Institute publishes the Harbor Signal Archive."),
            (LEON, COLLABORATES, MIRA, "Leon Ortiz collaborates with Mira Chen."),
        ),
    ),
    (
        "Chapter 4 — Release and handover",
        "The partners recorded the handover after a joint review of the final data release.",
        (
            (NORTH, PUBLISHES, HARBOR, "North Observatory publishes the Harbor Signal Archive."),
            (ADA, VALIDATES, AURORA, "Ada Vale validates the Aurora method."),
        ),
    ),
)

AURORA_MARKDOWN = (
    "\n\n".join(
        f"# {heading}\n\n{intro}\n\n" + " ".join(quote for _, _, _, quote in claims)
        for heading, intro, claims in CHAPTERS
    )
    + "\n"
)

GOLD_CANONICAL_ENTITIES: frozenset[tuple[str, str]] = frozenset(
    {ADA, MIRA, LEON, NORTH, COASTAL, AURORA, HARBOR}
)


def _gold_for_chapter(index: int) -> tuple[set[tuple[str, str]], set[tuple[str, str, str]]]:
    _, _, claims = CHAPTERS[index]
    entities: set[tuple[str, str]] = set()
    relations: set[tuple[str, str, str]] = set()
    for (s_name, s_cls), pred, (o_name, o_cls), _ in claims:
        entities.add((s_name, s_cls))
        entities.add((o_name, o_cls))
        relations.add((s_name, pred, o_name))
    return entities, relations


def normalize_surface(name: str) -> str:
    """Normalize entity surface strings for fair scoring (casefold + leading article)."""
    cleaned = " ".join(name.strip().split()).casefold()
    for article in ("the ", "a ", "an "):
        if cleaned.startswith(article):
            cleaned = cleaned[len(article) :]
            break
    return cleaned


def _prf(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    return precision, recall, f1


@dataclass
class ChapterDiagnostics:
    chapter: int
    heading: str
    elapsed_ms: float
    entity_tp: int
    entity_fp: int
    entity_fn: int
    relation_tp: int
    relation_fp: int
    relation_fn: int
    linked_entities: int
    admitted_entities: int
    admitted_relations: int
    validation_gaps: list[str] = field(default_factory=list)
    adapter_stats: dict[str, Any] = field(default_factory=dict)
    missed_entities: list[str] = field(default_factory=list)
    missed_relations: list[str] = field(default_factory=list)
    extra_entities: list[str] = field(default_factory=list)
    extra_relations: list[str] = field(default_factory=list)


@dataclass
class StrategyResult:
    strategy: str
    model: str
    mode: str
    load_seconds: float
    total_extract_seconds: float
    mean_chapter_ms: float
    entity_precision: float
    entity_recall: float
    entity_f1: float
    relation_precision: float
    relation_recall: float
    relation_f1: float
    entity_tp: int
    entity_fp: int
    entity_fn: int
    relation_tp: int
    relation_fp: int
    relation_fn: int
    published_canonical_entities: int
    published_supports: int
    total_linked_mentions: int
    total_validation_gaps: int
    gap_codes: dict[str, int]
    adapter_summary: dict[str, int]
    chapters: list[ChapterDiagnostics]


def _build_ontology(store: KnowledgeStore, *, policy: WritePolicy, at: datetime):
    registry = store.ontologies.blank(at=at)
    for cls in (
        OntologyClass(class_id=PERSON, name="Person", definition="A named person."),
        OntologyClass(class_id=ORG, name="Organization", definition="A named institution."),
        OntologyClass(class_id=METHOD, name="Method", definition="A named research technique."),
        OntologyClass(class_id=DATASET, name="Dataset", definition="A named collection of data."),
    ):
        registry, _ = registry.register_class(cls, at=at)
    for prop in (
        OntologyProperty(
            property_id=WORKS,
            name="works for",
            definition="The person works for the organization.",
            domains=(PERSON,),
            ranges=(ORG,),
            contextualizing=True,
            entailment=PropertyEntailment(inverse_of=EMPLOYS),
        ),
        OntologyProperty(
            property_id=EMPLOYS,
            name="employs",
            definition="The organization employs the person.",
            domains=(ORG,),
            ranges=(PERSON,),
        ),
        OntologyProperty(
            property_id=DEVELOPS,
            name="develops",
            definition="The person develops the method.",
            domains=(PERSON,),
            ranges=(METHOD,),
            contextualizing=True,
        ),
        OntologyProperty(
            property_id=VALIDATES,
            name="validates",
            definition="The person tests and validates the method.",
            domains=(PERSON,),
            ranges=(METHOD,),
            contextualizing=True,
        ),
        OntologyProperty(
            property_id=PUBLISHES,
            name="publishes",
            definition="The organization publishes the dataset.",
            domains=(ORG,),
            ranges=(DATASET,),
            contextualizing=True,
        ),
        OntologyProperty(
            property_id=USES,
            name="uses dataset",
            definition="The method uses data from the named dataset.",
            domains=(METHOD,),
            ranges=(DATASET,),
            contextualizing=True,
        ),
        OntologyProperty(
            property_id=COLLABORATES,
            name="collaborates with",
            definition="The person collaborates with another person.",
            domains=(PERSON,),
            ranges=(PERSON,),
            contextualizing=True,
        ),
    ):
        registry, _ = registry.register_property(prop, at=at)
    doc = OntologyDocument.from_registry(registry, version="v1")
    return store.ontologies.publish(doc, at=at, policy=policy)


def _extract_adapter_stats(extractor: Any) -> dict[str, Any]:
    report = getattr(extractor, "report", None)
    stats: dict[str, Any] = {}
    if report is not None:
        raw = asdict(report)
        keep = (
            "entities_seen",
            "relations_seen",
            "dropped_low_confidence",
            "dropped_ungrounded",
            "dropped_dangling",
            "dropped_off_schema",
            "dropped_distant_sentence",
            "dropped_schema_mismatch",
            "truncated",
            "backend_calls",
            "tool_steps",
            "attempts",
            "abstained",
            "reason",
        )
        stats.update({k: raw[k] for k in keep if k in raw})
    corr = getattr(extractor, "correction_report", None)
    if corr is not None:
        stats["corrections_repaired"] = corr.repaired_count
        stats["corrections_dropped"] = corr.dropped_count
    return stats


def run_strategy(
    *,
    strategy_name: str,
    model_label: str,
    build_extractor,
    progressive_context: bool = True,
    mode_label: str | None = None,
) -> StrategyResult:
    """Run one extraction strategy across all 4 Aurora chapters and score end-to-end."""
    source_instance = "documents:bench"
    resolved_instance = "resolution:canonical"
    ontology_instance = "ontology:releases"
    run_id = f"bench:{strategy_name}"
    authority = {
        "principal_id": "bench-runner",
        "authorization_fingerprint": json_fingerprint(run_id),
        "source_instances": (ontology_instance, source_instance, resolved_instance),
        "collection_ids": KnowledgeStore.collections_for(source_instance, include_resolved=True),
    }
    access = TrustedAccess(
        **authority, limits=ReadLimits(max_results=4096, max_output_bytes=8_388_608)
    )
    policy = WritePolicy(**authority, approvals=(ApprovalStatus.APPROVED,))

    linking_policy = LinkingPolicy(
        auto_link_threshold=0.90,
        min_candidate_score=0.45,
        ambiguity_margin=0.10,
        max_alternatives=5,
        require_same_class=True,
        respect_existing_reuse=True,
    )
    linker = CompositeEntityLinker((ExactNameEntityLinker(), FuzzyNameEntityLinker()))

    with tempfile.TemporaryDirectory(prefix=f"synirmos-bench-{strategy_name}-") as tmp:
        root = Path(tmp)
        staging_path = root / "staging.jsonl"
        with open_graph_store(
            root / "graph", profile=ontology_bundle_profile(), run_id=run_id, reopen=True
        ) as graph_store:
            kg = KnowledgeStore(graph_store, run_id=run_id)
            t0 = datetime.now(UTC)
            release = _build_ontology(kg, policy=policy, at=t0)
            graph_store.prepare_reads()

            parser = TextParser()
            chunker = LangChainChunker(
                ChunkingSettings(max_input_bytes=24_000, max_chunks=32),
                section_parser=parser,
            )
            raw_bytes = AURORA_MARKDOWN.encode("utf-8")
            added = kg.ingest_document(
                "aurora-bench",
                "Aurora field report (4 chapters)",
                raw_bytes,
                source_instance=source_instance,
                policy=policy,
                timing=RevisionTiming(
                    valid=ValidInterval(start=t0), observed_at=t0, info_horizon=t0
                ),
                approval=ApprovalStatus.APPROVED,
                media_type="text/markdown",
                parser=parser,
                chunker=chunker,
            )
            graph_store.prepare_reads()
            assert len(added.chunks) == 4, f"Expected 4 chunks, got {len(added.chunks)}"

            # Cold load / setup measurement
            load_start = perf_counter()
            shared_state = build_extractor(release, None, None, root)
            load_seconds = perf_counter() - load_start

            chapters_diag: list[ChapterDiagnostics] = []
            gap_counter: Counter[str] = Counter()
            adapter_totals: Counter[str] = Counter()
            total_ent_tp = total_ent_fp = total_ent_fn = 0
            total_rel_tp = total_rel_fp = total_rel_fn = 0
            total_linked = 0
            extract_started = perf_counter()

            for idx, chunk_record in enumerate(added.chunks):
                now_pt = ReadPoint(valid_time=datetime.now(UTC), info_horizon=datetime.now(UTC))
                subject = added.subject(chunk_record)
                publisher = kg.publisher(ontology=release, policy=policy, staging_path=staging_path)

                with kg.session(ontology=release, access=access, known_at=now_pt) as session:
                    available = GraphContextProvider().select(
                        ContextRequest(
                            subject_id="bench", scope=session.scope, query=KnowledgeQuery()
                        ),
                        reader=session.reader,
                    )
                    resolved_entities = tuple(
                        e
                        for e in available.entities
                        if e.visibility.source_instance == resolved_instance
                    )
                    if progressive_context and resolved_entities:
                        ids = tuple(e.entity_id for e in resolved_entities)[:48]
                        known_ctx = GraphContextProvider().select(
                            ContextRequest(
                                subject_id="bench:known",
                                scope=session.scope,
                                query=KnowledgeQuery(entity_ids=ids, relationship_ids=()),
                            ),
                            reader=session.reader,
                        )
                    else:
                        known_ctx = None

                    extractor, exposure = build_extractor(release, shared_state, known_ctx, root)
                    if exposure is None:
                        exposure = ExposureSet(scope=session.scope)

                    ch_start = perf_counter()
                    proposal = publisher.propose(
                        subject,
                        extractor,
                        original=raw_bytes,
                        session=session,
                        exposure=exposure,
                        limits=ExtractionLimits(
                            max_entities=32, max_relations=48, max_evidence_spans=96
                        ),
                        run_id=f"bench:{strategy_name}:ch{idx}",
                    )
                    ch_ms = (perf_counter() - ch_start) * 1000.0

                    # Run pipeline entity linking against published entities
                    linked_candidates = proposal.candidates
                    linked_this_ch = 0
                    if resolved_entities and linked_candidates.entities:
                        link_res = linker.link(
                            LinkingContext(
                                candidates=linked_candidates,
                                known_entities=resolved_entities,
                                policy=linking_policy,
                            ),
                            run_id=f"link:{strategy_name}:ch{idx}",
                        )
                        linked_candidates = apply_link_proposals(
                            linked_candidates,
                            link_res,
                            known_entities=resolved_entities,
                            known_evidence=available.evidence,
                        )
                        linked_this_ch = link_res.linked_count
                    total_linked += linked_this_ch

                    # Stage, auto-approve, and publish if progressive_context is enabled
                    if linked_candidates.entities or linked_candidates.relations:
                        staged_id = publisher.stage(
                            ValidatedProposal(
                                candidates=linked_candidates,
                                gaps=proposal.gaps,
                                original=raw_bytes,
                            )
                        )
                        decision = ReviewDecision(
                            decision_id=f"review:bench:{uuid4().hex}",
                            actor_id="bench-auto",
                            decided_at=datetime.now(UTC),
                            status=ApprovalStatus.APPROVED,
                            rationale="Benchmark auto-approval.",
                        )
                        if progressive_context:
                            publisher.publish(staged_id, decision=decision, original=raw_bytes)
                            graph_store.prepare_reads()

                # Score against chapter ground truth (normalized surfaces)
                gold_ent, gold_rel = _gold_for_chapter(idx)
                gold_ent_norm = {(normalize_surface(n), c) for n, c in gold_ent}
                gold_rel_norm = {
                    (normalize_surface(s), p, normalize_surface(o)) for s, p, o in gold_rel
                }

                ent_by_key = {e.local_key: e for e in linked_candidates.entities}
                pred_ent_norm = {
                    (normalize_surface(e.name), e.class_id) for e in linked_candidates.entities
                }
                pred_rel_norm = {
                    (
                        normalize_surface(ent_by_key[r.subject_key].name),
                        r.predicate_id,
                        normalize_surface(ent_by_key[r.object_key].name),
                    )
                    for r in linked_candidates.relations
                    if r.subject_key in ent_by_key and r.object_key in ent_by_key
                }

                e_tp = len(pred_ent_norm & gold_ent_norm)
                e_fp = len(pred_ent_norm - gold_ent_norm)
                e_fn = len(gold_ent_norm - pred_ent_norm)
                r_tp = len(pred_rel_norm & gold_rel_norm)
                r_fp = len(pred_rel_norm - gold_rel_norm)
                r_fn = len(gold_rel_norm - pred_rel_norm)

                total_ent_tp += e_tp
                total_ent_fp += e_fp
                total_ent_fn += e_fn
                total_rel_tp += r_tp
                total_rel_fp += r_fp
                total_rel_fn += r_fn

                gap_list = [f"{g.code}: {g.message}" for g in proposal.gaps]
                for g in proposal.gaps:
                    gap_counter[g.code] += 1

                stats = _extract_adapter_stats(extractor)
                for k, v in stats.items():
                    if isinstance(v, int) and not isinstance(v, bool):
                        adapter_totals[k] += v

                chapters_diag.append(
                    ChapterDiagnostics(
                        chapter=idx + 1,
                        heading=CHAPTERS[idx][0],
                        elapsed_ms=round(ch_ms, 1),
                        entity_tp=e_tp,
                        entity_fp=e_fp,
                        entity_fn=e_fn,
                        relation_tp=r_tp,
                        relation_fp=r_fp,
                        relation_fn=r_fn,
                        linked_entities=linked_this_ch,
                        admitted_entities=len(linked_candidates.entities),
                        admitted_relations=len(linked_candidates.relations),
                        validation_gaps=gap_list,
                        adapter_stats=stats,
                        missed_entities=sorted(
                            f"{n} ({c})"
                            for n, c in gold_ent
                            if (normalize_surface(n), c) not in pred_ent_norm
                        ),
                        missed_relations=sorted(
                            f"{s} --{p}--> {o}"
                            for s, p, o in gold_rel
                            if (normalize_surface(s), p, normalize_surface(o)) not in pred_rel_norm
                        ),
                        extra_entities=sorted(
                            f"{e.name} ({e.class_id})"
                            for e in linked_candidates.entities
                            if (normalize_surface(e.name), e.class_id) not in gold_ent_norm
                        ),
                        extra_relations=sorted(
                            f"{ent_by_key[r.subject_key].name} --{r.predicate_id}--> {ent_by_key[r.object_key].name}"
                            for r in linked_candidates.relations
                            if r.subject_key in ent_by_key
                            and r.object_key in ent_by_key
                            and (
                                normalize_surface(ent_by_key[r.subject_key].name),
                                r.predicate_id,
                                normalize_surface(ent_by_key[r.object_key].name),
                            )
                            not in gold_rel_norm
                        ),
                    )
                )

            total_extract_s = perf_counter() - extract_started
            final_pt = ReadPoint(valid_time=datetime.now(UTC), info_horizon=datetime.now(UTC))
            with kg.session(ontology=release, access=access, known_at=final_pt) as session:
                final_ctx = GraphContextProvider().select(
                    ContextRequest(
                        subject_id="bench:final", scope=session.scope, query=KnowledgeQuery()
                    ),
                    reader=session.reader,
                )
                pub_entities = [
                    e
                    for e in final_ctx.entities
                    if e.visibility.source_instance == resolved_instance
                ]
                pub_supports = [
                    r
                    for r in final_ctx.relationships
                    if r.visibility.source_instance == resolved_instance
                    and r.predicate_id != "MENTIONS"
                ]

            ep, er, ef1 = _prf(total_ent_tp, total_ent_fp, total_ent_fn)
            rp, rr, rf1 = _prf(total_rel_tp, total_rel_fp, total_rel_fn)
            return StrategyResult(
                strategy=strategy_name,
                model=model_label,
                mode=mode_label or ("progressive" if progressive_context else "isolated"),
                load_seconds=round(load_seconds, 2),
                total_extract_seconds=round(total_extract_s, 2),
                mean_chapter_ms=round(
                    sum(c.elapsed_ms for c in chapters_diag) / max(1, len(chapters_diag)), 1
                ),
                entity_precision=round(ep, 3),
                entity_recall=round(er, 3),
                entity_f1=round(ef1, 3),
                relation_precision=round(rp, 3),
                relation_recall=round(rr, 3),
                relation_f1=round(rf1, 3),
                entity_tp=total_ent_tp,
                entity_fp=total_ent_fp,
                entity_fn=total_ent_fn,
                relation_tp=total_rel_tp,
                relation_fp=total_rel_fp,
                relation_fn=total_rel_fn,
                published_canonical_entities=len(pub_entities),
                published_supports=len(pub_supports),
                total_linked_mentions=total_linked,
                total_validation_gaps=sum(gap_counter.values()),
                gap_codes=dict(gap_counter),
                adapter_summary=dict(adapter_totals),
                chapters=chapters_diag,
            )


def _lexical_builder():
    def _build(release, shared, _known, _root):
        from synirmos.processing.ontology.compiler import compile_schema

        if shared is None:
            return compile_schema(release.release)
        return CapitalizedMentionFake(shared), None

    return _build


def _gliner_builder(
    model_id: str,
    *,
    threshold: float,
    relation_threshold: float | None = None,
    max_sentence_distance: int | None = None,
    enforce_schema_endpoints: bool = False,
    apply_correction: bool = False,
    device: str = "cpu",
):
    def _build(release, shared, known_ctx, _root):
        if shared is None:
            ext = gliner_for_release(
                release.release,
                model_id=model_id,
                threshold=threshold,
                relation_threshold=relation_threshold,
                max_sentence_distance=max_sentence_distance,
                enforce_schema_endpoints=enforce_schema_endpoints,
                device=device,
            )
            # Trigger cold checkpoint load during load_seconds timing.
            ext._ensure_backend()
            schema = compile_schema(release.release)
            policy = correction_policy_for_release(release.release)
            return (ext, schema, policy)
        ext, schema, policy = shared
        if apply_correction:
            known = known_ctx.entities if known_ctx is not None else ()
            return CorrectingExtractor(ext, schema, policy=policy, known_entities=known), None
        return ext, None

    return _build


def _relex_builder(
    model_id: str,
    *,
    threshold: float,
    relation_threshold: float | None = None,
    adjacency_threshold: float | None = None,
    max_sentence_distance: int | None = None,
    enforce_schema_endpoints: bool = False,
    apply_correction: bool = False,
    device: str = "cpu",
):
    def _build(release, shared, known_ctx, _root):
        if shared is None:
            ext = relex_for_release(
                release.release,
                model_id=model_id,
                threshold=threshold,
                relation_threshold=relation_threshold,
                adjacency_threshold=adjacency_threshold,
                max_sentence_distance=max_sentence_distance,
                enforce_schema_endpoints=enforce_schema_endpoints,
                device=device,
            )
            ext._ensure_backend()
            schema = compile_schema(release.release)
            policy = correction_policy_for_release(release.release)
            return (ext, schema, policy)
        ext, schema, policy = shared
        if apply_correction:
            known = known_ctx.entities if known_ctx is not None else ()
            return CorrectingExtractor(ext, schema, policy=policy, known_entities=known), None
        return ext, None

    return _build


def _jere_openai_builder(
    *,
    base_url: str,
    api_key: str | None,
    model_name: str,
    timeout_s: float = 60.0,
    max_tool_steps: int = 10,
    inline_known_entities: int = 32,
    enable_graph_tools: bool = True,
    apply_correction: bool = False,
):
    def _build(release, shared, known_ctx, root):
        if shared is None:
            factory = LLMProviderFactory.default()
            provider = factory.create_provider(
                OpenAIProviderConfig(
                    base_url=base_url,
                    api_key=SecretStr(api_key) if api_key else None,
                    timeout=timeout_s,
                    max_retries=1,
                )
            )
            schema = compile_schema(release.release)
            policy = correction_policy_for_release(release.release)
            classes, predicates = allowlist_for_schema(schema)
            vocab = ProposerVocabulary(allowed_classes=classes, allowed_predicates=predicates)
            return (
                provider,
                vocab,
                schema,
                policy,
                AgentCache(root / "agent-cache.json"),
            )

        provider, vocab, schema, policy, cache = shared
        known_entities = known_ctx.entities if known_ctx is not None else ()
        known_rels = known_ctx.relationships if known_ctx is not None else ()
        exposure = (
            ExposureSet(
                scope=known_ctx.request.scope,
                contexts=(known_ctx.exposure(),),
            )
            if known_ctx is not None
            else None
        )
        settings = LLMSettings(
            provider=provider.name,
            model=model_name,
            temperature=0.0,
            max_attempts=2,
        )
        ext = JereExtractor.from_provider(
            provider,
            ChatModelConfig(model=model_name, temperature=0.0, timeout=timeout_s),
            settings=settings,
            cache=cache,
            vocabulary=vocab,
            known_entities=known_entities,
            known_relationships=known_rels,
            limits=JereLimits(
                max_tool_steps=max_tool_steps,
                request_timeout_seconds=timeout_s,
                inline_known_entities=inline_known_entities,
                enable_graph_tools=enable_graph_tools,
            ),
            schema_fingerprint=schema.fingerprint,
            model_revision=model_name,
        )
        if apply_correction:
            return CorrectingExtractor(
                ext, schema, policy=policy, known_entities=known_entities
            ), exposure
        return ext, exposure

    return _build


def _load_studio_strata_credentials(
    catalog_path: Path | None,
) -> tuple[str | None, str | None, str | None]:
    """Read non-default Strata URL, model, and API key from a local Studio SQLite catalog."""
    if catalog_path is None or not catalog_path.is_file():
        return None, None, None
    db = sqlite3.connect(catalog_path)
    try:
        row = db.execute(
            "SELECT data FROM catalog WHERE kind = 'provider' AND id = 'strata'"
        ).fetchone()
        if row is None:
            return None, None, None
        meta = json.loads(row[0])
        sec = db.execute(
            "SELECT data FROM catalog WHERE kind = 'provider_secret' AND id = 'strata'"
        ).fetchone()
        api_key = json.loads(sec[0]).get("api_key") if sec else None
        return meta.get("base_url"), meta.get("chat_model"), api_key
    finally:
        db.close()


def format_markdown_table(results: list[StrategyResult]) -> str:
    """Render a concise GitHub-flavored Markdown comparison table."""
    lines = [
        "| Strategy | Model / Config | Mode | Load (s) | Extract (s) | ms/ch | Ent P / R / F1 | Rel P / R / F1 | Graph (Ent / Sup) | Linked | Gaps |",
        "| --- | --- | --- | ---: | ---: | ---: | :---: | :---: | :---: | ---: | ---: |",
    ]
    for r in results:
        lines.append(
            f"| `{r.strategy}` | {r.model} | {r.mode} | {r.load_seconds:.2f} | "
            f"{r.total_extract_seconds:.2f} | {r.mean_chapter_ms:.0f} | "
            f"{r.entity_precision:.2f} / {r.entity_recall:.2f} / **{r.entity_f1:.2f}** | "
            f"{r.relation_precision:.2f} / {r.relation_recall:.2f} / **{r.relation_f1:.2f}** | "
            f"{r.published_canonical_entities}/7 · {r.published_supports}/12 | "
            f"{r.total_linked_mentions} | {r.total_validation_gaps} |"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Benchmark Synirmos extraction strategies on Aurora (4 chapters)."
    )
    parser.add_argument(
        "--strategies",
        default="lexical,gliner-small,gliner-multi,gliner-relex",
        help=(
            "Comma-separated strategy IDs: lexical, gliner-small, gliner-small-t03, "
            "gliner-multi, gliner-multi-t03, gliner-relex, gliner-relex-t02, "
            "jere-strata, jere-strata-isolated, jere-gpt41, jere-gpt41-isolated"
        ),
    )
    parser.add_argument("--device", default="cpu", choices=("cpu", "auto", "cuda", "mps"))
    parser.add_argument("--strata-url", default=os.getenv("STRATA_BASE_URL"))
    parser.add_argument("--strata-model", default=os.getenv("STRATA_CHAT_MODEL"))
    parser.add_argument("--strata-api-key", default=os.getenv("STRATA_API_KEY"))
    parser.add_argument(
        "--studio-catalog",
        type=Path,
        default=None,
        help="Optional path to KG Onto Studio catalog.sqlite3 to read saved Strata config.",
    )
    parser.add_argument("--openai-model", default="gpt-4.1")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args()

    strata_url, strata_model, strata_key = args.strata_url, args.strata_model, args.strata_api_key
    if not (strata_url and strata_model):
        cat_url, cat_model, cat_key = _load_studio_strata_credentials(args.studio_catalog)
        strata_url = strata_url or cat_url
        strata_model = strata_model or cat_model
        strata_key = strata_key or cat_key

    openai_key = os.getenv("OPENAI_API_KEY")
    openai_url = os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1"

    wanted = [s.strip() for s in args.strategies.split(",") if s.strip()]
    results: list[StrategyResult] = []

    for strat in wanted:
        print(f"Running strategy: {strat} ...", flush=True)
        if strat == "lexical":
            res = run_strategy(
                strategy_name="lexical",
                model_label="CapitalizedMentionFake (heuristic)",
                build_extractor=_lexical_builder(),
                progressive_context=True,
            )
        elif strat == "gliner-small":
            res = run_strategy(
                strategy_name="gliner-small",
                model_label="fastino/gliner2.5-small-v1 (t=0.5)",
                build_extractor=_gliner_builder(
                    "fastino/gliner2.5-small-v1", threshold=0.5, device=args.device
                ),
                progressive_context=True,
            )
        elif strat == "gliner-small-t03":
            res = run_strategy(
                strategy_name="gliner-small-t03",
                model_label="fastino/gliner2.5-small-v1 (t=0.3)",
                build_extractor=_gliner_builder(
                    "fastino/gliner2.5-small-v1", threshold=0.3, device=args.device
                ),
                progressive_context=True,
            )
        elif strat == "gliner-multi":
            res = run_strategy(
                strategy_name="gliner-multi",
                model_label="fastino/gliner2.5-multi-v1 (t=0.5)",
                build_extractor=_gliner_builder(
                    "fastino/gliner2.5-multi-v1", threshold=0.5, device=args.device
                ),
                progressive_context=True,
            )
        elif strat == "gliner-multi-t03":
            res = run_strategy(
                strategy_name="gliner-multi-t03",
                model_label="fastino/gliner2.5-multi-v1 (t=0.3)",
                build_extractor=_gliner_builder(
                    "fastino/gliner2.5-multi-v1", threshold=0.3, device=args.device
                ),
                progressive_context=True,
            )
        elif strat == "gliner-relex":
            res = run_strategy(
                strategy_name="gliner-relex",
                model_label="knowledgator/gliner-relex-base-v1.0 (t=0.3)",
                build_extractor=_relex_builder(
                    "knowledgator/gliner-relex-base-v1.0", threshold=0.3, device=args.device
                ),
                progressive_context=True,
            )
        elif strat == "gliner-relex-t02":
            res = run_strategy(
                strategy_name="gliner-relex-t02",
                model_label="knowledgator/gliner-relex-base-v1.0 (t=0.2, rel=0.2)",
                build_extractor=_relex_builder(
                    "knowledgator/gliner-relex-base-v1.0",
                    threshold=0.2,
                    relation_threshold=0.2,
                    adjacency_threshold=0.2,
                    device=args.device,
                ),
                progressive_context=True,
            )
        elif strat == "gliner-relex-t065":
            res = run_strategy(
                strategy_name="gliner-relex-t065",
                model_label="knowledgator/gliner-relex-base-v1.0 (t=0.5, rel=0.65, adj=0.55)",
                build_extractor=_relex_builder(
                    "knowledgator/gliner-relex-base-v1.0",
                    threshold=0.5,
                    relation_threshold=0.65,
                    adjacency_threshold=0.55,
                    device=args.device,
                ),
                progressive_context=True,
            )
        elif strat == "gliner-relex-t08":
            res = run_strategy(
                strategy_name="gliner-relex-t08",
                model_label="knowledgator/gliner-relex-base-v1.0 (t=0.5, rel=0.80, adj=0.70)",
                build_extractor=_relex_builder(
                    "knowledgator/gliner-relex-base-v1.0",
                    threshold=0.5,
                    relation_threshold=0.80,
                    adjacency_threshold=0.70,
                    device=args.device,
                ),
                progressive_context=True,
            )
        elif strat == "gliner-small-refined":
            res = run_strategy(
                strategy_name="gliner-small-refined",
                model_label="fastino/gliner2.5-small-v1 (t=0.5, rel=0.30, sent<=1, schema+corr)",
                build_extractor=_gliner_builder(
                    "fastino/gliner2.5-small-v1",
                    threshold=0.5,
                    relation_threshold=0.30,
                    max_sentence_distance=1,
                    enforce_schema_endpoints=True,
                    apply_correction=True,
                    device=args.device,
                ),
                progressive_context=True,
            )
        elif strat == "gliner-multi-refined":
            res = run_strategy(
                strategy_name="gliner-multi-refined",
                model_label="fastino/gliner2.5-multi-v1 (t=0.5, rel=0.45, sent<=1, schema+corr)",
                build_extractor=_gliner_builder(
                    "fastino/gliner2.5-multi-v1",
                    threshold=0.5,
                    relation_threshold=0.45,
                    max_sentence_distance=1,
                    enforce_schema_endpoints=True,
                    apply_correction=True,
                    device=args.device,
                ),
                progressive_context=True,
            )
        elif strat == "gliner-relex-refined":
            res = run_strategy(
                strategy_name="gliner-relex-refined",
                model_label="knowledgator/gliner-relex-base-v1.0 (t=0.5, rel=0.65, adj=0.55, sent<=1, schema+corr)",
                build_extractor=_relex_builder(
                    "knowledgator/gliner-relex-base-v1.0",
                    threshold=0.5,
                    relation_threshold=0.65,
                    adjacency_threshold=0.55,
                    max_sentence_distance=1,
                    enforce_schema_endpoints=True,
                    apply_correction=True,
                    device=args.device,
                ),
                progressive_context=True,
            )
        elif strat == "gliner-relex-strict":
            res = run_strategy(
                strategy_name="gliner-relex-strict",
                model_label="knowledgator/gliner-relex-base-v1.0 (t=0.5, rel=0.65, adj=0.55, sent=0, schema+corr)",
                build_extractor=_relex_builder(
                    "knowledgator/gliner-relex-base-v1.0",
                    threshold=0.5,
                    relation_threshold=0.65,
                    adjacency_threshold=0.55,
                    max_sentence_distance=0,
                    enforce_schema_endpoints=True,
                    apply_correction=True,
                    device=args.device,
                ),
                progressive_context=True,
            )
        elif strat in (
            "jere-strata",
            "jere-strata-isolated",
            "jere-strata-inline",
            "jere-strata-notools",
        ):
            if not (strata_url and strata_model):
                raise RuntimeError(
                    "Strata URL/model not provided (pass --strata-url/--strata-model or --studio-catalog)"
                )
            progressive = strat != "jere-strata-isolated"
            enable_tools = strat != "jere-strata-notools"
            apply_corr = strat in ("jere-strata-inline", "jere-strata-notools")
            mode_tag = (
                "inline+notools"
                if strat == "jere-strata-notools"
                else ("inline+tools" if strat == "jere-strata-inline" else None)
            )
            res = run_strategy(
                strategy_name=strat,
                model_label=f"JERE v4 · {strata_model} (Strata)",
                build_extractor=_jere_openai_builder(
                    base_url=strata_url,
                    api_key=strata_key,
                    model_name=strata_model,
                    timeout_s=90.0,
                    enable_graph_tools=enable_tools,
                    apply_correction=apply_corr,
                ),
                progressive_context=progressive,
                mode_label=mode_tag,
            )
        elif strat in (
            "jere-gpt41",
            "jere-gpt41-isolated",
            "jere-gpt41-inline",
            "jere-gpt41-notools",
        ):
            if not openai_key:
                raise RuntimeError("OPENAI_API_KEY is required for jere-gpt41")
            progressive = strat != "jere-gpt41-isolated"
            enable_tools = strat != "jere-gpt41-notools"
            apply_corr = strat in ("jere-gpt41-inline", "jere-gpt41-notools")
            mode_tag = (
                "inline+notools"
                if strat == "jere-gpt41-notools"
                else ("inline+tools" if strat == "jere-gpt41-inline" else None)
            )
            res = run_strategy(
                strategy_name=strat,
                model_label=f"JERE v4 · {args.openai_model} (OpenAI)",
                build_extractor=_jere_openai_builder(
                    base_url=openai_url,
                    api_key=openai_key,
                    model_name=args.openai_model,
                    timeout_s=60.0,
                    enable_graph_tools=enable_tools,
                    apply_correction=apply_corr,
                ),
                progressive_context=progressive,
                mode_label=mode_tag,
            )
        else:
            raise ValueError(f"Unknown strategy: {strat}")
        results.append(res)
        print(
            f"  done: ent_f1={res.entity_f1:.3f} rel_f1={res.relation_f1:.3f} "
            f"time={res.total_extract_seconds:.2f}s gaps={res.total_validation_gaps}",
            flush=True,
        )

    print("\n" + format_markdown_table(results) + "\n")
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps([asdict(r) for r in results], indent=2), encoding="utf-8"
        )
        print(f"Wrote detailed JSON report to {args.json_out}")


if __name__ == "__main__":
    main()
