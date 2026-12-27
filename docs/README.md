# Documentation

## Build a graph

Start with [Ada’s staff note](../examples/onto_kg/notebooks/00_quickstart.ipynb): **Who employs Ada, and which line says so?** The [notebook paths](../examples/onto_kg/README.md) explain each step with independent examples.

1. **Decide what to store.** For searchable passages use [`ingest_document` or `ingest_text`](../examples/onto_kg/simplified_lifecycle.py) via `from synirmos import Synirmos, TrustedAccess`. Both default to proposed visibility and do not extract domain facts. For relationships, define a [versioned ontology](ONTOLOGY_COMPILATION.md) with classes, predicates and allowed endpoints.
2. **Describe the input.** Capture once. Use [plain text or Markdown](TEXT_PIPELINE.md), or [implement `DocumentParser`](../examples/onto_kg/notebooks/custom_parser.ipynb) and inject `parser=`/`chunker=` directly into `ingest_document`. Sections describe structure; chunks set the passages a model or search index sees. Both refer to original bytes.
3. **Populate the graph.** Map trusted structured records directly with `kg.publish_records(...)` or a [writer and policy](STORAGE_PROFILES.md). For prose, open a reusable `kg.publisher(...)` (or call lower-level [validation](GUIDED_EXTRACTION.md), [pipeline entity linking](RESOLUTION.md#pipeline-entity-linking), and [publication](RESOLUTION.md) directly), inspect proposed entities, relations, and cross-document links against the source, and publish with an explicit `ReviewDecision`. A correct quote can still support a mistaken interpretation.
4. **Ask a question.** [Choose a read path](SEARCH_PATHS.md). For a small graph, `retrieve` scans the authorized context. For repeated searches, build a generation once per approved snapshot using any configured [LLM provider](LLM_HYBRID_RAG.md) and use `retrieve_indexed` for selected records and citations. [Measure read costs](READ_PATH_PERFORMANCE.md) before choosing limits. Set `SYNIRMOS_LOG_LEVEL=DEBUG` (or `INFO`) for stage-contextualized backend logs.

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
| Local workspace, structural graph & migration | [Migration & governance boundaries](MIGRATION.md), [Structural graph, multi-language parsing & `Pipeline`](STRUCTURAL_GRAPH.md), [Direct `Ontology` API](ONTOLOGY_API.md) |
| Model providers and search | [LLMProviderFactory (OpenAI/Ollama) and LanceDB hybrid retrieval](LLM_HYBRID_RAG.md) · [Docling PDF/document integration](../src/synirmos/integrations/docling/README.md) |
| Large ontologies and agentic extraction | [Numbered architecture diagram and Plant Ontology walkthrough](LARGESCALE_ONTOKG_ARCHITECTURE.html) |
| Interactive ontology and graph lifecycle | [KG Onto Studio Full](../apps/kg-onto-studio-full/README.md), [KG Studio](../apps/kg-studio/README.md) |
| Backend and release | [S9 release evidence](S9_RELEASE_EVIDENCE.md), [GestaltDB capabilities/measurements](GESTALTDB_SCALE_REVIEW.md), [read costs and profiling](READ_PATH_PERFORMANCE.md), [PyPI publishing](PUBLISHING.md) |

[Project specification](../PROJECT_SPEC.md) · [Release notes](../CHANGELOG.md) · [Epic trackers](epics/README.md)
