# Documentation

## Build a graph

Start with [Ada’s staff note](../examples/onto_kg/notebooks/00_quickstart.ipynb): **Who employs Ada, and which line says so?** The [notebook paths](../examples/onto_kg/README.md) explain each step with independent examples.

1. **Define what belongs in the graph.** Import `KnowledgeBase`, `Ontology` and `Pipeline` from `synirmos`. Start with `Ontology.structural()` for repository structure or `Ontology.from_dict(...)` for domain classes, predicates and allowed endpoints.
2. **Capture and describe the source.** Use `kb.ingest_text(...)` for text or `kb.ingest(..., parser=...)` for [custom enrichment](../examples/onto_kg/notebooks/custom_parser.ipynb) and [multi-language repositories](../examples/onto_kg/multilang_repository.py).
3. **Optionally extract from passages.** Supply `Pipeline(extractor=...)` for ontology-guided proposals. Both deterministic and model-derived local records are readable in the local workspace without staging or approval. A correct quote can still support a mistaken interpretation.
4. **Ask a question.** Use `kb.cypher(...)` or `kb.retrieve(..., mode="graph")` against the embedded graph. With the `rag` extra, run `kb.sync_index()` before lexical, vector or hybrid retrieval. See [read paths](SEARCH_PATHS.md) for tradeoffs.

For opt-in staged KG proposals, versioned ontology induction/activation, reversible entity merges, or bounded point/epistemic reasoning over `KnowledgeBase`, see the [staged lifecycle example](../examples/onto_kg/simplified_lifecycle.py) and [migration guide](MIGRATION.md).

## Maintain a graph

| What changed? | Action | What stays stable? |
| --- | --- | --- |
| A source was corrected | [Revise or withdraw a support](RESOLUTION.md#reviewed-support-revisions) | Other sources for the same statement and earlier snapshots |
| Two records denote one person | [Compare identity signals and apply a reversible decision](../examples/onto_kg/notebooks/10_reviewed_identity.ipynb) | The original mentions and asserted relationships |
| A type or predicate is missing | [Review vocabulary additions](ONTOLOGY_INDUCTION.md), publish a release and reprocess affected inputs explicitly | Old releases and their interpretation |
| Search should follow different links | [Change retrieval policy](../examples/onto_kg/notebooks/05_dynamic_retrieval.ipynb) and build a matching index for indexed queries | The source facts and historical queries |
| Later evidence changes an earlier answer | [Compare information horizons](CONTEXT_READERS.md) at the same valid time | The date being asked about |

Run `uv run --locked pytest -qs tests/test_temporal_story.py` to follow one belief through denial, conflicting evidence, withdrawal and replay on disk.

## Technical guides

| Area | Guides |
| --- | --- |
| Neutral contracts | [Documents/identity/time](DOCUMENT_CONTRACTS.md), [graph/scope/context/budgets](GRAPH_CONTEXT_CONTRACTS.md), [extraction/evidence/assertions](EXTRACTION_CONTRACTS.md) |
| Capture and storage | [Text pipeline](TEXT_PIPELINE.md), [storage/profiles/migration](STORAGE_PROFILES.md), [scoped readers](CONTEXT_READERS.md) |
| Ontology and lexical graph | [Compilation](ONTOLOGY_COMPILATION.md), [exact persistence](ONTOLOGY_PERSISTENCE.md), [reviewed induction](ONTOLOGY_INDUCTION.md), [embeddings/search](LEXICAL_EMBEDDINGS.md) |
| Proposals to facts | [Extraction boundary & logging](EXTRACTION_BOUNDARY.md), [GLiNER backend](EXTRACTION_GLINER.md), [validation/staging](GUIDED_EXTRACTION.md), [entity linking, resolution & publication](RESOLUTION.md) |
| Runtime and answers | [Run composition/recovery](RUNTIME_COMPOSITION.md), [retrieval/citations](RETRIEVAL.md), [cross-chunk synthesis](CROSS_CHUNK_SYNTHESIS.md), [synthetic integration](INTEGRATION_GATE.md), [final demo](FINAL_DEMO.md) |
| Local workspace, structural graph & migration | [Migration & governance boundaries](MIGRATION.md), [Structural graph, multi-language parsing & `Pipeline`](STRUCTURAL_GRAPH.md), [Progress reporting](PROGRESS_REPORTING.md), [Direct `Ontology` API](ONTOLOGY_API.md) |
| Model providers and search | [LLMProviderFactory (OpenAI/Ollama) and LanceDB hybrid retrieval](LLM_HYBRID_RAG.md) · [Docling PDF/document integration](../src/synirmos/integrations/docling/README.md) |
| Large ontologies and agentic extraction | [Numbered architecture diagram and Plant Ontology walkthrough](LARGESCALE_ONTOKG_ARCHITECTURE.html) |
| Interactive ontology and graph lifecycle | [KG Onto Studio Full](../apps/kg-onto-studio-full/README.md), [KG Studio](../apps/kg-studio/README.md) |
| Backend and release | [S9 release evidence](S9_RELEASE_EVIDENCE.md), [GestaltDB capabilities/measurements](GESTALTDB_SCALE_REVIEW.md), [read costs and profiling](READ_PATH_PERFORMANCE.md), [PyPI publishing](PUBLISHING.md) |

[Project specification](../PROJECT_SPEC.md) · [Release notes](../CHANGELOG.md) · [Epic trackers](epics/README.md)
