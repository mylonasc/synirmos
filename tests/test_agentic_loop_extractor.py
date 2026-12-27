"""Bounded LangChain/LangGraph agentic extraction, ontology mapping, and entity disambiguation."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from synirmos import (
    AgenticLoopExtractor,
    AgenticLoopLimits,
    HybridOntologySelector,
    KnowledgeBase,
    Ontology,
    Pipeline,
)
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import SourceSpan, TextDocument
from synirmos.core.graph import WriteLimits
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.extraction.gliner_relex import GlinerRelexExtractor
from synirmos.extraction.simple import extract
from synirmos.parsing.enrichment import Enricher
from synirmos.processing.agentic.common import AgentCache
from synirmos.processing.agentic.prompts import slice_system_message, system_message
from synirmos.processing.agentic.vocabulary import ProposerVocabulary
from synirmos.processing.ontology.obo import OntologyReadLimits
from synirmos.sources.text_document import capture_text

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "plant_ontology"


class _ScriptedToolChatModel(BaseChatModel):
    """Deterministic offline LangChain BaseChatModel replaying scripted tool + JSON turns."""

    script: list[AIMessage]
    cursor: int = 0
    seen_prompts: list[str] = []

    @property
    def _llm_type(self) -> str:
        return "scripted-test-chat"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Any:
        del tools, kwargs
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        del stop, run_manager, kwargs
        if messages:
            self.seen_prompts.append(str(messages[0].content))
        idx = min(self.cursor, len(self.script) - 1)
        self.cursor += 1
        return ChatResult(generations=[ChatGeneration(message=self.script[idx])])


class _StubSpanModel:
    def inference(self, texts, *, labels, relations, **_kw):
        del relations
        text = texts[0]
        ents = []
        for lbl in labels:
            pos = text.lower().find(lbl.lower())
            if pos >= 0:
                ents.append(
                    {
                        "label": lbl,
                        "start": pos,
                        "end": pos + len(lbl),
                        "text": text[pos : pos + len(lbl)],
                        "score": 0.9,
                    }
                )
        return [ents], [[]]


@pytest.fixture(scope="module")
def po_slice() -> Ontology:
    return Ontology.load(FIXTURE_DIR / "po_slice.obo", limits=OntologyReadLimits.large())


def test_compact_slice_prompt_achieves_major_token_reduction(
    tmp_path: Path, po_slice: Ontology
) -> None:
    emb = HashEmbeddings(dimension=32)
    with KnowledgeBase.open(tmp_path / "ws", ontology=po_slice, embeddings=emb) as kb:
        kb.sync_ontology_index()
        sel = HybridOntologySelector(
            kb.search_service(), max_classes=12, max_predicates=4, mode="lexical"
        )
        compact_slice = sel.select("Each petal develops from a floral meristem.", po_slice)

        # Full flat dump over 176 classes vs compact 12-class slice
        full_vocab = ProposerVocabulary(
            allowed_classes=po_slice.schema.allowed_classes,
            allowed_predicates=po_slice.schema.allowed_predicates,
        )
        full_prompt = system_message(full_vocab, (), max_entities=32, max_relations=64)
        slice_prompt = slice_system_message(
            compact_slice, (), max_entities=32, max_relations=64, max_tool_steps=8
        )
        assert len(slice_prompt) < len(full_prompt)

        # If live 1,659-class po.obo is present, verify >= 80% schema token reduction!
        live_obo = Path("examples/plant_ontology/.cache/ontology/po.obo")
        if live_obo.is_file():
            po_full = Ontology.load(live_obo, limits=OntologyReadLimits.large())
            full_po_prompt = system_message(
                ProposerVocabulary(
                    allowed_classes=po_full.schema.allowed_classes,
                    allowed_predicates=po_full.schema.allowed_predicates,
                ),
                (),
                max_entities=32,
                max_relations=64,
            )
            reduction = 1.0 - (len(slice_prompt) / len(full_po_prompt))
            assert reduction >= 0.80


def test_agentic_loop_unified_tools_mapping_disambiguation_and_pipeline(
    tmp_path: Path, po_slice: Ontology
) -> None:
    emb = HashEmbeddings(dimension=32)
    t1 = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)

    with KnowledgeBase.open(tmp_path / "ws", ontology=po_slice, embeddings=emb) as kb:
        kb.sync_ontology_index()
        tbox = po_slice.tbox

        # Seed existing KG with 1 unambiguous entity (floral meristem) and 2 ambiguous meristems!
        def _seed(_src: str, enr: Enricher) -> None:
            enr.entity(
                tbox.id_to_native_label["onto:po_0000229"],
                key="ent:arabidopsis_fm",
                evidence="seed:1",
                metadata={
                    "name": "Arabidopsis floral meristem",
                    "ontology_class": "onto:po_0000229",
                },
            )
            enr.entity(
                tbox.id_to_native_label["onto:po_0020148"],
                key="ent:arabidopsis_sam",
                evidence="seed:2",
                metadata={"name": "shoot apical meristem", "ontology_class": "onto:po_0020148"},
            )
            enr.entity(
                tbox.id_to_native_label["onto:po_0020147"],
                key="ent:arabidopsis_ram",
                evidence="seed:3",
                metadata={"name": "root apical meristem", "ontology_class": "onto:po_0020147"},
            )

        kb.ingest(
            "seed-doc",
            parser=_seed,
            source_instance="study:seed",
            revision_id="rev:seed",
            observed_at=t1,
            limits=WriteLimits(max_records=1024),
        )
        kb.sync_index()
        svc = kb.search_service()

        # Fetch actual persisted entity IDs for the scripted agent turns
        fm_hits = svc.search_graph("Arabidopsis floral meristem", mode="lexical", top_k=3)
        fm_id = next(e.id for e in fm_hits.entities if "floral" in e.name.lower())
        sam_hits = svc.search_graph("shoot apical meristem", mode="lexical", top_k=5)
        sam_id = next(e.id for e in sam_hits.entities if "shoot" in e.name.lower())
        ram_hits = svc.search_graph("root apical meristem", mode="lexical", top_k=5)
        ram_id = next(e.id for e in ram_hits.entities if "root" in e.name.lower())

        passage = (
            "In Arabidopsis thaliana, each petal develops from the Arabidopsis floral meristem, "
            "while the meristem sustains continuous growth."
        )

        # Scripted multi-step LangChain agent: exercises ALL unified tools then outputs grounded JSON
        script = [
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "c1", "name": "propose_spans_gliner", "args": {"max_hints": 10}},
                    {"id": "c2", "name": "search_ontology", "args": {"query": "petal", "top_k": 5}},
                    {"id": "c3", "name": "get_ontology_term", "args": {"identifier": "PO:0000229"}},
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "c4",
                        "name": "search_graph",
                        "args": {"query": "Arabidopsis floral meristem", "top_k": 5},
                    },
                    {
                        "id": "c5",
                        "name": "get_graph_entity",
                        "args": {"entity_id": fm_id, "hops": 1},
                    },
                    {"id": "c6", "name": "search_graph", "args": {"query": "meristem", "top_k": 5}},
                    {
                        "id": "c7",
                        "name": "search_subject_text",
                        "args": {"query": "petal develops from"},
                    },
                    {"id": "c8", "name": "get_subject_excerpt", "args": {"start": 0, "length": 80}},
                ],
            ),
            AIMessage(
                content=json.dumps(
                    {
                        "entities": [
                            {
                                "key": "e0",
                                "name": "petal",
                                "class_id": "PO:0009032",
                                "evidence_quotes": ["petal"],
                            },
                            {
                                "key": "e1",
                                "name": "Arabidopsis floral meristem",
                                "class_id": "onto:po_0000229",
                                "evidence_quotes": ["Arabidopsis floral meristem"],
                                "reuse": fm_id,
                            },
                            {
                                "key": "e2",
                                "name": "meristem",
                                "class_id": "onto:po_0009013",
                                "evidence_quotes": ["the meristem sustains"],
                                # Even if the model mistakenly suggested reuse on an ambiguous mention,
                                # the trust gate MUST strip auto-merge and preserve ambiguity!
                                "reuse": sam_id,
                            },
                        ],
                        "relations": [
                            {
                                "key": "r0",
                                "source": "e0",
                                "target": "e1",
                                "predicate_id": "develops_from",
                                "polarity": "positive",
                                "evidence_quotes": [
                                    "each petal develops from the Arabidopsis floral meristem"
                                ],
                            }
                        ],
                        "link_suggestions": [
                            {
                                "mention_key": "e2",
                                "mention_name": "meristem",
                                "mention_class": "onto:po_0009013",
                                "status": "ambiguous",
                                "candidates": [
                                    {
                                        "entity_id": sam_id,
                                        "name": "shoot apical meristem",
                                        "class_id": "onto:po_0020148",
                                        "score": 0.6,
                                    },
                                    {
                                        "entity_id": ram_id,
                                        "name": "root apical meristem",
                                        "class_id": "onto:po_0020147",
                                        "score": 0.6,
                                    },
                                ],
                                "rationale": "Generic 'meristem' could refer to SAM or RAM; do not auto-merge.",
                            }
                        ],
                        "abstained": False,
                        "rationale": "Mapped PO terms and preserved ambiguity on generic meristem.",
                    }
                )
            ),
        ]

        model = _ScriptedToolChatModel(script=script, seen_prompts=[])
        selector = HybridOntologySelector(svc, max_classes=15, max_predicates=6, mode="lexical")
        span_proposer = GlinerRelexExtractor(
            po_slice.schema,
            device="cpu",
            loader=lambda *_a, **_kw: _StubSpanModel(),
            **po_slice.vocabulary.extractor_options(),
        )
        cache = AgentCache(tmp_path / "agent_cache.json")
        agent = AgenticLoopExtractor(
            model,
            po_slice,
            search_service=svc,
            ontology_selector=selector,
            span_proposer=span_proposer,
            limits=AgenticLoopLimits(max_tool_steps=10, max_repairs=2),
            ontology_mode="lexical",
            graph_mode="lexical",
            cache=cache,
        )

        # Plug directly into Pipeline + kb.ingest()!
        cap = capture_text(
            passage,
            document=TextDocument(key=SourceKey(source_instance="study:new", native_key="p1")),
            timing=RevisionTiming(
                valid=ValidInterval(start=datetime(2026, 5, 2, 12, 0, tzinfo=UTC)),
                observed_at=datetime(2026, 5, 2, 12, 0, tzinfo=UTC),
                info_horizon=datetime(2026, 5, 2, 12, 0, tzinfo=UTC),
            ),
        )

        def _parse(doc, enr: Enricher) -> None:
            doc_id = enr.entity("Document", key="doc:p1", evidence="doc:p1")
            enr.passage(
                SourceSpan(
                    revision_id=doc.revision.revision_id,
                    content=doc.revision.content,
                    start=0,
                    end=len(doc.data),
                ),
                owner=doc_id,
            )

        res = extract(passage, po_slice.schema, agent)
        rep = agent.last_report
        assert rep.cached is False
        assert rep.abstained is False
        assert rep.tool_steps == 8
        assert len(rep.tool_trace) == 8
        assert rep.prompt_chars > 0
        assert len(res.entities) == 3
        assert len(res.relations) == 1
        by_key = {e.local_key: e for e in res.entities}
        assert by_key["e0"].class_id == "onto:po_0009032"
        # Dynamically tool-discovered entity recorded as conservative LinkSuggestion (never unexposed auto-merge)
        assert any(
            s.mention_key == "e1"
            and s.status == "candidate"
            and s.candidates
            and s.candidates[0].entity_id == fm_id
            for s in rep.link_suggestions
        )
        # Ambiguous mention NEVER auto-merged!
        assert by_key["e2"].reuse_entity_id is None
        assert any(s.mention_key == "e2" and s.status == "ambiguous" for s in rep.link_suggestions)

        # Replay hits AgentCache with 0 additional LLM calls!
        cursor_before = model.cursor
        res_cached = extract(passage, po_slice.schema, agent)
        assert agent.last_report.cached is True
        assert model.cursor == cursor_before
        assert len(res_cached.entities) == 3

        # End-to-end Pipeline(extractor=agent) + kb.ingest() works seamlessly
        model.cursor = 0
        pipe = Pipeline(extractor=agent)
        ingest_rep = kb.ingest(cap, parser=_parse, pipeline=pipe)
        assert ingest_rep.entities >= 4


def test_validation_error_branches_and_tool_edge_cases(tmp_path: Path, po_slice: Ontology) -> None:
    """Exercise defensive validation & tool error branches cleanly."""
    emb = HashEmbeddings(dimension=32)
    with KnowledgeBase.open(tmp_path / "ws", ontology=po_slice, embeddings=emb) as kb:
        kb.sync_ontology_index()
        svc = kb.search_service()

        # Script triggering missing/bad tool lookups + malformed entity/relation validation errors
        bad_payload = {
            "entities": [
                "not-a-dict",
                {
                    "key": "",
                    "name": "x",
                    "class_id": "onto:po_0009032",
                    "evidence_quotes": ["petal"],
                },
                {
                    "key": "e0",
                    "name": "",
                    "class_id": "onto:po_0009032",
                    "evidence_quotes": ["petal"],
                },
                {
                    "key": "e1",
                    "name": "x",
                    "class_id": "onto:unknown_cls",
                    "evidence_quotes": ["petal"],
                },
                {
                    "key": "e2",
                    "name": "petal",
                    "class_id": "onto:po_0009032",
                    "evidence_quotes": [],
                },
                {
                    "key": "e3",
                    "name": "petal",
                    "class_id": "onto:po_0009032",
                    "evidence_quotes": ["petal"],
                },
            ],
            "relations": [
                "not-a-dict",
                {
                    "key": "",
                    "source": "e3",
                    "target": "e3",
                    "predicate_id": "onto:develops_from",
                    "evidence_quotes": ["petal"],
                },
                {
                    "key": "r0",
                    "source": "missing",
                    "target": "e3",
                    "predicate_id": "onto:develops_from",
                    "evidence_quotes": ["petal"],
                },
                {
                    "key": "r1",
                    "source": "e3",
                    "target": "e3",
                    "predicate_id": "onto:bad_pred",
                    "evidence_quotes": ["petal"],
                },
                {
                    "key": "r2",
                    "source": "e3",
                    "target": "e3",
                    "predicate_id": "onto:develops_from",
                    "evidence_quotes": [],
                },
                {
                    "key": "r3",
                    "source": "e3",
                    "target": "e3",
                    "predicate_id": "onto:develops_from",
                    "evidence_quotes": ["missing quote"],
                },
            ],
            "link_suggestions": [
                "skip-me",
                {
                    "mention_key": "e3",
                    "status": "unknown_status",
                    "candidates": ["skip", {"entity_id": "not-exposed"}],
                },
            ],
        }
        script = [
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "t1", "name": "get_ontology_term", "args": {"identifier": "PO:9999999"}},
                    {
                        "id": "t2",
                        "name": "get_graph_entity",
                        "args": {"entity_id": "entity:missing"},
                    },
                    {"id": "t3", "name": "search_subject_text", "args": {"query": "   "}},
                    {"id": "t4", "name": "search_graph", "args": {"query": "petal"}},
                ],
            ),
            AIMessage(content=[{"type": "text", "text": json.dumps(bad_payload)}]),
        ]
        agent = AgenticLoopExtractor(
            _ScriptedToolChatModel(script=script, seen_prompts=[]),
            po_slice,
            search_service=svc,
            limits=AgenticLoopLimits(max_tool_steps=6, max_repairs=0),
            ontology_mode="lexical",
            graph_mode="lexical",
        )
        res = extract("Each bright petal opens.", po_slice.schema, agent)
        assert agent.last_report.abstained is True
        assert len(agent.last_report.diagnostics) >= 5
        assert not res.entities

        # Also check tool-free agent (search_service=None) & bad entities/relations shape
        no_tools_agent = AgenticLoopExtractor(
            _ScriptedToolChatModel(
                script=[AIMessage(content=json.dumps({"entities": "bad", "relations": []}))],
                seen_prompts=[],
            ),
            po_slice,
            search_service=None,
            limits=AgenticLoopLimits(max_tool_steps=0, max_repairs=0),
        )
        extract("Each bright petal opens.", po_slice.schema, no_tools_agent)
        assert no_tools_agent.last_report.abstained is True
        assert no_tools_agent.model_id == "_ScriptedToolChatModel"
        assert no_tools_agent.vocabulary_fingerprint is not None


def test_repair_loop_recovery_abstention_and_budget_guards(
    tmp_path: Path, po_slice: Ontology
) -> None:
    emb = HashEmbeddings(dimension=32)
    with KnowledgeBase.open(tmp_path / "ws", ontology=po_slice, embeddings=emb) as kb:
        kb.sync_ontology_index()
        svc = kb.search_service()
        # Tight 2-class seed slice (does NOT initially include onto:po_0009032 petal!)
        tight_slice = po_slice.slice(
            class_ids=["onto:po_0009013"], predicate_ids=["onto:develops_from"]
        )

        # 1. Repair loop: Attempt 1 fails with ungrounded quote + unexposed class + unexposed reuse ID;
        # Attempt 2 calls search_ontology to expose petal and fixes the verbatim quote -> RECOVERS!
        repair_script = [
            AIMessage(
                content=json.dumps(
                    {
                        "entities": [
                            {
                                "key": "e0",
                                "name": "petal",
                                "class_id": "onto:po_0009032",  # not yet exposed!
                                "evidence_quotes": ["nonexistent fabricated quote"],
                                "reuse": "entity:hallucinated_id",
                            }
                        ],
                        "relations": [],
                        "abstained": False,
                    }
                )
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "r1", "name": "search_ontology", "args": {"query": "petal", "top_k": 3}},
                ],
            ),
            AIMessage(
                content=json.dumps(
                    {
                        "entities": [
                            {
                                "key": "e0",
                                "name": "petal",
                                "class_id": "onto:po_0009032",
                                "evidence_quotes": ["bright petal"],
                            }
                        ],
                        "relations": [],
                        "abstained": False,
                    }
                )
            ),
        ]
        repair_model = _ScriptedToolChatModel(script=repair_script, seen_prompts=[])
        agent = AgenticLoopExtractor(
            repair_model,
            po_slice,
            search_service=svc,
            limits=AgenticLoopLimits(max_tool_steps=4, max_repairs=2),
            ontology_mode="lexical",
        ).with_vocabulary(tight_slice)

        res = extract("The bright petal opens at dawn.", po_slice.schema, agent)
        assert not agent.last_report.abstained
        assert agent.last_report.attempts == 2
        assert agent.last_report.repairs == 1
        assert len(res.entities) == 1 and res.entities[0].class_id == "onto:po_0009032"

        # 2. Exceeding max_repairs abstains cleanly with empty candidates
        bad_model = _ScriptedToolChatModel(
            script=[AIMessage(content="not valid json at all")], seen_prompts=[]
        )
        abstain_agent = AgenticLoopExtractor(
            bad_model,
            po_slice,
            search_service=svc,
            limits=AgenticLoopLimits(max_tool_steps=1, max_repairs=1),
            ontology_mode="lexical",
        )
        res_abs = extract("The bright petal opens at dawn.", po_slice.schema, abstain_agent)
        assert abstain_agent.last_report.abstained is True
        assert abstain_agent.last_report.repairs == 1
        assert not res_abs.entities and not res_abs.relations

        # 3. Explicit agent abstention + tool budget exhaustion
        budget_script = [
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "b1", "name": "search_ontology", "args": {"query": "petal"}},
                    {"id": "b2", "name": "search_ontology", "args": {"query": "sepal"}},
                ],
            ),
            AIMessage(
                content=json.dumps({"abstained": True, "rationale": "insufficient evidence"})
            ),
        ]
        budget_agent = AgenticLoopExtractor(
            _ScriptedToolChatModel(script=budget_script, seen_prompts=[]),
            po_slice,
            search_service=svc,
            limits=AgenticLoopLimits(max_tool_steps=1, max_repairs=0),
            ontology_mode="lexical",
        )
        res_explicit = extract("Unclear text.", po_slice.schema, budget_agent)
        assert budget_agent.last_report.abstained is True
        assert budget_agent.last_report.reason == "insufficient evidence"
        assert any(t["status"] == "budget_exhausted" for t in budget_agent.last_report.tool_trace)
        assert not res_explicit.entities

        # 4. Limits & schema guard checks
        with pytest.raises(ValueError, match="max_tool_steps"):
            AgenticLoopLimits(max_tool_steps=-1)
        with pytest.raises(ValueError, match="max_repairs"):
            AgenticLoopLimits(max_repairs=-1)
        with pytest.raises(ValueError, match="recursion_limit"):
            AgenticLoopLimits(recursion_limit=2)
        with pytest.raises(ValueError, match="max_entities"):
            AgenticLoopLimits(max_entities=0)
        other_onto = Ontology.from_dict({"entities": {"Leaf": {"definition": "Leaf."}}})
        with pytest.raises(ValueError, match="different authoritative"):
            agent.with_vocabulary(other_onto.full_slice())


def test_with_vocabulary_propagates_report_and_backfills_link_suggestions(
    tmp_path: Path, po_slice: Ontology
) -> None:
    emb = HashEmbeddings(dimension=32)
    t1 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    with KnowledgeBase.open(tmp_path / "ws", ontology=po_slice, embeddings=emb) as kb:
        kb.sync_ontology_index()

        def _parse_catalog(_src: str, enricher: Enricher) -> None:
            for k, nm, cid in (
                ("m1", "Arabidopsis floral meristem", "onto:po_0000229"),
                ("m2", "Shoot apical meristem", "onto:po_0020148"),
            ):
                enricher.entity(
                    po_slice.tbox.id_to_native_label[cid],
                    key=k,
                    evidence=f"cat:{k}",
                    metadata={"name": nm, "ontology_class": cid},
                )

        kb.ingest(
            "catalog",
            parser=_parse_catalog,
            source_instance="cat:ref",
            revision_id="rev1",
            observed_at=t1,
        )
        kb.sync_index()
        svc = kb.search_service()
        cat_ents = kb.retrieve("meristem", mode="lexical", top_k=5, hops=0).entities
        ids_by_name = {e.name: e.id for e in cat_ents}
        fmer_id = ids_by_name["Arabidopsis floral meristem"]
        sam_id = ids_by_name["Shoot apical meristem"]

        script = [
            AIMessage(
                content="",
                tool_calls=[{"id": "c1", "name": "search_graph", "args": {"query": "meristem"}}],
            ),
            AIMessage(
                content=json.dumps(
                    {
                        "entities": [
                            {
                                "key": "e0",
                                "name": "Arabidopsis floral meristem",
                                "class_id": "onto:po_0000229",
                                "evidence_quotes": ["Arabidopsis floral meristem"],
                                "reuse": fmer_id,
                            },
                            {
                                "key": "e1",
                                "name": "meristem",
                                "class_id": "onto:po_0009013",
                                "evidence_quotes": ["labeled meristem"],
                            },
                        ],
                        "relations": [],
                        "link_suggestions": [
                            {
                                "mention_key": "e1",
                                "status": "ambiguous",
                                "candidates": [
                                    {"entity_id": fmer_id, "name": "Arabidopsis floral meristem"},
                                    {"entity_id": sam_id, "name": "Shoot apical meristem"},
                                ],
                            },
                            {
                                "mention_key": "e0",
                                "status": "candidate",
                                "candidates": [
                                    {"entity_id": fmer_id, "name": "Arabidopsis floral meristem"}
                                ],
                            },
                        ],
                        "abstained": False,
                    }
                )
            ),
        ]
        parent_agent = AgenticLoopExtractor(
            _ScriptedToolChatModel(script=script, seen_prompts=[]),
            po_slice,
            search_service=svc,
            limits=AgenticLoopLimits(max_tool_steps=4, max_repairs=1),
            ontology_mode="lexical",
            graph_mode="lexical",
        )
        seed_slice = po_slice.slice(
            class_ids=["onto:po_0000229", "onto:po_0009013"], predicate_ids=["onto:develops_from"]
        )
        # Running via extract(..., vocabulary_slice=...) invokes parent_agent.with_vocabulary()
        extract(
            "The Arabidopsis floral meristem differs from a sample labeled meristem.",
            po_slice.schema,
            parent_agent,
            vocabulary_slice=seed_slice,
        )
        # Parent report MUST be populated (not left empty on child view!)
        assert parent_agent.last_report.attempts == 1
        assert parent_agent.last_report.tool_steps == 1
        assert parent_agent.last_report.prompt_chars > 0
        # Link suggestions MUST backfill mention_name & mention_class and deduplicate e0!
        by_key = {s.mention_key: s for s in parent_agent.last_report.link_suggestions}
        assert len(parent_agent.last_report.link_suggestions) == 2
        assert by_key["e1"].mention_name == "meristem"
        assert by_key["e1"].mention_class == "onto:po_0009013"
        assert by_key["e1"].status == "ambiguous"
        assert by_key["e0"].mention_name == "Arabidopsis floral meristem"
        assert by_key["e0"].mention_class == "onto:po_0000229"
        assert len(by_key["e0"].candidates) == 1
