# Build and maintain a knowledge graph

Start with **[Build a graph from one sentence](notebooks/00_quickstart.ipynb)**. Follow Ada from a staff note to a `works_for` link, then check its citation. Each notebook builds its own data. Choose a path by task; the filenames are stable identifiers, not prerequisites.

Run `uv run --with jupyter jupyter lab examples/onto_kg/notebooks/` from the checkout. Choose **Run All** in a fresh kernel. The examples use temporary stores and local fixtures. Add `--extra rag` for indexed search. The GLiNER notebook downloads a real checkpoint when its optional dependency is installed.

## Build from a source

Start with the ordinary `KnowledgeBase` workflow (zero write policies, review journals, or release exports):

- [Quickstart notebook](notebooks/00_quickstart.ipynb) — sentence to `KnowledgeBase`, Cypher, replacement, and optional hybrid search.
- [Bring your own parser](notebooks/custom_parser.ipynb) — pure `parse_enriched` joint parser preserving UTF-8/CRLF spans into `KnowledgeBase.ingest`.
- [Backend scaling showcase](notebooks/14_backend_scaling.ipynb) — stage logging, 50 MiB binary PDF capture & page-batched Docling ingestion, resumable async checkpoints with concurrent reads, adaptive ANN index sync & retired index pruning, scoped/paginated `kb.subgraph()`, and balanced high-hub retrieval budgets.
- [Large-scale Plant Ontology showcase](notebooks/15_plant_ontology_end_to_end.ipynb) — streaming OBO 1.4 ingestion, standalone `OntologyHybridIndex`, `HybridOntologySelector` + sliced GLiNER-Relex, bounded LangGraph `AgenticLoopExtractor` over unified TBox+ABox `KnowledgeSearchService`, delta `sync_index()`, and scale benchmarks.
- [Migrated S0 reference workloads](s0_migrated.py) — repository merge + AST + Markdown, Apollo/Hermes filtered reasoning, and growing S6+S7 lifecycle (`uv run --extra rag python -m examples.onto_kg.s0_migrated`).
- [Multi-language repository](multilang_repository.py) · [Agent context](agent_context.py) · [Filtered reasoning](filtered_reasoning.py) · [Context-assisted ingestion](context_ingestion.py) · [Incremental sync](incremental_sync.py).
- [Repository intelligence on `tf_gnns`](REPO_DEMO.md) — search a pinned code-and-docs snapshot, follow Sphinx directives to implementation files, and open cited Git lines.
- Frozen S0 baseline comparison: `uv run python -m examples.onto_kg.reference_workloads` ([S0 baselines](../../docs/S0_REFERENCE_WORKLOADS.md)).
- Opt-in staged lifecycle example (`KnowledgeBase` + `kb.staging(...)` + `kb.publish_ontology(...)` + `kb.read_view(...)` + `kb.reasoning(...)`): [simplified_lifecycle.py](simplified_lifecycle.py). See [docs/MIGRATION.md](../../docs/MIGRATION.md).

- How do I emit tables, layout and text during parsing? [Joint parser](joint_parser.py) with a synthetic PDF decoder and native item locators.
- How do I emit deterministic file relationships? [Build a bounded enrichment](custom_enrichment.py) without opening a database.
- Which types and relationships belong in the graph? [Define a vocabulary](notebooks/00_ontology_registry.ipynb)
- What could a reader see before the vocabulary changed? [Publish and reopen a vocabulary](notebooks/01_ontology_in_graph.ipynb)
- Which proposals are safe to present for review? [From text to a candidate link](notebooks/03_guided_extraction.ipynb)
- When should two mentions share an identity? [Decide which mentions belong together](notebooks/04_resolution.ipynb)
- What changes when a relationship stops providing context? [Follow the links the ontology selects](notebooks/05_dynamic_retrieval.ipynb)
- Can I reproduce an answer after changing the graph? [Trace a public document through the graph](notebooks/06_final_demo.ipynb)

## Change the extractor

- How does a tool-using extractor fit into publication? [Extract a link with a chat model](notebooks/07_jere_to_kg.ipynb)
- Can I propose links without a chat service? [Extract with a local GLiNER model](notebooks/08_gliner_extractor.ipynb)
- How do GLiNER2.5, GLiNER-Relex, and LLM JERE compare on multi-chapter extraction? [Multi-chunk extraction strategy benchmark](extraction_benchmark/README.md)
- How can a second passage refer to someone already mentioned? [Reuse an entity in the next passage](notebooks/13_discourse_context.ipynb)

## Search and reason

- Did the search consider every passage? [Rank passages with a limited search budget](notebooks/02_lexical_embeddings.ipynb)
- Can I follow an employment link backwards? [Distinguish stated and inferred links](notebooks/11_inferred_retrieval.ipynb)

## Maintain the graph

- What if the schema cannot express a date? [Extend the vocabulary from a passage](notebooks/09_ontology_induction.ipynb)
- Do matching identifiers prove two records are the same? [Join and separate stored identities](notebooks/10_reviewed_identity.ipynb)
- What if neither passage supports a claim alone? [Combine evidence from two passages](notebooks/12_reviewed_synthesis.ipynb)

## Inspect the underlying interfaces

- Can identical words have different citations? [Capture and split text](notebooks/D2_text_sources.ipynb)
- What makes a document or a claim the same across runs? [Understand identity, time and access](notebooks/D0_contracts.ipynb)
- Can document and repository records use one writer? [Write different record types together](notebooks/D1_graph_profiles.ipynb)
- Which records can a reader see? [Select context for a question](notebooks/D3_context_providers.ipynb)
- Can the same proposer read standalone and repository text? [Adapt an extractor to different sources](notebooks/D4_extraction_profiles.ipynb)
- How do I combine documents and repository text? [Process a source one page at a time](notebooks/D5_standalone_and_composed.ipynb)
- Does replay change what readers can see? [Check a complete run](notebooks/D6_integration.ipynb)

## Wikipedia document to hybrid search

Run [`document_hybrid_search.py`](document_hybrid_search.py) from the repository
root:

```bash
ollama list
uv run --extra rag --extra ollama --extra gliner python examples/onto_kg/document_hybrid_search.py
```

It ingests a [pinned Wikipedia excerpt](assets/README.md), chunks it into
paragraphs, proposes entities and relations with a local GLiNER2.5 checkpoint
over a broad RAG schema (techniques, language models, data sources,
organizations, chatbot applications, concepts, and five predicates) compiled
from a versioned `OntologyRegistry` release, and publishes the
reviewed proposals to a temporary GestaltDB graph. It then builds a LanceDB-backed hybrid
index with real Ollama embeddings and BM25, searches chunks, entities, and
relations, and verifies the relation's evidence byte span. `record_type`
filters can select entities, relations, or both before ranking.

Open `rag-neighborhood.html` in a browser to compare the full approved graph
with the selection graph: the relation hit, its endpoints, and their immediate
neighbors (including the source chunk). Both interactive views are in the same
standalone HTML and use the same approved snapshot as the search. Use
`--graph-output PATH` to change the output location.

The demo needs a running Ollama server and defaults to the installed
`qwen3-embedding:latest` model at `http://127.0.0.1:11434`, using CPU and
512 dimensions. If missing, run `ollama pull qwen3-embedding`. Use `--model`,
`--base-url`, and `--dimension` to select another installed embedding model.
There is no fallback to fake embeddings.

Extraction defaults to the local GLiNER2.5 small checkpoint
(`fastino/gliner2.5-small-v1` on CPU; needs the `gliner` extra, and the first
run downloads weights from Hugging Face). The vocabulary is a versioned
registry release (`demo:rag-schema-v3`): registry names double as the natural
GLiNER labels and registry class and property definitions guide the model, so
a richer schema means releasing an updated ontology. The separate [induction
notebook](notebooks/09_ontology_induction.ipynb) demonstrates reviewed vocabulary
additions. Tune extraction with `--gliner-model`,
`--gliner-threshold`, and `--gliner-device`, or pass `--extractor rule` for
the original narrow lead-pattern smoke, which needs no torch. `--chunk-characters`
(paragraph-aligned at 800 by default) applies to both paths.

See [the documentation index](../../docs/README.md) for contracts, limitations
and migration guides. The JERE and final-demo walkthroughs need no API keys and
write only to a temporary local graph. Their final cells display the approved,
pinned read inline in Jupyter; both also show how to export HTML or SVG. The
viewer only receives materialized approved nodes and edges — it never queries the
store and never shows staged, unapproved candidates.

## Running

Notebooks assume the `synirmos` package is installed (this repo, editable)
and only use the standard library plus the library itself unless the
notebook header says otherwise. Run them from the repository root (or from
`examples/onto_kg/notebooks/`). With Jupyter available:

```bash
uv run --with jupyter jupyter lab examples/onto_kg/notebooks/
```

Every notebook is also executable as a plain script: concatenate its code
cells in order and run with `uv run python` from the repository root.

The automated offline path requires no Jupyter extra and runs existing notebook
code cells in order in fresh processes, including in the full quality gate:

```bash
uv run pytest examples/onto_kg/tests -q
```
