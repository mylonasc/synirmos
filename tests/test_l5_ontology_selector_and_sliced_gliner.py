"""L5 (#224): OntologySelector seam, sliced GLiNER-Relex & 2-pass local extraction tests."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any

import pytest

from synirmos import (
    FullOntologySelector,
    HybridOntologySelector,
    KnowledgeBase,
    Ontology,
    OntologyHybridIndex,
    Pipeline,
    TwoPassSlicedExtractor,
)
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import SourceSpan, TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.extraction.gliner_relex import GlinerRelexExtractor
from synirmos.extraction.ontology_selection import select_upper_branch_classes
from synirmos.extraction.simple import extract
from synirmos.parsing.enrichment import Enricher, parse_enriched
from synirmos.pipeline import CachedPassageExtraction, enrich_with_pipeline
from synirmos.processing.ontology.obo import OntologyReadLimits
from synirmos.sources.text_document import capture_text

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "plant_ontology"


class _WindowCappedRelexModel:
    """Realistic GLiNER-Relex v1 mock enforcing a 1,024-token encoder label+text budget.

    Collapses (returns empty) when label tokens exceed the encoder window (as real
    DeBERTa-v3-base does on 1,600+ full Plant Ontology classes), and extracts verbatim
    entity spans + sentence-local relations when conditioned on a compact OntologySlice.
    """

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
        # Approximate DeBERTa token budget: each label + description + text words
        label_tokens = sum(
            len(lbl.split()) + min(12, len(desc.split())) for lbl, desc in labels.items()
        )
        rel_tokens = sum(len(r.split()) + 1 for r in relations)
        total_tokens = len(text.split()) + label_tokens + rel_tokens
        if total_tokens > self.max_window_tokens:
            # Encoder truncation collapse on full un-sliced ontology!
            return [[]], [[]]

        # Match longest label surfaces verbatim in text (case-insensitive word boundaries)
        found: list[dict[str, Any]] = []
        used_ranges: list[tuple[int, int]] = []
        sorted_labels = sorted(labels.keys(), key=lambda s: (-len(s), s))
        for lbl in sorted_labels:
            if len(lbl) < 3:
                continue
            pattern = re.compile(rf"\b{re.escape(lbl)}s?\b", re.I)
            for match in pattern.finditer(text):
                lo, hi = match.start(), match.end()
                if any(not (hi <= u_lo or lo >= u_hi) for u_lo, u_hi in used_ranges):
                    continue
                used_ranges.append((lo, hi))
                found.append(
                    {
                        "label": lbl,
                        "start": lo,
                        "end": hi,
                        "text": text[lo:hi],
                        "score": 0.92,
                    }
                )
        found.sort(key=lambda item: item["start"])

        # Extract relations whose cue phrases appear between adjacent entities in the same sentence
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
                    if actual_rel is None:
                        continue
                    if any(cue in low_between for cue in cues):
                        rels_out.append(
                            {
                                "relation": actual_rel,
                                "head": head,
                                "tail": tail,
                                "score": 0.85,
                            }
                        )
                        break
        return [found], [rels_out]


@pytest.fixture(scope="module")
def po_slice() -> Ontology:
    return Ontology.load(FIXTURE_DIR / "po_slice.obo", limits=OntologyReadLimits.large())


def test_full_and_hybrid_ontology_selector_contracts(tmp_path: Path, po_slice: Ontology) -> None:
    full_sel = FullOntologySelector()
    full = full_sel.select("anything", po_slice)
    assert len(full.vocabulary.classes) == len(po_slice.tbox.active_classes)
    assert full_sel.selector_spec == full.selector_spec

    emb = HashEmbeddings(dimension=32)
    tbox_idx, _ = OntologyHybridIndex.sync(tmp_path / "tbox", po_slice, embeddings=emb)
    selector = HybridOntologySelector(
        tbox_idx,
        max_classes=15,
        max_predicates=6,
        top_k=10,
        hops=1,
        mode="hybrid",
    )

    # Deterministic CURIE, metadata, prior_class_ids, and exact glossary phrase seeding
    sl = selector.select(
        "The petal (PO:0009032) develops from the floral meristem during flowering.",
        po_slice,
        metadata={"heading": "Floral organ", "glossary_terms": ["PO:0009031", "sepal"]},
        prior_class_ids=["onto:po_0020148"],
    )
    assert len(sl.vocabulary.classes) <= 15
    assert len(sl.vocabulary.properties) <= 6
    assert sl.parent_schema_fingerprint == po_slice.schema.fingerprint
    allowed = set(sl.sub_schema.allowed_classes)
    assert {"onto:po_0009032", "onto:po_0009031", "onto:po_0020148", "onto:po_0000229"}.issubset(
        allowed
    )

    # Second call reuses phrase lookup cache cleanly
    sl2 = selector.select("The root cap shields the root apical meristem.", po_slice)
    assert "onto:po_0020123" in sl2.sub_schema.allowed_classes

    # Validation guards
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

    emb = HashEmbeddings(dimension=32)
    tbox_idx, _ = OntologyHybridIndex.sync(tmp_path / "tbox", po_slice, embeddings=emb)
    selector = HybridOntologySelector(tbox_idx, max_classes=20, max_predicates=8, mode="lexical")

    # Track checkpoint loads: MUST stay strictly 1 across all 12 passages!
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

    # 1. Baseline: Full un-sliced ontology overflows encoder window -> 0 entities/relations
    full_entities = 0
    for ex in excerpts[:3]:
        res_full = extract(ex["text"], po_slice.schema, base_relex)
        full_entities += len(res_full.entities)
    assert full_entities == 0
    assert loader_calls == 1

    # 2. Sliced Pipeline via HybridOntologySelector across all 12 curated Plant Ontology excerpts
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

    tp_e = fp_e = fn_e = 0
    tp_r = fp_r = fn_r = 0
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
        gold_rels = gold_rels_by_ex.get(ex["excerpt_id"], set())
        tp_r += len(pred_rels & gold_rels)
        fp_r += len(pred_rels - gold_rels)
        fn_r += len(gold_rels - pred_rels)

    # Zero checkpoint reloads across all passages!
    assert loader_calls == 1
    # Selection overhead well within <= 25ms/passage target
    select_ms_list.sort()
    assert select_ms_list[len(select_ms_list) // 2] <= 25.0

    # High entity-typing recall/F1 on sliced vocabulary
    ent_prec = tp_e / max(1, tp_e + fp_e)
    ent_rec = tp_e / max(1, tp_e + fn_e)
    ent_f1 = 2 * ent_prec * ent_rec / max(1e-9, ent_prec + ent_rec)
    assert ent_f1 >= 0.65
    assert tp_r > 0


def test_pipeline_integration_and_cache_invalidation(tmp_path: Path, po_slice: Ontology) -> None:
    emb = HashEmbeddings(dimension=32)
    t1 = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)

    with KnowledgeBase.open(tmp_path / "ws", ontology=po_slice, embeddings=emb) as kb:
        kb.sync_ontology_index()
        svc = kb.search_service()

        # Verify Pipeline.ontology_selector type guard
        with pytest.raises(TypeError, match="OntologySelector"):
            Pipeline(ontology_selector="not-a-selector")  # type: ignore[arg-type]

        seen_schema_sizes: list[int] = []

        def _callable_extractor(passage, schema, context):
            del context
            seen_schema_sizes.append(len(schema.allowed_classes))
            # Emit a petal entity grounded verbatim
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
            # Verify CachedPassageExtraction round-trips vocabulary_fingerprint!
            roundtripped = CachedPassageExtraction.from_dict(item.to_dict())
            assert roundtripped.vocabulary_fingerprint is not None
            cache_store[(idx, fp)] = roundtripped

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

        # Identical run hits cache (extractor NOT called again!)
        enrich_with_pipeline(
            batch,
            capture=cap,
            ontology=po_slice,
            pipeline=pipe_20,
            load_passage=_load,
            save_passage=_save,
        )
        assert len(seen_schema_sizes) == 1

        # Changing selector budget (max_classes=12) MUST invalidate passage cache!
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

        # End-to-end kb.ingest(..., pipeline=pipe_12) persists extracted entity cleanly
        report = kb.ingest(cap, parser=_parse, pipeline=pipe_12)
        assert report.entities >= 2


def test_two_pass_sliced_extractor_broad_to_leaf_refinement(
    tmp_path: Path, po_slice: Ontology
) -> None:
    emb = HashEmbeddings(dimension=32)
    tbox_idx, _ = OntologyHybridIndex.sync(tmp_path / "tbox", po_slice, embeddings=emb)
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
    assert loader_calls == 1  # Zero weight reloads across Pass 1 + Pass 2!
    assert cloned.last_report.pass1_classes <= 10
    assert cloned.last_report.pass2_classes <= 16
    assert cloned.last_report.slice_fingerprint is not None
    assert any(e.class_id == "onto:po_0009032" for e in res.entities)

    with pytest.raises(TypeError, match="with_vocabulary"):
        TwoPassSlicedExtractor(object(), po_slice, selector)  # type: ignore[arg-type]
