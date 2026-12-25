# Synirmos

**Build and maintain knowledge graphs with your own parsers and versioned ontologies.**

Suppose a staff note says *Ada works for Harbor*. A parser locates the passage. An ontology defines `Person → works for → Organization`. Synirmos can store the passage, publish the relationship with its supporting quote, and answer “Who employs Ada?” If the note is corrected, you can withdraw its support and still reproduce an earlier answer.

## Start with your data

For an isolated local note, use a new or empty workspace directory:

```python
from synirmos import KnowledgeBase

with KnowledgeBase.open("./notes") as kb:
    report = kb.ingest_text("Gateway depends on Keycloak.", key="guide")
    print(kb.document("guide"), report.chunks)
```

This [offline example](examples/onto_kg/local_workspace.py) stores proposed text
and evidence, with no model or ontology required. `document` returns metadata;
use `at=` with an aware datetime for a historical lookup. Repeating identical
input reuses the observation. A changed body needs a different key. See the
[local workspace contract](PROJECT_SPEC.md#local-workspace) before migrating.

Use a vocabulary directly, without publishing ontology artifacts:

```python
from synirmos import Ontology

ontology = Ontology.from_dict({
    "entities": ["Person", "Organization"],
    "relations": {"worksFor": {"domain": "Person", "range": "Organization"}},
})
print(ontology.vocabulary.relation_labels())  # {'onto:works_for': 'works for'}
```

Or load a local JSON/Turtle file with `Ontology.load(path)`. The same definition
provides `ontology.schema` and `ontology.compiled.native`; see the
[ontology guide](docs/ONTOLOGY_API.md). This does not publish or approve facts.

| What you have | Where to start |
| --- | --- |
| A sentence and a relationship to model | [Build and query your first graph](examples/onto_kg/notebooks/00_quickstart.ipynb) offline. |
| Your own text format | [Write a parser](examples/onto_kg/notebooks/custom_parser.ipynb) that preserves byte offsets and stores sections in GestaltDB. |
| Documents to search without extracting relationships | [Ingest and retrieve passages](examples/onto_kg/simplified_lifecycle.py) with `Synirmos.open()`. |
| Structured records with known fields | [Map records to graph writes](docs/STORAGE_PROFILES.md) directly. No model required. |
| An existing graph | [Maintain claims, identities and vocabulary](docs/README.md#maintain-a-graph) or [choose a search path](docs/SEARCH_PATHS.md). |
| A full book with temporal, epistemic, and rule reasoning | [Drammar + *The Hound of the Baskervilles*](examples/drammar_sherlock/README.md) (offline single-store showcase). |

From a checkout, run `uv run --with jupyter jupyter lab examples/onto_kg/notebooks/` and open `00_quickstart.ipynb`. See the [notebook paths](examples/onto_kg/README.md) and [technical guides](docs/README.md) for other workflows.

## Repository and multi-language indexing

Use the language- and source-agnostic `ParserRegistry` + version-addressed
`FileVersion` graph (`enrich_git_changes`, `enrich_python`, `enrich_typescript`,
`enrich_markdown`) with `KnowledgeBase.ingest_many(...)` and `Ontology.structural()`.
See [examples/onto_kg/multilang_repository.py](examples/onto_kg/multilang_repository.py)
and [docs/STRUCTURAL_GRAPH.md](docs/STRUCTURAL_GRAPH.md).

See the [project specification](PROJECT_SPEC.md) for architecture and guarantees,
including how source time and access scope affect historical queries.

## Development

```bash
git clone git@github.com:mylonasc/synirmos.git
cd synirmos
uv sync --locked --dev
uv run pytest
```

Synirmos is a packaged uv project with a committed `uv.lock` and a Python 3.11
development default in `.python-version`. Python 3.11–3.13 are supported.
To use it from another uv project:

```bash
uv add "synirmos @ git+https://github.com/mylonasc/synirmos.git"
```

Importing the package does not require provider credentials. Live GitHub and LLM
runs are opt-in. The default test suite needs no secrets or network access.

Build the wheel and source distribution using uv's native backend and standard
`src/synirmos/` layout:

```bash
uv build
```

Artifacts are written to `dist/`. No package-name overrides or extra build
scripts are needed. See [CHANGELOG.md](CHANGELOG.md) for changes and import
migration notes.

## Local quality checks and CI

```bash
uv run python scripts/check.py          # all checks used by CI and pre-push
uv run ruff check .                    # lint, imports, Python modernization, complexity
uv run ruff format --check .           # formatting (omit --check to format)
uv run pytest --cov=synirmos --cov-report=html
uv run python scripts/metrics.py       # complexity, maintainability, source size
uv run pre-commit install              # install pre-commit and pre-push hooks
```

Every push and pull request runs the full checks on Python 3.11, 3.12, and 3.13
via [GitHub Actions](.github/workflows/quality.yml). Lint and formatting must
pass, combined statement/branch coverage must remain at least **90%**, and
function cyclomatic complexity is capped at **30** (the initial ceiling for
existing code, not a target for new functions). CI also builds the distribution,
smoke-tests an installed wheel outside the source tree, and runs the example's
separate offline regression test. Live GitHub/LLM runs are never part of CI.

Reports are generated under `reports/`: coverage XML/HTML, per-module
maintainability and complexity JSON, and a Markdown summary. CI uploads these
as artifacts and publishes the metrics summary. Hooks run lint/format checks
before commits and the full quality suite before pushes; install them once per
clone. All checks are also available manually without hooks.

## PyPI releases

Increasing `project.version` on `main` triggers
[`publish-pypi.yml`](.github/workflows/publish-pypi.yml). It reruns the Python
quality matrix, builds and validates the distributions, then publishes using
PyPI trusted publishing (OIDC, no API-token secret). Unchanged versions are not
published. See [publishing instructions](docs/PUBLISHING.md) for version bumps,
lockfile updates, retries, and trusted-publisher configuration.

## Package structure

```text
src/synirmos/
  workspace.py           # simplified KnowledgeBase local workspace, ingest, ingest_many, cypher
  ontology.py            # direct Ontology authoring, structural packs, compose, native label maps
  pipeline.py            # Pipeline configuration connecting parsers, ontologies and extractors
  facade.py              # governed Synirmos.open() entry point, publisher, sessions
  core/                  # domain contracts, primitives, paging, config, budgets, logging, ports
  sources/               # explicit document capture and Git history capture
  parsing/               # pure enrichment, structural ontology packs, Python/TS/MD/Git/registry
  context/               # empty/in-memory/graph-backed scoped selection
  extraction/            # neutral schema/profile/validation seam, simple extract(), GLiNER, fakes
  staging/               # durable candidates, gaps and guarded reviews
  resolution/            # pluggable entity linkers, qualified identities, reviewed reversible merges
  embeddings/            # hybrid/vector index contracts, budgets and brute-force oracle
  retrieval/             # ontology-guided traversal, indexed retrieval, hybrid projection
  integrations/          # LLMProvider/LLMProviderFactory (OpenAI/Ollama) and LanceDB sidecars
  processing/            # ontology lifecycle/induction, JERE agent, general entity linking
  storage/               # GestaltDB persistence, mappers, scoped readers, reasoning, local supports
  runtime/               # publication, amendments, job queue and worker for governed apps
```

Implementations and imports use these domain packages directly, such as
`synirmos.sources.git` and `synirmos.parsing.python`. There is no separate
legacy namespace or flat compatibility layer to package. Boundary tests prevent
example dependencies or provider imports from entering `core`.
