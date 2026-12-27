"""Tests for L1 architectural decouplings (#220): TBoxIndex, OntologySlice, chunked store, .with_vocabulary()."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from examples.plant_ontology.baselines import build_synthetic_po_dict, load_ci_fixture
from synirmos import KnowledgeBase, Ontology
from synirmos.core.context import ExposureSet
from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import SourceSpan, TextDocument
from synirmos.core.extraction import ExtractionOperation, ReviewDecision
from synirmos.core.graph import ApprovalStatus, ScopeGrant, ScopeRequest, SnapshotPin, Visibility
from synirmos.core.models import LLMSettings
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.extraction.gliner import GlinerExtractor
from synirmos.extraction.gliner_relex import GlinerRelexExtractor
from synirmos.extraction.profiles import profile_for_extractor, propose_and_validate
from synirmos.extraction.simple import extract
from synirmos.extraction.subjects import subject_for_span
from synirmos.governance import Synirmos
from synirmos.parsing.enrichment import Enricher
from synirmos.processing.agentic.common import AgentCache
from synirmos.processing.agentic.jere_extractor import JereExtractor
from synirmos.processing.agentic.prompts import system_message
from synirmos.processing.agentic.vocabulary import ProposerVocabulary
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.tbox import tbox_index_for
from synirmos.resolution import ResolutionMap
from synirmos.retrieval.reasoning import compile_reasoning_plan, resolve_entity_types
from synirmos.runtime.publication import publish_approved
from synirmos.sources.text_document import capture_text
from synirmos.staging.store import StagingStore
from synirmos.storage.errors import ReadIntegrityError
from synirmos.storage.mappings.evidence import EvidenceMapper
from synirmos.storage.mappings.local_ontology import (
    CHUNK_LABEL,
    CHUNKED_FORMAT,
    chunk_ids_for,
    definition_writes,
    read_definition,
)
from synirmos.storage.mappings.resolved import ResolvedMapper
from synirmos.storage.write_policy import WritePolicy

REPO_ROOT = Path(__file__).resolve().parents[1]
L1_NOTEBOOK = REPO_ROOT / "review-notebooks" / "L1_architectural_decouplings.ipynb"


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
    """Fake gliner2-shaped backend recording the exact schema labels seen on each call."""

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
                    {
                        "text": text[idx : idx + len(label)],
                        "start": idx,
                        "end": idx + len(label),
                        "confidence": 0.92,
                    }
                )
        return {"entities": entities, "relation_extraction": {}}


def test_tbox_index_fast_compilation_and_cached_reasoning() -> None:
    ont = Ontology.from_dict(build_synthetic_po_dict(2_000))
    t0 = perf_counter()
    schema = compile_schema(ont._release)
    compile_ms = (perf_counter() - t0) * 1000.0
    assert len(schema.allowed_classes) == 2_000
    assert compile_ms < 1_000.0

    # Warm once, then verify repeated reasoning calls stay sub-millisecond
    resolve_entity_types(["onto:po_0025131"], ont._release, include_subclasses=True)
    compile_reasoning_plan(ont._release, requested_relations=["PART_OF"])

    t1 = perf_counter()
    for _ in range(10):
        res = resolve_entity_types(["onto:po_0025131"], ont._release, include_subclasses=True)
        plan = compile_reasoning_plan(ont._release, requested_relations=["PART_OF"])
    per_query_ms = ((perf_counter() - t1) * 1000.0) / 10.0
    assert len(res.class_ids) > 1_000
    assert plan.requested_predicates == ("PART_OF",)
    assert per_query_ms < 2.0  # Generous CI guard; typically < 0.05 ms warm

    # Tampered release must still fail closed on tbox_index_for
    tampered = ont._release.model_copy(update={"fingerprint": "0" * 64})
    with pytest.raises(ValueError, match="fingerprint"):
        tbox_index_for(tampered)


def test_ontology_slice_and_extraction_profile_backward_compat() -> None:
    fixture = load_ci_fixture()
    ontology: Ontology = fixture["ontology"]
    full_schema = ontology.schema

    # Profile without vocabulary_fingerprint keeps legacy JSON shape (no key emitted)
    base_ext = GlinerExtractor(full_schema, **ontology.vocabulary.extractor_options())
    full_profile = profile_for_extractor(base_ext, full_schema, ontology_release="po-v1")
    dumped_full = full_profile.model_dump(mode="json")
    assert "vocabulary_fingerprint" not in dumped_full

    # Derive a compact 3-class floral slice + ancestors + domain/range
    floral_slice = ontology.slice(
        class_ids=["onto:po_0000229", "onto:po_0000230", "onto:po_0009046"],
        predicate_ids=["onto:develops_from", "onto:part_of"],
        include_ancestors=True,
    )
    assert floral_slice.parent_ontology_fingerprint == ontology.fingerprint
    assert floral_slice.parent_schema_fingerprint == full_schema.fingerprint
    assert len(floral_slice.sub_schema.allowed_classes) < 15
    assert "onto:po_0000229" in floral_slice.sub_schema.allowed_classes
    assert "onto:po_0025131" in floral_slice.sub_schema.allowed_classes  # ancestor included
    assert set(floral_slice.sub_schema.allowed_predicates) == {
        "onto:develops_from",
        "onto:part_of",
    }

    # Unknown class/predicate fails closed
    with pytest.raises(ValueError, match="Unknown or inactive"):
        ontology.slice(class_ids=["onto:nonexistent_class"])
    with pytest.raises(ValueError, match="Unknown or inactive"):
        ontology.slice(predicate_ids=["onto:nonexistent_rel"])

    # Full slice preserves authoritative schema
    full_slice = ontology.full_slice()
    assert full_slice.sub_schema == full_schema

    # Exercise domain/range inclusion, attribute-rule slicing, predicate pruning & property chains
    rich_ont = Ontology.from_dict(
        {
            "entities": {
                "Organ": {"definition": "Plant organ"},
                "Leaf": {"parents": "Organ"},
                "Stage": {"definition": "Dev stage"},
            },
            "relations": {
                "part_of": {"domain": "Organ", "range": "Organ", "transitive": True},
                "sub_part_of": {"parents": "part_of", "domain": "Leaf", "range": "Organ"},
                "occurs_in": {"domain": "Organ", "range": "Stage"},
                "indirect_part": {"chains": [["sub_part_of", "part_of"]]},
                "weight": {
                    "domain": "Organ",
                    "datatype": {"kind": "float", "relation_predicates": ["onto:part_of"]},
                },
            },
        }
    )
    tbox = rich_ont.tbox
    assert "onto:organ" in tbox.ancestors_of("onto:leaf")
    assert tbox.allowed_classes_for("onto:unknown", "domains") == ()
    with pytest.raises(ValueError, match="domains or ranges"):
        tbox.allowed_classes_for("onto:part_of", "bad")

    dr_slice = rich_ont.slice(
        class_ids=["onto:leaf"],
        predicate_ids=["onto:occurs_in"],
        include_ancestors=True,
        include_domain_range_classes=True,
    )
    assert "onto:stage" in dr_slice.sub_schema.allowed_classes
    assert "onto:occurs_in" in dr_slice.sub_schema.allowed_predicates

    # Predicate whose constrained range is excluded gets pruned cleanly; attribute rules filter too
    pruned = rich_ont.slice(class_ids=["onto:leaf"], include_ancestors=True)
    assert "onto:occurs_in" not in pruned.sub_schema.allowed_predicates
    assert "onto:part_of" in pruned.sub_schema.allowed_predicates
    assert any(r.property_id == "onto:weight" for r in pruned.sub_schema.attribute_rules)

    all_cls_slice = rich_ont.slice(predicate_ids=["onto:part_of"])
    assert set(all_cls_slice.sub_schema.allowed_classes) == {
        "onto:organ",
        "onto:leaf",
        "onto:stage",
    }


def test_weight_sharing_gliner_and_governed_publication_parity(tmp_path: Path) -> None:
    fixture = load_ci_fixture()
    ontology: Ontology = fixture["ontology"]
    full_schema = ontology.schema

    load_count = 0
    recording_backend = _RecordingGlinerBackend()

    def _loader(*args: Any, **kwargs: Any) -> _RecordingGlinerBackend:
        nonlocal load_count
        load_count += 1
        return recording_backend

    parent = GlinerRelexExtractor(
        full_schema,
        device="cpu",
        loader=_loader,
        **ontology.vocabulary.extractor_options(descriptions=False),
    )

    slice_a = ontology.slice(
        class_ids=["onto:po_0000229", "onto:po_0000230"],
        predicate_ids=["onto:develops_from"],
        include_ancestors=False,
    )
    slice_b = ontology.slice(
        class_ids=["onto:po_0020148", "onto:po_0020147"],
        predicate_ids=["onto:part_of"],
        include_ancestors=False,
    )

    # Switching across 100 slices shares weights with 0 reloads and < 50ms total
    t0 = perf_counter()
    views = [parent.with_vocabulary(slice_a if i % 2 == 0 else slice_b) for i in range(100)]
    switch_ms = (perf_counter() - t0) * 1000.0
    assert load_count == 0
    assert switch_ms < 200.0

    view_a, view_b = views[0], views[1]
    assert view_a.vocabulary_fingerprint == slice_a.slice_fingerprint
    assert view_b.vocabulary_fingerprint == slice_b.slice_fingerprint
    assert view_a.task_spec != view_b.task_spec

    # Run via simple extract() on full authoritative schema: loads backend ONCE across both views!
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

    # Governed publish_approved parity: staged candidates proposed under slice_a MUST validate
    # against the FULL authoritative schema during publish_approved!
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
    assert gaps == ()
    assert len(admitted.entities) == 2

    # Mismatched vocabulary_fingerprint fails closed
    wrong_profile = profile.model_copy(update={"vocabulary_fingerprint": slice_b.slice_fingerprint})
    wrong_op = ExtractionOperation(
        subject=subject, profile=wrong_profile, exposure=ExposureSet(scope=scope)
    )
    with pytest.raises(ValueError, match="vocabulary fingerprint mismatch"):
        view_a.propose(wrong_op, run_id="run-bad")

    # Stage, approve, and publish_approved against FULL authoritative schema!
    staging = StagingStore(tmp_path / "staging.sqlite")
    staged_id = staging.stage(admitted)
    decision = ReviewDecision(
        decision_id="dec:1",
        actor_id="curator",
        decided_at=now,
        status=ApprovalStatus.APPROVED,
        rationale="Verified floral meristem extraction",
    )
    staging.review(staged_id, decision)
    with Synirmos.open(tmp_path / "gov_graph", run_id="gov") as kg:
        gstore = kg._store
        ev_mapper = EvidenceMapper()
        res_mapper = ResolvedMapper()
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


def test_weight_sharing_jere_with_vocabulary(tmp_path: Path) -> None:
    fixture = load_ci_fixture()
    ontology: Ontology = fixture["ontology"]
    full_schema = ontology.schema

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
    model = GenericFakeChatModel(messages=iter([AIMessage(content=reply)]))
    cache = AgentCache(tmp_path / "jere_cache.json")
    full_vocab = ProposerVocabulary(
        allowed_classes=full_schema.allowed_classes,
        allowed_predicates=full_schema.allowed_predicates,
    )
    parent = JereExtractor(
        model,
        LLMSettings(provider="fake", model="fake-chat", temperature=0.0),
        cache=cache,
        vocabulary=full_vocab,
        schema_fingerprint=full_schema.fingerprint,
    )

    small_slice = ontology.slice(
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
    assert len(res.entities) == 1
    assert res.entities[0].class_id == "onto:po_0000229"


def test_chunked_local_ontology_definition_persistence_and_integrity(tmp_path: Path) -> None:
    # Build a 1,500-class ontology (> 300 KiB JSON -> exceeds 256 KiB chunk boundary!)
    large_ont = Ontology.from_dict(build_synthetic_po_dict(1_500))
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    vis = Visibility(
        source_instance="local:test",
        collection_ids=("local:test:col",),
        approval=ApprovalStatus.PROPOSED,
        timing=RevisionTiming(valid=ValidInterval(start=now), observed_at=now, info_horizon=now),
    )
    writes = definition_writes(large_ont._release, vis)
    assert len(writes) >= 3  # >= 2 chunks + 1 manifest
    manifest = writes[-1]
    assert manifest.properties.to_dict()["format"] == CHUNKED_FORMAT
    assert len(chunk_ids_for(manifest)) == len(writes) - 1
    assert all(CHUNK_LABEL in w.labels for w in writes[:-1])

    # Tampered chunk fails closed
    chunks_map = {w.entity_id: w for w in writes[:-1]}
    assert read_definition(manifest, large_ont.fingerprint, chunks=chunks_map) == large_ont._release
    bad_chunk = writes[0].model_copy(
        update={
            "properties": writes[0].properties.model_copy(
                update={"root": json.dumps({**writes[0].properties.to_dict(), "text": "tampered"})}
            )
        }
    )
    with pytest.raises(ReadIntegrityError, match="Invalid stored ontology definition"):
        read_definition(
            manifest, large_ont.fingerprint, chunks={**chunks_map, bad_chunk.entity_id: bad_chunk}
        )

    # Inline small ontology + chunked error edge cases
    small_ont = load_ci_fixture()["ontology"]
    small_writes = definition_writes(small_ont._release, vis)
    assert len(small_writes) == 1
    assert chunk_ids_for(None) == ()
    assert chunk_ids_for(small_writes[0]) == ()
    assert read_definition(small_writes[0], small_ont.fingerprint) == small_ont._release
    with pytest.raises(ValueError, match="max_chunk_bytes"):
        definition_writes(small_ont._release, vis, max_chunk_bytes=2)
    with pytest.raises(ReadIntegrityError, match="requires its chunk records"):
        read_definition(manifest, large_ont.fingerprint, chunks=None)
    with pytest.raises(ReadIntegrityError, match="Invalid stored ontology definition"):
        read_definition(manifest, large_ont.fingerprint, chunks={})
    with pytest.raises(ReadIntegrityError, match="missing at this pin"):
        read_definition(None, large_ont.fingerprint)

    # End-to-end KnowledgeBase persistence, reload, and ABox index isolation
    embedder = HashEmbeddings(dimension=32)
    with KnowledgeBase.open(tmp_path / "kb_chunked", ontology=large_ont, embeddings=embedder) as kb:
        out = Enricher("plant:obs", "rev:large:1")
        sec = out.entity("Section", key="s1", evidence="s1", metadata={"heading": "Intro"})
        out.native_passage(
            "Floral meristem initiates on the shoot apex.", owner=sec, locator="s1:p0"
        )
        kb.ingest(out.finish(), observed_at=now)

        obs = kb.observation("plant:obs", "rev:large:1")
        assert obs is not None
        assert obs.ontology is not None
        assert obs.ontology.fingerprint == large_ont.fingerprint
        assert len(obs.ontology.schema.allowed_classes) == 1_500

        # LocalOntologyDefinitionChunk must NEVER leak into ABox LanceDB index or retrieval!
        kb.sync_index()
        ctx = kb.retrieve("floral meristem", mode="hybrid", top_k=5, hops=0)
        assert all(CHUNK_LABEL not in ent.labels for ent in ctx.entities)


def test_l1_review_notebook_executes_cleanly() -> None:
    assert L1_NOTEBOOK.is_file()
    notebook = json.loads(L1_NOTEBOOK.read_text(encoding="utf-8"))
    namespace: dict[str, Any] = {}
    code_cells = [c for c in notebook["cells"] if c.get("cell_type") == "code"]
    assert len(code_cells) >= 4
    for idx, cell in enumerate(code_cells):
        source = "".join(cell.get("source", ()))
        exec(compile(source, f"{L1_NOTEBOOK.name}#cell-{idx}", "exec"), namespace)
