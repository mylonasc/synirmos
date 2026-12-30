# Synirmos

**Build, enrich, index, and query ontology-guided knowledge graphs with verified source evidence.**

Synirmos combines deterministic structural parsers (Python, TypeScript/JavaScript, Markdown, Git history, or your own `Enricher`), direct ontology definitions (`Ontology`), contextual entity/relation extraction (`Pipeline`), native GestaltDB graph queries, and incremental LanceDB hybrid + reasoning retrieval (`RetrievalContext`) behind one local workspace API — with zero write policies, review journals, or job queues required for ordinary use.

![Architecture overview: enriched parsers can write directly to the KnowledgeBase GraphDB (GestaltDB). Model extraction, the hybrid vector index (LanceDB), and read-only feedback are optional.](docs/diagraming/assets/architecture-overview.svg)

[Detailed architecture diagram](docs/diagraming/assets/architecture-detailed.svg) · [Run the interactive explorer](docs/diagraming/README.md)

## Quickstart: acquire → query → contextual re-ingestion

A complete offline flow — define an ontology, ingest with extraction, sync the LanceDB hybrid index, retrieve cited & reasoned context, re-ingest with `context="hybrid"`, and replace superseded text while preserving history:

```python
from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.embeddings.hash import HashEmbeddings

ontology = Ontology.from_dict({
    "entities": {"Component": {}, "Service": {"parents": ["Component"]}},
    "relations": {
        "REQUIRES": {"domain": "Component", "range": "Component", "inverse_of": "SUPPORTS"},
        "SUPPORTS": {"domain": "Component", "range": "Component"},
    },
})

with KnowledgeBase.open("./knowledge", ontology=ontology, embeddings=HashEmbeddings(dimension=32)) as kb:
    first = kb.ingest_text(
        "Gateway depends on Keycloak.",
        key="guide",
        metadata={"project": "Apollo"},
        pipeline=Pipeline(extractor=my_extractor),
    )
    kb.sync_index()

    # Hybrid search + metadata SQL pushdown + subclass selection + inverse reasoning
    answer = kb.retrieve(
        "How does Gateway authenticate?",
        mode="hybrid",
        filters={"project": "Apollo"},
        entity_types=["Component"],
        reasoning=True,
        max_tokens=1200,
    )
    print(answer.to_markdown())

    # Context-assisted ingestion reuses committed knowledge with one option
    kb.ingest_text(
        "The gateway rotates OIDC keys nightly.",
        key="ops-note",
        metadata={"project": "Apollo"},
        pipeline=Pipeline(extractor=my_extractor, context="hybrid"),
    )

    # Explicit replacement retires superseded text/supports while preserving history
    kb.replace_text("Gateway depends on Vault.", key="guide", replacing=first.document.revision_id)
    kb.sync_index()  # incremental: reuses unchanged vectors
```

Install the optional `rag` extra (`uv sync --extra rag`) for `lexical`, `vector`, and `hybrid` LanceDB retrieval; deterministic ingestion, `kb.cypher(...)`, and `kb.retrieve(..., mode="graph")` work with the core install alone.

## Where to start

| Goal | Runnable offline example |
| --- | --- |
| First graph in a notebook (ingest, Cypher, replace, optional hybrid) | [00_quickstart.ipynb](examples/onto_kg/notebooks/00_quickstart.ipynb) |
| Custom parser emitting structured entities & exact byte spans | [custom_parser.ipynb](examples/onto_kg/notebooks/custom_parser.ipynb) · [custom_enrichment.py](examples/onto_kg/custom_enrichment.py) |
| Multi-language Git repository (Python + TS/JS + Markdown + Cypher) | [multilang_repository.py](examples/onto_kg/multilang_repository.py) |
| PDF & document ingestion via local `docling-serve-cpu` | [docling_pdf.py](examples/onto_kg/docling_pdf.py) · [Docling README](src/synirmos/integrations/docling/README.md) |
| Unified hybrid + graph retrieval for agents | [agent_context.py](examples/onto_kg/agent_context.py) |
| Metadata SQL pushdown & bounded ontology reasoning | [filtered_reasoning.py](examples/onto_kg/filtered_reasoning.py) |
| Context-assisted extraction & conservative entity linking | [context_ingestion.py](examples/onto_kg/context_ingestion.py) |
| Incremental GestaltDB ↔ LanceDB sync & crash recovery | [incremental_sync.py](examples/onto_kg/incremental_sync.py) |
| All three migrated S0 reference workloads end-to-end | [s0_migrated.py](examples/onto_kg/s0_migrated.py) |

## Opt-in lifecycle staging, ontology evolution & reasoning

Ordinary `KnowledgeBase` workflows create zero staging journals, policy files, or job queues. When an application needs change-lifecycle control (staging extracted entities/relations or induced ontology terms before applying them), reversible entity merges, cross-passage synthesis, or Datalog / modal reasoning, those workflows run directly over the same `KnowledgeBase` and neutral `ReadView` — with **zero** user authorization principals, `WritePolicy`, or `TrustedAccess` objects:

- **Staged KG changes:** `staging = kb.staging("./staging.jsonl", release=rel)` → `staging.propose(...)` → `staging.stage(...)` → `staging.apply(..., decision=ReviewDecision(...))` (from `synirmos.staging`). Unpublished proposals stay outside the committed graph until applied.
- **Staged ontology changes:** `kb.publish_ontology(...)`, `kb.stage_ontology_induction(...)`, and `kb.apply_ontology_induction(...)` validate and activate immutable ontology versions while keeping historical snapshots reproducible.
- **Bounded reasoning & entity resolution:** `kb.read_view(...)`, `kb.reasoning(...)`, `kb.publish_rule_pack(...)`, `kb.publish_world_accessibility(...)`, `kb.merge_entities(...)` / `kb.unmerge_entities(...)`, and `kb.record_synthesis(...)`.

See:
- [Migration guide & lifecycle boundaries](docs/MIGRATION.md) (old-to-new call table, extras matrix, data compatibility & rollback)
- [Staged lifecycle example](examples/onto_kg/simplified_lifecycle.py) · [Guided extraction & staging notebook](examples/onto_kg/notebooks/03_guided_extraction.ipynb)
- [Drammar + *The Hound of the Baskervilles*](examples/drammar_sherlock/README.md) (temporal, epistemic, and rule-pack reasoning over `KnowledgeBase`)
- [KG Onto Studio Full](apps/kg-onto-studio-full/README.md) (interactive web application owning its own local SQLite job worker)

See [docs/README.md](docs/README.md), [PROJECT_SPEC.md](PROJECT_SPEC.md), and [S9 release evidence](docs/S9_RELEASE_EVIDENCE.md) for architecture guarantees and before/after measurements.

## Development

```bash
git clone git@github.com:mylonasc/synirmos.git
cd synirmos
uv sync --locked --dev --extra rag
uv run python scripts/check.py          # full CI gate: lint, format, tests (>=90% cov), examples, metrics, build, wheel smoke
```

Synirmos supports Python 3.11–3.13 (`uv.lock` committed; `.python-version` defaults to 3.11). Optional extras: `rag` (LanceDB hybrid search), `gliner` / `gliner-relex` (local CPU/GPU extractors), `openai`, `ollama`. Importing `synirmos` requires no credentials, database, or network access.

```bash
uv run ruff check .                    # lint, imports, modernization, complexity
uv run ruff format --check .           # formatting
uv run pytest tests/ -q                # fast library suite
uv run python scripts/metrics.py       # complexity, maintainability, LOC
uv build                               # wheel + sdist under dist/
```

Every push and pull request runs `scripts/check.py` across Python 3.11, 3.12, and 3.13 plus the `apps/kg-onto-studio-full` and `apps/repo_intelligence` suites via [GitHub Actions](.github/workflows/quality.yml). See [docs/PUBLISHING.md](docs/PUBLISHING.md) for PyPI trusted-publishing releases and [CHANGELOG.md](CHANGELOG.md) for migration notes.

## Package structure

```text
src/synirmos/
  workspace/             # KnowledgeBase coordinator (kb.py) split by concern: ingest, documents, retrieval, lifecycle, reasoning, models
  ontology.py            # direct Ontology authoring, structural packs, compose, native label maps
  pipeline.py            # declarative Pipeline connecting parsers, ontologies, prior context & extractors
  enrichment.py          # pure Enricher, parse_enriched, ParserRegistry entry points
  core/                  # neutral validated contracts, ReadView, primitives, paging, config, budgets, logging, ports
  sources/               # explicit document capture and Git history capture
  parsing/               # pure enrichment, structural ontology packs, Python/TS/MD/Git/registry
  context/               # pinned empty/in-memory/graph-backed context selection
  extraction/            # neutral schema/profile/validation seam, simple extract(), prior context, GLiNER, fakes
  staging/               # opt-in KG proposal staging ledger (StagingStore) & KnowledgeStaging workflow
  resolution/            # pluggable entity linkers, qualified identities, reversible merges
  embeddings/            # hybrid/vector index contracts, budgets, HashEmbeddings
  retrieval/             # unified RetrievalContext, SQL filter pushdown, bounded reasoning, hybrid projection
  integrations/          # LLMProvider/LLMProviderFactory (OpenAI/Ollama), Docling, and LanceDB sidecars
  processing/            # ontology compilation/induction/TBox hybrid index, JERE & agentic loops, entity linking
  storage/               # GestaltDB persistence, mappers, pinned ReadView readers, incremental sync, point/epistemic reasoning
  runtime/               # atomic staged publication, support revisions, reversible merges, synthesis
```
