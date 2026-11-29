# ONTO-KG worked example: ontology-driven KG over documents

Offline consumer-style examples of the [ONTO-KG feature](../../docs/epics/EPIC_ONTO_KG.md)
and its [source-neutral seams](../../docs/epics/EPIC_DECOUPLING.md).
Notebooks use disposable stores, synthetic inputs or the pinned CC0 corpus;
fake proposals/hash embeddings are not real-model quality evidence.

| Notebook | Slice | Content |
| --- | --- | --- |
| `00_ontology_registry.ipynb` | 0 (#2) | Metamodel, registry evolution, validation, releases |
| `01_ontology_in_graph.ipynb` | 1 (#3) | Persisting the ontology in GestaltDB, schema compiler |
| `02_lexical_embeddings.ipynb` | 2 (#4) | Chunk layer, co-located embeddings, honest bounded search |
| `03_guided_extraction.ipynb` | 3 (#5) | Schema-guided fake proposals, validation, staging and review |
| `04_resolution.ipynb` | 4 (#6) | Entity resolution + idempotent writer |
| `05_dynamic_retrieval.ipynb` | 5 (#7) | Data-driven retrieval demo |
| `06_final_demo.ipynb` | 6 (#8) | Staged CC0 walkthrough: capture, ontology, chunks, review, publication, cited answers, three GestaltDB views (facts, supporting layer, reviewed identity merge), old-pin replay and policy flip |
| [`07_jere_to_kg.ipynb`](notebooks/07_jere_to_kg.ipynb) | JERE (#9) | Propose and review a fact, then inspect the published graph and source quote in GestaltDB’s interactive viewer |
| [`08_gliner_extractor.ipynb`](notebooks/08_gliner_extractor.ipynb) | Extractor port | Runs the real 74M GLiNER2.5 checkpoint on CPU through the same propose/validate seam (needs the optional `gliner` extra; without it the cells print install guidance rather than fake output) |

All listed notebooks exist and are executed by the offline notebook test suite.
Passing them is evidence for their fixtures, not completion of all epic acceptance.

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
