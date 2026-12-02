# Documentation

## Start here

- [Quickstart notebook](../examples/onto_kg/notebooks/00_quickstart.ipynb):
  a feature map, plain-language definitions, and an offline walkthrough from a
  source sentence to a reviewed graph claim and its citation.
- [Project specification](../PROJECT_SPEC.md): package boundaries, safety and
  temporal guarantees.
- [ONTO-KG epic](epics/EPIC_ONTO_KG.md): feature shape and open slices.
- [Decoupling epic](epics/EPIC_DECOUPLING.md): **live execution status**, shared
  architecture, acceptance, ownership and dependencies.
- [Repository extensibility roadmap](REFACTORING_PLAN.md): separately scoped
  provider/Git/language work, with current implementation distinguished from targets.
- [Worked notebooks](../examples/onto_kg/README.md): runnable offline examples.

The document-first ONTO-KG foundation and the opt-in JERE provider are on
`main`. The parent epics remain open: #9 owns JERE evaluation and runtime
wiring, and #10 owns the remaining decoupling acceptance. A merged provider is
not evidence of real-model extraction quality or deployment readiness.

## Technical guides

| Area | Guides |
| --- | --- |
| Neutral contracts | [Documents/identity/time](DOCUMENT_CONTRACTS.md), [graph/scope/context/budgets](GRAPH_CONTEXT_CONTRACTS.md), [extraction/evidence/assertions](EXTRACTION_CONTRACTS.md) |
| Capture and storage | [Text pipeline](TEXT_PIPELINE.md), [storage/profiles/migration](STORAGE_PROFILES.md), [scoped readers](CONTEXT_READERS.md) |
| Ontology and lexical graph | [Compilation](ONTOLOGY_COMPILATION.md), [exact persistence](ONTOLOGY_PERSISTENCE.md), [embeddings/search](LEXICAL_EMBEDDINGS.md) |
| Proposals to facts | [Extraction boundary](EXTRACTION_BOUNDARY.md), [GLiNER backend](EXTRACTION_GLINER.md), [validation/staging](GUIDED_EXTRACTION.md), [resolution/publication](RESOLUTION.md) |
| Runtime and answers | [Run composition/recovery](RUNTIME_COMPOSITION.md), [retrieval/citations](RETRIEVAL.md), [synthetic integration](INTEGRATION_GATE.md), [final demo](FINAL_DEMO.md) |
| Model providers and search | [OpenAI/Ollama and LanceDB hybrid retrieval](LLM_HYBRID_RAG.md) |
| Backend and release | [GestaltDB capabilities/measurements](GESTALTDB_SCALE_REVIEW.md), [PyPI publishing](PUBLISHING.md) |

## Status and history conventions

Technical guides describe behavior, guarantees, limitations and test/example
entry points. Epics own acceptance and open work; the decoupling execution status
is the shared progress record. Keep a short current snapshot, not an append-only
checkpoint diary. Avoid copying test counts and issue states into every guide.

Use Git history and issue/PR discussions for chronology,
[CHANGELOG.md](../CHANGELOG.md) for release/breaking changes, and the
[PR #23 review register](reviews/PR23_CORRECTNESS_REVIEW.md) for finding IDs and
repair evidence. PR #23 merged as a foundation checkpoint; the register's debts
remain open until their terms are met. Preserve measured methodology and migration instructions;
remove obsolete claims rather than stacking corrections above them.
