"""Thematic tests for weight-sharing .with_vocabulary() views, OntologySelector, and sliced GLiNER/JERE extraction."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from synirmos import (
    FullOntologySelector,
    HybridOntologySelector,
    KnowledgeBase,
    Ontology,
    OntologyHybridIndex,
    Pipeline,
    TwoPassSlicedExtractor,
)
from synirmos.core.context import ExposureSet
from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import SourceSpan, TextDocument
from synirmos.core.extraction import ExtractionOperation, ReviewDecision
from synirmos.core.graph import ApprovalStatus, ScopeGrant, ScopeRequest, SnapshotPin, Visibility
from synirmos.core.models import LLMSettings
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.extraction.gliner_relex import GlinerRelexExtractor
from synirmos.extraction.ontology_selection import select_upper_branch_classes
from synirmos.extraction.profiles import profile_for_extractor, propose_and_validate
from synirmos.extraction.simple import extract
from synirmos.extraction.subjects import subject_for_span
from synirmos.governance import Synirmos
from synirmos.parsing.enrichment import Enricher, parse_enriched
from synirmos.pipeline import CachedPassageExtraction, enrich_with_pipeline
from synirmos.processing.agentic.common import AgentCache
from synirmos.processing.agentic.jere_extractor import JereExtractor
from synirmos.processing.agentic.prompts import system_message
from synirmos.processing.agentic.vocabulary import ProposerVocabulary
from synirmos.processing.ontology.obo import OntologyReadLimits
from synirmos.resolution import ResolutionMap
from synirmos.runtime.publication import publish_approved
from synirmos.sources.text_document import capture_text
from synirmos.staging.store import StagingStore
from synirmos.storage.mappings.evidence import EvidenceMapper
from synirmos.storage.mappings.resolved import ResolvedMapper
from synirmos.storage.write_policy import WritePolicy

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "plant_ontology"


class _FakeGlinerSchema:
    def __init__(self) -> None:
        self.entity_labels: dict[str, str] = {}
        self.relation_labels: dict[str, str] = {}

    def entities(self, mapping: dict[str, str]) -> _FakeGlinerSchema:
        self.entity_labels.update(mapping)
        return self

    def relations(self, mapping: dict[str, str]) -> _FakeGlinerSchema:
        self.relation_labels.update(mapping)
        return self


class _RecordingGlinerBackend:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def create_schema(self) -> _FakeGlinerSchema:
        return _FakeGlinerSchema()

    def extract(
        self,
        text: str,
        schema: _FakeGlinerSchema,
        *,
        threshold: float,
        include_spans: bool = True,
        include_confidence: bool = True,
    ) -> dict[str, Any]:
        del threshold, include_spans, include_confidence
        self.calls.append(
            {
                "entity_labels": sorted(schema.entity_labels),
                "relation_labels": sorted(schema.relation_labels),
            }
        )
        entities: dict[str, list[dict[str, Any]]] = {}
        for label in schema.entity_labels:
            idx = text.lower().find(label.lower())
            if idx >= 0:
                entities.setdefault(label, []).append(
                    {"text": text[idx : idx + len(label)], "start": idx, "end": idx + len(label)}
                )
        return {"entities": entities, "relation_extraction": {}}


class _WindowCappedRelexModel:
    """Mock GLiNER-Relex v1 enforcing a 1,024-token label+text budget."""

    def __init__(self, *, max_window_tokens: int = 1024) -> None:
        self.max_window_tokens = max_window_tokens
        self.calls = 0

    def inference(
        self,
        texts: list[str],
        *,
        labels: dict[str, str],
        relations: list[str],
        flat_ner: bool = True,
        threshold: float = 0.5,
        adjacency_threshold: float | None = None,
        relation_threshold: float | None = None,
        return_relations: bool = True,
    ) -> tuple[list[list[dict[str, Any]]], list[list[dict[str, Any]]]]:
        del flat_ner, threshold, adjacency_threshold, relation_threshold, return_relations
        self.calls += 1
        text = texts[0]
        label_tokens = sum(
            len(lbl.split()) + min(12, len(desc.split())) for lbl, desc in labels.items()
        )
        rel_tokens = sum(len(r.split()) + 1 for r in relations)
        if len(text.split()) + label_tokens + rel_tokens > self.max_window_tokens:
            return [[]], [[]]

        found: list[dict[str, Any]] = []
        used_ranges: list[tuple[int, int]] = []
        for lbl in sorted(labels.keys(), key=lambda s: (-len(s), s)):
            if len(lbl) < 3:
                continue
            for match in re.finditer(rf"\b{re.escape(lbl)}s?\b", text, re.I):
                lo, hi = match.start(), match.end()
                if any(not (hi <= u_lo or lo >= u_hi) for u_lo, u_hi in used_ranges):
                    continue
                used_ranges.append((lo, hi))
                found.append(
                    {"label": lbl, "start": lo, "end": hi, "text": text[lo:hi], "score": 0.92}
                )
        found.sort(key=lambda item: item["start"])

        rels_out: list[dict[str, Any]] = []
        rel_set = {r.casefold(): r for r in relations}
        cue_map = {
            "develops from": (
                "develops from",
                "differentiates from",
                "transforms into",
                "develops into",
                "generate",
            ),
            "part of": (
                "inside",
                "part of",
                "in the",
                "on the",
                "of the",
                "composed of",
                "bordered by",
                "with",
            ),
            "participates in": ("during", "participate in", "through the", "toward the"),
            "adjacent to": ("adjacent", "borders", "overlying", "surrounded by"),
        }
        for i, head in enumerate(found):
            for tail in found[i + 1 : i + 4]:
                between = text[head["end"] : tail["start"]]
                if "." in between or len(between) > 120:
                    continue
                low_between = between.casefold()
                for canonical_rel, cues in cue_map.items():
                    actual_rel = rel_set.get(canonical_rel)
                    if actual_rel is not None and any(cue in low_between for cue in cues):
                        rels_out.append(
                            {"relation": actual_rel, "head": head, "tail": tail, "score": 0.85}
                        )
                        break
        return [found], [rels_out]


@pytest.fixture(scope="module")
def po_slice() -> Ontology:
    return Ontology.load(FIXTURE_DIR / "po_slice.obo", limits=OntologyReadLimits.large())


def test_weight_sharing_gliner_and_governed_publication_parity(
    tmp_path: Path, po_slice: Ontology
) -> None:
    full_schema = po_slice.schema
    load_count = 0
    recording_backend = _RecordingGlinerBackend()

    def _loader(*_args: Any, **_kwargs: Any) -> _RecordingGlinerBackend:
        nonlocal load_count
        load_count += 1
        return recording_backend

    parent = GlinerRelexExtractor(
        full_schema,
        device="cpu",
        loader=_loader,
        **po_slice.vocabulary.extractor_options(descriptions=False),
    )

    slice_a = po_slice.slice(
        class_ids=["onto:po_0000229", "onto:po_0000230"],
        predicate_ids=["onto:develops_from"],
        include_ancestors=False,
    )
    slice_b = po_slice.slice(
        class_ids=["onto:po_0020148", "onto:po_0020147"],
        predicate_ids=["onto:part_of"],
        include_ancestors=False,
    )

    t0 = perf_counter()
    views = [parent.with_vocabulary(slice_a if i % 2 == 0 else slice_b) for i in range(100)]
    switch_ms = (perf_counter() - t0) * 1000.0
    assert load_count == 0 and switch_ms < 200.0

    view_a, view_b = views[0], views[1]
    assert view_a.vocabulary_fingerprint == slice_a.slice_fingerprint
    assert view_b.vocabulary_fingerprint == slice_b.slice_fingerprint
    assert view_a.task_spec != view_b.task_spec

    text = "The floral meristem develops from the inflorescence meristem."
    res_a = extract(text, full_schema, view_a)
    res_b = extract(
        "The shoot apical meristem is distinct from root apical meristem.", full_schema, view_b
    )
    assert load_count == 1
    assert {e.class_id for e in res_a.entities} == {"onto:po_0000229", "onto:po_0000230"}
    assert {e.class_id for e in res_b.entities} == {"onto:po_0020148", "onto:po_0020147"}
    assert recording_backend.calls[0]["entity_labels"] == [
        "floral meristem",
        "inflorescence meristem",
    ]
    assert recording_backend.calls[1]["entity_labels"] == [
        "root apical meristem",
        "shoot apical meristem",
    ]

    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    captured = capture_text(
        text,
        document=TextDocument(key=SourceKey(source_instance="pmc:test", native_key="doc1")),
        timing=RevisionTiming(valid=ValidInterval(start=now), observed_at=now, info_horizon=now),
    )
    vis = Visibility(
        source_instance="pmc:test",
        collection_ids=("col:test",),
        approval=ApprovalStatus.APPROVED,
        timing=captured.revision.timing,
    )
    span = SourceSpan(
        revision_id=captured.revision.revision_id,
        content=captured.revision.content,
        start=0,
        end=len(captured.data),
    )
    subject = subject_for_span(captured.revision, span, text, vis)
    point = ReadPoint(valid_time=now, info_horizon=now)
    pin = SnapshotPin(
        database_id="db:test",
        snapshot_id="s:1",
        provenance_fingerprint=json_fingerprint("p1"),
        graph_profile_fingerprint=json_fingerprint("gp1"),
        point=point,
        ontology_release="po-v1",
    )
    scope = ScopeGrant(
        principal_id="reviewer",
        authorization_fingerprint=json_fingerprint("auth"),
        snapshot=pin,
        collection_ids=("col:test",),
        source_instances=("pmc:test",),
        approvals=(ApprovalStatus.APPROVED,),
    ).restrict(ScopeRequest(point=point, approvals=(ApprovalStatus.APPROVED,)))
    profile = profile_for_extractor(view_a, full_schema, ontology_release="po-v1")
    assert profile.schema_fingerprint == full_schema.fingerprint
    assert profile.vocabulary_fingerprint == slice_a.slice_fingerprint

    op = ExtractionOperation(subject=subject, profile=profile, exposure=ExposureSet(scope=scope))
    admitted, gaps = propose_and_validate(op, view_a, full_schema, captured.data, run_id="run-1")
    assert gaps == () and len(admitted.entities) == 2

    wrong_profile = profile.model_copy(update={"vocabulary_fingerprint": slice_b.slice_fingerprint})
    with pytest.raises(ValueError, match="vocabulary fingerprint mismatch"):
        view_a.propose(
            ExtractionOperation(
                subject=subject, profile=wrong_profile, exposure=ExposureSet(scope=scope)
            ),
            run_id="run-bad",
        )

    staging = StagingStore(tmp_path / "staging.sqlite")
    staged_id = staging.stage(admitted)
    staging.review(
        staged_id,
        ReviewDecision(
            decision_id="dec:1",
            actor_id="curator",
            decided_at=now,
            status=ApprovalStatus.APPROVED,
            rationale="Verified floral meristem extraction",
        ),
    )
    with Synirmos.open(tmp_path / "gov_graph", run_id="gov") as kg:
        gstore = kg._store
        ev_mapper, res_mapper = EvidenceMapper(), ResolvedMapper()
        ev_policy = WritePolicy(
            principal_id="curator",
            authorization_fingerprint=json_fingerprint("gov-auth"),
            source_instances=("pmc:test",),
            collection_ids=("col:test",),
            approvals=(ApprovalStatus.APPROVED,),
        )
        res_policy = WritePolicy(
            principal_id="curator",
            authorization_fingerprint=json_fingerprint("gov-auth"),
            source_instances=(res_mapper.source_instance,),
            collection_ids=(res_mapper.collection_id,),
            approvals=(ApprovalStatus.APPROVED,),
        )
        receipt = publish_approved(
            staging=staging,
            staged_id=staged_id,
            resolution=ResolutionMap(),
            mapper=res_mapper,
            evidence_mapper=ev_mapper,
            resolved_writer=gstore.writer(profile=res_mapper.profile, policy=res_policy),
            evidence_writer=gstore.writer(profile=ev_mapper.profile, policy=ev_policy),
            schema=full_schema,
            reads={captured.revision.revision_id: captured.data},
            run_id="gov",
        )
        assert len(receipt.entity_ids) == 2


def test_weight_sharing_jere_with_vocabulary(tmp_path: Path, po_slice: Ontology) -> None:
    full_schema = po_slice.schema
    reply = json.dumps(
        {
            "entities": [
                {
                    "key": "e0",
                    "name": "floral meristem",
                    "class_id": "onto:po_0000229",
                    "evidence_quotes": ["floral meristem"],
                }
            ],
            "relations": [],
            "abstained": False,
            "rationale": "Exact match",
        }
    )
    parent = JereExtractor(
        GenericFakeChatModel(messages=iter([AIMessage(content=reply)])),
        LLMSettings(provider="fake", model="fake-chat", temperature=0.0),
        cache=AgentCache(tmp_path / "jere_cache.json"),
        vocabulary=ProposerVocabulary(
            allowed_classes=full_schema.allowed_classes,
            allowed_predicates=full_schema.allowed_predicates,
        ),
        schema_fingerprint=full_schema.fingerprint,
    )

    small_slice = po_slice.slice(
        class_ids=["onto:po_0000229", "onto:po_0000230"],
        predicate_ids=["onto:develops_from"],
        include_ancestors=False,
    )
    sliced = parent.with_vocabulary(small_slice)
    assert sliced._model is parent._model
    assert sliced._cache is parent._cache
    assert sliced.schema_fingerprint == full_schema.fingerprint
    assert sliced.vocabulary_fingerprint == small_slice.slice_fingerprint

    full_prompt = system_message(parent.vocabulary, tools=(), max_entities=16, max_relations=16)
    sliced_prompt = system_message(sliced.vocabulary, tools=(), max_entities=16, max_relations=16)
    assert len(sliced_prompt) < len(full_prompt) * 0.5

    res = extract("The floral meristem develops from the apex.", full_schema, sliced)
    assert len(res.entities) == 1 and res.entities[0].class_id == "onto:po_0000229"


def test_full_and_hybrid_ontology_selector_contracts(tmp_path: Path, po_slice: Ontology) -> None:
    full_sel = FullOntologySelector()
    full = full_sel.select("anything", po_slice)
    assert len(full.vocabulary.classes) == len(po_slice.tbox.active_classes)
    assert full_sel.selector_spec == full.selector_spec

    tbox_idx, _ = OntologyHybridIndex.sync(
        tmp_path / "tbox", po_slice, embeddings=HashEmbeddings(dimension=32)
    )
    selector = HybridOntologySelector(
        tbox_idx, max_classes=15, max_predicates=6, top_k=10, hops=1, mode="hybrid"
    )

    sl = selector.select(
        "The petal (PO:0009032) develops from the floral meristem during flowering.",
        po_slice,
        metadata={"heading": "Floral organ", "glossary_terms": ["PO:0009031", "sepal"]},
        prior_class_ids=["onto:po_0020148"],
    )
    assert len(sl.vocabulary.classes) <= 15
    assert len(sl.vocabulary.properties) <= 6
    assert sl.parent_schema_fingerprint == po_slice.schema.fingerprint
    assert {"onto:po_0009032", "onto:po_0009031", "onto:po_0020148", "onto:po_0000229"}.issubset(
        set(sl.sub_schema.allowed_classes)
    )

    sl2 = selector.select("The root cap shields the root apical meristem.", po_slice)
    assert "onto:po_0020123" in sl2.sub_schema.allowed_classes

    with pytest.raises(ValueError, match="max_classes"):
        HybridOntologySelector(tbox_idx, max_classes=0)
    with pytest.raises(ValueError, match="max_predicates"):
        HybridOntologySelector(tbox_idx, max_predicates=-1)
    with pytest.raises(ValueError, match="top_k"):
        HybridOntologySelector(tbox_idx, top_k=0)
    with pytest.raises(ValueError, match="hops"):
        HybridOntologySelector(tbox_idx, hops=-1)
    with pytest.raises(ValueError, match="Unsupported search mode"):
        HybridOntologySelector(tbox_idx, mode="bad")  # type: ignore[arg-type]

    other_onto = Ontology.from_dict({"entities": {"Leaf": {"definition": "A leaf."}}})
    with pytest.raises(ValueError, match="fingerprint differs"):
        selector.select("leaf", other_onto)


def test_pipeline_sliced_gliner_relex_beats_full_po_with_zero_reloads(
    tmp_path: Path, po_slice: Ontology
) -> None:
    excerpts = json.loads((FIXTURE_DIR / "excerpts.json").read_text(encoding="utf-8"))["excerpts"]
    gold = json.loads((FIXTURE_DIR / "gold.json").read_text(encoding="utf-8"))

    tbox_idx, _ = OntologyHybridIndex.sync(
        tmp_path / "tbox", po_slice, embeddings=HashEmbeddings(dimension=32)
    )
    selector = HybridOntologySelector(tbox_idx, max_classes=20, max_predicates=8, mode="lexical")

    loader_calls = 0

    def _loader(*_args, **_kwargs):
        nonlocal loader_calls
        loader_calls += 1
        return _WindowCappedRelexModel(max_window_tokens=1024)

    base_relex = GlinerRelexExtractor(
        po_slice.schema,
        device="cpu",
        loader=_loader,
        **po_slice.vocabulary.extractor_options(),
        threshold=0.5,
    )

    assert (
        sum(len(extract(ex["text"], po_slice.schema, base_relex).entities) for ex in excerpts[:3])
        == 0
    )
    assert loader_calls == 1

    gold_entity_classes_by_ex: dict[str, set[str]] = {}
    for row in gold["entity_linking"]:
        gold_entity_classes_by_ex.setdefault(row["excerpt_id"], set()).add(row["class_po"])
    gold_rels_by_ex: dict[str, set[tuple[str, str, str]]] = {}
    for row in gold["relations"]:
        gold_rels_by_ex.setdefault(row["excerpt_id"], set()).add(
            (row["subject"], row["predicate"], row["object"])
        )
        gold_entity_classes_by_ex.setdefault(row["excerpt_id"], set()).update(
            (row["subject"], row["object"])
        )

    tp_e = fp_e = fn_e = tp_r = 0
    select_ms_list: list[float] = []
    id_to_ext = {c.class_id: c.external_id for c in po_slice.tbox.active_classes.values()}

    for ex in excerpts:
        t0 = perf_counter()
        sl = selector.select(ex["text"], po_slice, metadata={"title": ex["title"]})
        select_ms_list.append((perf_counter() - t0) * 1000.0)
        res = extract(ex["text"], po_slice.schema, base_relex, vocabulary_slice=sl)

        pred_classes = {id_to_ext[e.class_id] for e in res.entities if e.class_id in id_to_ext}
        gold_classes = gold_entity_classes_by_ex.get(ex["excerpt_id"], set())
        if gold_classes:
            tp_e += len(pred_classes & gold_classes)
            fp_e += len(pred_classes - gold_classes)
            fn_e += len(gold_classes - pred_classes)

        ent_by_key = {e.local_key: id_to_ext.get(e.class_id, "") for e in res.entities}
        pred_rels = {
            (
                ent_by_key.get(r.subject_key, ""),
                r.predicate_id.removeprefix("onto:"),
                ent_by_key.get(r.object_key, ""),
            )
            for r in res.relations
        }
        tp_r += len(pred_rels & gold_rels_by_ex.get(ex["excerpt_id"], set()))

    assert loader_calls == 1
    select_ms_list.sort()
    assert select_ms_list[len(select_ms_list) // 2] <= 25.0
    ent_prec = tp_e / max(1, tp_e + fp_e)
    ent_rec = tp_e / max(1, tp_e + fn_e)
    assert (2 * ent_prec * ent_rec / max(1e-9, ent_prec + ent_rec)) >= 0.65
    assert tp_r > 0


def test_pipeline_selector_integration_and_cache_invalidation(
    tmp_path: Path, po_slice: Ontology
) -> None:
    emb = HashEmbeddings(dimension=32)
    t1 = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)

    with KnowledgeBase.open(tmp_path / "ws", ontology=po_slice, embeddings=emb) as kb:
        kb.sync_ontology_index()
        svc = kb.search_service()

        with pytest.raises(TypeError, match="OntologySelector"):
            Pipeline(ontology_selector="not-a-selector")  # type: ignore[arg-type]

        seen_schema_sizes: list[int] = []

        def _callable_extractor(passage, schema, context):
            del context
            seen_schema_sizes.append(len(schema.allowed_classes))
            if "petal" in passage.text.lower():
                return {
                    "entities": [
                        {
                            "key": "e0",
                            "name": "petal",
                            "class_id": "onto:po_0009032",
                            "quote": "petal",
                        }
                    ],
                    "relations": [],
                }
            return {"entities": [], "relations": []}

        sel_20 = HybridOntologySelector(svc, max_classes=20, max_predicates=4, mode="hybrid")
        pipe_20 = Pipeline(extractor=_callable_extractor, ontology_selector=sel_20)

        text = "The colorful petal develops from a floral meristem."
        cap = capture_text(
            text,
            document=TextDocument(key=SourceKey(source_instance="study:1", native_key="doc:1")),
            timing=RevisionTiming(valid=ValidInterval(start=t1), observed_at=t1, info_horizon=t1),
        )

        def _parse(doc, enr: Enricher) -> None:
            doc_id = enr.entity("Document", key="doc:1", evidence="doc:1")
            span = SourceSpan(
                revision_id=doc.revision.revision_id,
                content=doc.revision.content,
                start=0,
                end=len(doc.data),
            )
            enr.passage(span, owner=doc_id)

        batch = parse_enriched(cap, _parse)
        cache_store: dict[tuple[int, str], CachedPassageExtraction] = {}

        def _load(idx: int, fp: str) -> CachedPassageExtraction | None:
            return cache_store.get((idx, fp))

        def _save(idx: int, fp: str, item: CachedPassageExtraction) -> None:
            rt = CachedPassageExtraction.from_dict(item.to_dict())
            assert rt.vocabulary_fingerprint is not None
            cache_store[(idx, fp)] = rt

        run1 = enrich_with_pipeline(
            batch,
            capture=cap,
            ontology=po_slice,
            pipeline=pipe_20,
            load_passage=_load,
            save_passage=_save,
        )
        assert len(seen_schema_sizes) == 1 and seen_schema_sizes[0] <= 20
        assert any(
            e.metadata.to_dict().get("ontology_class") == "onto:po_0009032"
            for e in run1.enrichment.entities
        )

        enrich_with_pipeline(
            batch,
            capture=cap,
            ontology=po_slice,
            pipeline=pipe_20,
            load_passage=_load,
            save_passage=_save,
        )
        assert len(seen_schema_sizes) == 1

        sel_12 = HybridOntologySelector(svc, max_classes=12, max_predicates=4, mode="hybrid")
        pipe_12 = Pipeline(extractor=_callable_extractor, ontology_selector=sel_12)
        enrich_with_pipeline(
            batch,
            capture=cap,
            ontology=po_slice,
            pipeline=pipe_12,
            load_passage=_load,
            save_passage=_save,
        )
        assert len(seen_schema_sizes) == 2 and seen_schema_sizes[1] <= 12

        report = kb.ingest(cap, parser=_parse, pipeline=pipe_12)
        assert report.entities >= 2


def test_two_pass_sliced_extractor_broad_to_leaf_refinement(
    tmp_path: Path, po_slice: Ontology
) -> None:
    tbox_idx, _ = OntologyHybridIndex.sync(
        tmp_path / "tbox", po_slice, embeddings=HashEmbeddings(dimension=32)
    )
    selector = HybridOntologySelector(tbox_idx, max_classes=16, max_predicates=6, mode="lexical")
    broad = select_upper_branch_classes(po_slice, max_classes=10)
    assert 1 <= len(broad) <= 10

    loader_calls = 0

    def _loader(*_args, **_kwargs):
        nonlocal loader_calls
        loader_calls += 1
        return _WindowCappedRelexModel(max_window_tokens=1024)

    base = GlinerRelexExtractor(
        po_slice.schema,
        device="cpu",
        loader=_loader,
        **po_slice.vocabulary.extractor_options(),
        threshold=0.5,
    )
    two_pass = TwoPassSlicedExtractor(base, po_slice, selector, broad_max_classes=10, span_top_k=3)
    assert two_pass.vocabulary_fingerprint == selector.selector_spec.fingerprint
    sl = selector.select("petal", po_slice)
    cloned = two_pass.with_vocabulary(sl)
    assert cloned.vocabulary_fingerprint == sl.slice_fingerprint

    res = extract(
        "The plant anatomical entity petal develops from floral meristem.",
        po_slice.schema,
        cloned,
    )
    assert loader_calls == 1
    assert cloned.last_report.pass1_classes <= 10
    assert cloned.last_report.pass2_classes <= 16
    assert cloned.last_report.slice_fingerprint is not None
    assert any(e.class_id == "onto:po_0009032" for e in res.entities)

    with pytest.raises(TypeError, match="with_vocabulary"):
        TwoPassSlicedExtractor(object(), po_slice, selector)  # type: ignore[arg-type]
