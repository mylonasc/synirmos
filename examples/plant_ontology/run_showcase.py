"""End-to-end Plant Ontology showcase combining L1-L6 capabilities.

Demonstrates the full large-scale ontology + KG lifecycle:
1. Ingest Plant Ontology (``po.obo``: 1,659 active classes when cached, or the
   176-class CI fixture in ``--offline`` mode) and build ``OntologyHybridIndex``
   (reusing it with 0 embed calls on reopen).
2. Ingest Wikipedia plant anatomy articles using deterministic structural
   sections + ``HybridOntologySelector`` + weight-sharing sliced GLiNER-Relex.
3. Incrementally ingest PMC papers using the bounded 4-node LangChain/LangGraph
   ``AgenticLoopExtractor`` over unified TBox+ABox ``KnowledgeSearchService``
   (ontology mapping + cross-paper entity disambiguation + delta ``sync_index``).
4. Query the resulting graph via subclass-aware reasoning retrieval, unified
   ``search_context()``, and native Cypher with exact citations.

Usage:
    python examples/plant_ontology/run_showcase.py --offline
    python examples/plant_ontology/run_showcase.py --live
"""

from __future__ import annotations

import argparse
import json
import re
import tempfile
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Any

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
from synirmos.parsing.enrichment import Enricher
from synirmos.processing.ontology.obo import OntologyReadLimits
from synirmos.sources.text_document import capture_text

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "plant_ontology"
CACHE_DIR = REPO_ROOT / "examples" / "plant_ontology" / ".cache"


@dataclass(frozen=True)
class ShowcaseReport:
    mode: str
    ontology_file: str
    active_classes: int
    tbox_relations: int
    ontology_index_ms: float
    ontology_reopen_reused: bool
    wiki_passages: int
    wiki_entities: int
    gliner_loads: int
    pmc_entities: int
    pmc_relations: int
    agentic_prompt_chars: int
    agentic_tool_steps: int
    agentic_link_suggestions: int
    delta_sync_mode: str
    delta_sync_scanned_rows: int
    unified_search_embeds: int
    subclass_retrieval_entities: int
    cypher_floral_hits: int
    total_elapsed_ms: float


class _OfflineRelexModel:
    """Deterministic window-capped GLiNER-Relex mock for offline CI verification."""

    def inference(self, texts, *, labels, relations, **_kw):
        text = texts[0]
        label_tokens = sum(len(lbl.split()) + 8 for lbl in labels)
        if len(text.split()) + label_tokens > 1024:
            return [[]], [[]]
        found, used = [], []
        for lbl in sorted(labels.keys(), key=lambda s: (-len(s), s)):
            if len(lbl) < 3:
                continue
            for m in re.finditer(rf"\b{re.escape(lbl)}s?\b", text, re.I):
                lo, hi = m.start(), m.end()
                if any(not (hi <= u0 or lo >= u1) for u0, u1 in used):
                    continue
                used.append((lo, hi))
                found.append(
                    {"label": lbl, "start": lo, "end": hi, "text": text[lo:hi], "score": 0.9}
                )
        found.sort(key=lambda x: x["start"])
        rels_out = []
        rel_map = {r.casefold(): r for r in relations}
        for i, head in enumerate(found):
            for tail in found[i + 1 : i + 3]:
                between = text[head["end"] : tail["start"]].casefold()
                if "." in between or len(between) > 100:
                    continue
                if "develops from" in between and "develops from" in rel_map:
                    rels_out.append(
                        {
                            "relation": rel_map["develops from"],
                            "head": head,
                            "tail": tail,
                            "score": 0.88,
                        }
                    )
                elif (
                    any(c in between for c in ("part of", "inside", "in the"))
                    and "part of" in rel_map
                ):
                    rels_out.append(
                        {"relation": rel_map["part of"], "head": head, "tail": tail, "score": 0.85}
                    )
        return [found], [rels_out]


class _ScriptedPlantAgentModel(BaseChatModel):
    """Deterministic offline LangChain chat model demonstrating tool-assisted mapping & linking."""

    script: list[Any]
    cursor: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-plant-agent"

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
        del messages, stop, run_manager, kwargs
        idx = min(self.cursor, len(self.script) - 1)
        self.cursor += 1
        return ChatResult(generations=[ChatGeneration(message=self.script[idx])])


def _parse_single_passage(doc, enr: Enricher, *, doc_key: str, title: str) -> None:
    doc_id = enr.entity(
        "Document", key=doc_key, evidence=f"doc:{doc_key}", metadata={"title": title}
    )
    span = SourceSpan(
        revision_id=doc.revision.revision_id,
        content=doc.revision.content,
        start=0,
        end=len(doc.data),
    )
    enr.passage(span, owner=doc_id, metadata={"title": title})


def run_showcase(*, offline: bool = True, workspace_dir: Path | None = None) -> ShowcaseReport:
    """Execute the full Plant Ontology showcase and return structured metrics."""
    started = perf_counter()
    live_obo = CACHE_DIR / "ontology" / "po.obo"
    obo_path = (FIXTURE_DIR / "po_slice.obo") if (offline or not live_obo.is_file()) else live_obo
    po = Ontology.load(obo_path, limits=OntologyReadLimits.large())
    tbox_rel_count = sum(len(v) for v in po.tbox.relations_out.values())

    excerpts = json.loads((FIXTURE_DIR / "excerpts.json").read_text(encoding="utf-8"))["excerpts"]
    wiki_excerpts = [ex for ex in excerpts if str(ex["source"]).startswith("wiki:")][:3]

    with tempfile.TemporaryDirectory() as tmp:
        ws = workspace_dir if workspace_dir is not None else (Path(tmp) / "plant_kb")
        emb = HashEmbeddings(dimension=64)
        base_time = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

        with KnowledgeBase.open(ws, ontology=po, embeddings=emb) as kb:
            # Stage 1: Sync standalone OntologyHybridIndex (+ verify 0-embed reopen)
            rep1 = kb.sync_ontology_index()
            rep2 = kb.sync_ontology_index()
            svc = kb.search_service()

            # Stage 2: Wikipedia ingestion via HybridOntologySelector + weight-sharing GLiNER-Relex
            gliner_loads = [0]

            def _loader(*_a, **_kw):
                gliner_loads[0] += 1
                return _OfflineRelexModel()

            base_relex = GlinerRelexExtractor(
                po.schema,
                device="cpu",
                loader=_loader,
                **po.vocabulary.extractor_options(),
                threshold=0.5,
            )
            selector = HybridOntologySelector(svc, max_classes=20, max_predicates=8, mode="lexical")
            wiki_pipe = Pipeline(extractor=base_relex, ontology_selector=selector)

            wiki_entities = 0
            for idx, ex in enumerate(wiki_excerpts):
                t_doc = base_time + timedelta(minutes=idx)
                cap = capture_text(
                    ex["text"],
                    document=TextDocument(
                        key=SourceKey(
                            source_instance=f"wiki:{ex['excerpt_id']}", native_key=ex["excerpt_id"]
                        )
                    ),
                    timing=RevisionTiming(
                        valid=ValidInterval(start=t_doc), observed_at=t_doc, info_horizon=t_doc
                    ),
                )
                r = kb.ingest(
                    cap,
                    parser=lambda d, e, k=ex["excerpt_id"], ti=ex["title"]: _parse_single_passage(
                        d, e, doc_key=k, title=ti
                    ),
                    pipeline=wiki_pipe,
                    metadata={"project": "plant-anatomy", "source_kind": "wikipedia"},
                    limits=WriteLimits(max_records=1024),
                )
                wiki_entities += r.entities
            kb.sync_index()

            # Seed one canonical floral meristem from an earlier Arabidopsis study so Stage 3
            # demonstrates cross-paper entity disambiguation!
            t_seed = base_time + timedelta(hours=1)
            tbox = po.tbox

            def _seed_study(_s: str, enr: Enricher) -> None:
                enr.entity(
                    tbox.id_to_native_label["onto:po_0000229"],
                    key="ent:arabidopsis_floral_meristem",
                    evidence="pmc:seed:fm",
                    metadata={
                        "name": "Arabidopsis floral meristem",
                        "ontology_class": "onto:po_0000229",
                    },
                )

            kb.ingest(
                "seed-floral",
                parser=_seed_study,
                source_instance="pmc:PMC11062442",
                revision_id="rev:PMC11062442:seed",
                observed_at=t_seed,
                metadata={"project": "plant-anatomy", "source_kind": "pmc"},
                limits=WriteLimits(max_records=1024),
            )
            kb.sync_index()
            fm_hits = svc.search_graph("Arabidopsis floral meristem", mode="lexical", top_k=5)
            fm_id = next(e.id for e in fm_hits.entities if "meristem" in e.name.lower())

            # Stage 3: Incremental PMC ingestion via 4-node LangChain AgenticLoopExtractor
            pmc_text = (
                "In Arabidopsis thaliana, each petal develops from the Arabidopsis floral meristem, "
                "and each sepal develops from the Arabidopsis floral meristem inside the flower."
            )
            script = [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "s1",
                            "name": "search_ontology",
                            "args": {"query": "petal", "top_k": 5},
                        },
                        {
                            "id": "s2",
                            "name": "search_ontology",
                            "args": {"query": "sepal", "top_k": 5},
                        },
                        {
                            "id": "s3",
                            "name": "get_ontology_term",
                            "args": {"identifier": "PO:0000229"},
                        },
                        {
                            "id": "s4",
                            "name": "search_graph",
                            "args": {"query": "Arabidopsis floral meristem", "top_k": 5},
                        },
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
                                    "name": "sepal",
                                    "class_id": "PO:0009031",
                                    "evidence_quotes": ["sepal"],
                                },
                                {
                                    "key": "e2",
                                    "name": "Arabidopsis floral meristem",
                                    "class_id": "PO:0000229",
                                    "evidence_quotes": ["Arabidopsis floral meristem"],
                                    "reuse": fm_id,
                                },
                            ],
                            "relations": [
                                {
                                    "key": "r0",
                                    "source": "e0",
                                    "target": "e2",
                                    "predicate_id": "develops_from",
                                    "evidence_quotes": [
                                        "each petal develops from the Arabidopsis floral meristem"
                                    ],
                                },
                                {
                                    "key": "r1",
                                    "source": "e1",
                                    "target": "e2",
                                    "predicate_id": "develops_from",
                                    "evidence_quotes": [
                                        "each sepal develops from the Arabidopsis floral meristem"
                                    ],
                                },
                            ],
                            "abstained": False,
                        }
                    )
                ),
            ]
            agent = AgenticLoopExtractor(
                _ScriptedPlantAgentModel(script=script),
                po,
                search_service=svc,
                ontology_selector=HybridOntologySelector(
                    svc, max_classes=12, max_predicates=6, mode="lexical"
                ),
                limits=AgenticLoopLimits(max_tool_steps=8, max_repairs=2),
                ontology_mode="lexical",
                graph_mode="lexical",
            )
            t_pmc = base_time + timedelta(hours=2)
            cap_pmc = capture_text(
                pmc_text,
                document=TextDocument(
                    key=SourceKey(source_instance="pmc:PMC3583023", native_key="pmc3583023_floral")
                ),
                timing=RevisionTiming(
                    valid=ValidInterval(start=t_pmc), observed_at=t_pmc, info_horizon=t_pmc
                ),
            )
            pmc_rep = kb.ingest(
                cap_pmc,
                parser=lambda d, e: _parse_single_passage(
                    d, e, doc_key="pmc3583023_floral", title="Cooper et al. Floral Development"
                ),
                pipeline=Pipeline(extractor=agent),
                metadata={"project": "plant-anatomy", "source_kind": "pmc"},
                limits=WriteLimits(max_records=1024),
            )
            kb.sync_index()
            delta_rep = kb.last_sync
            assert delta_rep is not None

            # Stage 4: Subclass-aware reasoning retrieval + unified search + native Cypher
            unified = svc.search_context(
                "petal develops from floral meristem",
                mode="hybrid",
                top_k_ontology=5,
                top_k_graph=5,
                hops=1,
            )
            sub_ctx = kb.retrieve(
                "petal sepal",
                mode="hybrid",
                entity_types=["onto:po_0009008"],  # plant organ -> expands to petal, sepal, etc.
                include_subclasses=True,
                reasoning=True,
                top_k=10,
                hops=1,
            )
            cypher_rows = list(
                kb.cypher(
                    "MATCH (a)-[r:DEVELOPS_FROM]->(b) RETURN a.name AS structure, b.name AS source"
                )
            )

            return ShowcaseReport(
                mode="offline" if offline else "live-cache",
                ontology_file=obo_path.name,
                active_classes=len(po.tbox.active_classes),
                tbox_relations=tbox_rel_count,
                ontology_index_ms=round(rep1.elapsed_ms, 2),
                ontology_reopen_reused=rep2.reused,
                wiki_passages=len(wiki_excerpts),
                wiki_entities=wiki_entities,
                gliner_loads=gliner_loads[0],
                pmc_entities=pmc_rep.entities,
                pmc_relations=pmc_rep.relationships,
                agentic_prompt_chars=agent.last_report.prompt_chars,
                agentic_tool_steps=agent.last_report.tool_steps,
                agentic_link_suggestions=len(agent.last_report.link_suggestions),
                delta_sync_mode=delta_rep.mode,
                delta_sync_scanned_rows=delta_rep.scanned_rows,
                unified_search_embeds=unified.query_embedding_calls,
                subclass_retrieval_entities=len(sub_ctx.entities),
                cypher_floral_hits=len(cypher_rows),
                total_elapsed_ms=round((perf_counter() - started) * 1000.0, 2),
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Synirmos Plant Ontology showcase.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true", help="Use offline CI fixtures (default)")
    group.add_argument("--live", action="store_true", help="Use full cached Planteome po.obo")
    args = parser.parse_args()
    report = run_showcase(offline=not args.live)
    print(json.dumps(asdict(report), indent=2))


if __name__ == "__main__":
    main()
