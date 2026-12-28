# Synirmos

**Build, enrich, index, and query ontology-guided knowledge graphs with verified source evidence.**

Synirmos combines deterministic structural parsers (Python, TypeScript/JavaScript, Markdown, Git history, or your own `Enricher`), direct ontology definitions (`Ontology`), contextual entity/relation extraction (`Pipeline`), native GestaltDB graph queries, and incremental LanceDB hybrid + reasoning retrieval (`RetrievalContext`) behind one local workspace API — with zero write policies, review journals, or job queues required for ordinary use.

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

## Governed & hosted applications (`synirmos.governance`)

Local `KnowledgeBase` workspaces store single-owner `proposed` facts and never silently promote candidates to `approved`. Applications that require explicit trust boundaries (`WritePolicy`, `TrustedAccess`), durable review journals (`StagingStore`, `ReviewDecision`), approved ontology release activations, reversible identity merges, specialist rule/epistemic reasoning, or durable SQLite job queues (`SqliteJobQueue`, `JobDispatcher`) import explicitly from **`synirmos.governance`**:

- [Migration guide & governance boundaries](docs/MIGRATION.md) (old-to-new call table, extras matrix, data compatibility & rollback)
- [Governed lifecycle example](examples/onto_kg/simplified_lifecycle.py) · [Guided extraction & review notebook](examples/onto_kg/notebooks/03_guided_extraction.ipynb)
- [Drammar + *The Hound of the Baskervilles*](examples/drammar_sherlock/README.md) (specialist temporal, epistemic, and rule-pack reasoning)
- [KG Onto Studio Full](apps/kg-onto-studio-full/README.md) (interactive governed web application with managed job worker)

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

Every push and pull request runs `scripts/check.py` across Python 3.11, 3.12, and 3.13 plus the `apps/kg-onto-studio-full` regression suite via [GitHub Actions](.github/workflows/quality.yml). See [docs/PUBLISHING.md](docs/PUBLISHING.md) for PyPI trusted-publishing releases and [CHANGELOG.md](CHANGELOG.md) for migration notes.

## Package structure

```text
src/synirmos/
  workspace.py           # ordinary KnowledgeBase local workspace (ingest, replace, cypher, sync_index, retrieve)
  ontology.py            # direct Ontology authoring, structural packs, compose, native label maps
  pipeline.py            # declarative Pipeline connecting parsers, ontologies, prior context & extractors
  enrichment.py          # pure Enricher, parse_enriched, ParserRegistry entry points
  governance.py          # explicit governed store, review/publication, specialist reasoning & job-queue exports
  facade.py              # governed Synirmos.open() / KnowledgeStore / KnowledgePublisher / Session implementation
  core/                  # neutral validated contracts, primitives, paging, config, budgets, logging, ports
  sources/               # explicit document capture and Git history capture
  parsing/               # pure enrichment, structural ontology packs, Python/TS/MD/Git/registry
  context/               # scoped empty/in-memory/graph-backed context selection
  extraction/            # neutral schema/profile/validation seam, simple extract(), prior context, GLiNER, fakes
  staging/               # durable candidate review journals (governed path)
  resolution/            # pluggable entity linkers, qualified identities, reviewed reversible merges
  embeddings/            # hybrid/vector index contracts, budgets, HashEmbeddings
  retrieval/             # unified RetrievalContext, SQL filter pushdown, bounded reasoning, hybrid projection
  integrations/          # LLMProvider/LLMProviderFactory (OpenAI/Ollama) and LanceDB sidecars
  processing/            # ontology lifecycle/induction, JERE agent, general entity linking
  storage/               # GestaltDB persistence, mappers, scoped readers, incremental sync, local supports
  runtime/               # governed publication, amendments, SQLite job queue and managed worker
```
