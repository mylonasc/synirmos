# ONTO-KG worked example: ontology-driven KG over documents

Offline consumer-style examples of the [ONTO-KG feature](../../docs/epics/EPIC_ONTO_KG.md)
and its [source-neutral seams](../../docs/epics/EPIC_DECOUPLING.md).
Notebooks use disposable stores, synthetic inputs or the pinned CC0 corpus;
fake proposals/hash embeddings are not real-model quality evidence.

| Notebook | Slice | Content |
| --- | --- | --- |
| [`00_quickstart.ipynb`](notebooks/00_quickstart.ipynb) | Start here | From one sentence to a reviewed, cited graph claim, with an optional `rag` section for ranked passage search and indexed citations (#4/#7) |
| `00_ontology_registry.ipynb` | 0 (#2) | Metamodel, registry evolution, validation, releases |
| `01_ontology_in_graph.ipynb` | 1 (#3) | Persisting the ontology in GestaltDB, schema compiler |
| `02_lexical_embeddings.ipynb` | 2 (#4) | Chunk layer and bounded exact-search reference; vectors stay out of the graph |
| `03_guided_extraction.ipynb` | 3 (#5) | Schema-guided fake proposals, validation, staging and review |
| `04_resolution.ipynb` | 4 (#6) | Entity resolution + idempotent writer |
| `05_dynamic_retrieval.ipynb` | 5 (#7) | Data-driven retrieval demo |
| `06_final_demo.ipynb` | 6 (#8) | Staged CC0 walkthrough: capture, ontology, chunks, review, publication, cited answers, three GestaltDB views (facts, supporting layer, reviewed identity merge), old-pin replay and policy flip |
| [`07_jere_to_kg.ipynb`](notebooks/07_jere_to_kg.ipynb) | JERE (#9) | Propose and review a fact, then inspect the published graph and source quote in GestaltDB’s interactive viewer |
| [`08_gliner_extractor.ipynb`](notebooks/08_gliner_extractor.ipynb) | Extractor port | Runs the real 74M GLiNER2.5 checkpoint on CPU through the same propose/validate seam (needs the optional `gliner` extra; without it the cells print install guidance rather than fake output) |
| [`09_ontology_induction.ipynb`](notebooks/09_ontology_induction.ipynb) | Ontology induction (#46) | Grounds new terms in source quotes, reviews and publishes a new release, then compares extraction under the old and new pins (scripted models, real temporary store) |
| `10_reviewed_identity.ipynb` | T3 (#85) | Declared identity signals, candidate-only `resolve_identity`, reviewed reversible `ReviewedSameAs` joins |
| `11_inferred_retrieval.ipynb` | T5 (#84/#87) | Opt-in declared-step traversal: labeled `derived` edges citing observed bases, plus native point-reasoning conformance |
| `12_reviewed_synthesis.ipynb` | T5 (#87) | Reviewed cross-chunk synthesis: per-span byte proofs across revisions, scope/horizon guards, reversible retraction |
| `13_discourse_context.ipynb` | T5 (#87) | Bounded rolling discourse window feeding a windowed JERE proposal: capture/horizon binding, reuse of published canonical entities, cache-identity change |

All listed notebooks exist and are executed by the offline notebook test suite.
Passing them is evidence for their fixtures, not completion of all epic acceptance.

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
GLiNER labels and registry definitions guide the model, so a richer schema
means releasing an updated ontology. The separate [induction
notebook](notebooks/09_ontology_induction.ipynb) demonstrates reviewed vocabulary
additions. Tune extraction with `--gliner-model`,
`--gliner-threshold`, and `--gliner-device`, or pass `--extractor rule` for
the original narrow lead-pattern smoke, which needs no torch. `--chunk-characters`
(paragraph-aligned at 800 by default) applies to both paths.

## Architectural prerequisites

| Notebook | Seam |
| --- | --- |
| `D0_contracts.ipynb` | Qualified identities, independent clocks, byte spans, scope/exposure/budget and retry contracts |
| `D1_graph_profiles.ipynb` | Profile composition, trusted policy, bounded atomic batches, corrections/replay and index readiness |
| `D2_text_sources.ipynb` | Explicit capture, shared parsing, source maps, deterministic chunks and lexical writes |
| `D3_context_providers.ipynb` | Interchangeable contexts, native pins, scoped evidence and exposure |
| `D4_extraction_profiles.ipynb` | Neutral subject/profile/context proposal boundary |
| `D5_standalone_and_composed.ipynb` | Standalone pages, repository projections and composition; shared recovery still open |
| `D6_integration.ipynb` | Synthetic indexing, resolution, replay and cited retrieval; workload matrix still open |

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
