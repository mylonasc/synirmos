# Synirmos

**Build and index knowledge graphs, give agents cited context, and grow the
ontologies that guide both.**

Synirmos is an ontology-enabled Python layer for knowledge graph construction
and hybrid retrieval in agentic and other knowledge graph applications. It
combines graph traversal with lexical and optional vector search. It stores
claims and their evidence in [GestaltDB](https://github.com/mylonasc/gestaltdb)
and distinguishes when a claim was valid from when its evidence was available.

## What Synirmos does

1. **Build and index knowledge graphs.** Use specialized source adapters,
   parsers, and mappers to turn inputs into graph records with provenance. The
   Git/GitHub integration captures repository structure, history, and selected
   work items. Plain text and Markdown can go directly through capture,
   parsing, and chunking, with optional ontology-guided extraction and review.
2. **Give agents access to indexed graphs.** Find starting points with text or
   hybrid search, follow relationships allowed by an approved ontology, and
   return selected graph records and source quotes from the same snapshot.
   Hosts control what context agents can see; retrieval is useful without an
   agent or a chat model too.
3. **Use and grow ontologies.** An ontology defines the kinds of things and
   relationships the graph represents. Compile it into an extraction schema or
   use it to select which links retrieval follows. The separate [induction
   workflow](docs/ONTOLOGY_INDUCTION.md) suggests new vocabulary from source
   passages. After review, publish a new release for future graph construction
   and indexing without changing older snapshots.

The pipeline is source-neutral, not a universal importer. PDFs, APIs, databases,
and event streams need adapters that preserve source identity, evidence, access
scope, and observation time. Text-producing adapters can feed the document
pipeline; structured records can be mapped to graph writes under a trusted
policy without turning them into prose for a model.

Start with the [Quickstart notebook](examples/onto_kg/notebooks/00_quickstart.ipynb)
for a feature map and a runnable example from source text to a cited graph,
with optional hybrid search over the same reviewed example.
Then try the [JERE-to-KG notebook](examples/onto_kg/notebooks/07_jere_to_kg.ipynb)
to use a chat-based proposer, or the
[cited retrieval walkthrough](examples/onto_kg/notebooks/06_final_demo.ipynb) to
see historical replay and a policy change. Both run offline with fixtures; they
do not demonstrate real-model accuracy or production-scale retrieval. See the
[documentation index](docs/README.md) for more examples.

## Repository and SDLC specialization

The repository pipeline analyzes Git history, source code, documentation, and
GitHub issues and pull requests. It reads captured blobs, parses Python and
Markdown without executing target code, and links commits, files, topics, and
work items with evidence. Use the [repository setup](docs/REPOSITORY_ANALYSIS.md#analyze-your-own-repository)
or the [`tf_gnns` example](examples/tf_gnns/README.md) to produce an inspection
report and SVG. The inspection workflow can run without a graph database and
does not invoke JERE by default. The shared writer is available for temporal
persistence.

See the [project specification](PROJECT_SPEC.md) for architecture and guarantees,
and the [decoupling epic](docs/epics/EPIC_DECOUPLING.md) for open work.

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

The [detailed refactoring plan](docs/REFACTORING_PLAN.md) describes the next
steps toward remote-authoritative Git captures, interchangeable GitHub/GitLab
integrations, future Jira issues, and independent language-parser plugins.
Initial platform contracts live in `platform_integrations/`; the existing
GitHub pipeline has not yet been migrated to them.

```text
src/synirmos/
  core/        # domain contracts, configuration, IDs, events, budgets, protocols
  sources/     # explicit document capture/projections, Git and GitHub adapters
  parsing/     # shared pure document parsing and deterministic chunking
  context/     # empty/in-memory/graph-backed scoped selection
  extraction/  # neutral schema/profile/validation seam and explicit test fakes
  staging/     # durable candidates, gaps and guarded reviews
  resolution/  # qualified identities and reviewed reversible merges
  retrieval/   # ontology-guided traversal and cited context
  processing/  # repository content, ontology, topics, enrichment and linking
  storage/     # GestaltDB persistence and backend capability checks
  runtime/     # journal/replay orchestration and worker processes
  reporting/   # inspection queries, SVG rendering, evaluation metrics
```

Implementations and imports use these domain packages directly, such as
`synirmos.sources.git` and `synirmos.processing.repository.content`. There is no separate
legacy namespace or flat compatibility layer to package. Boundary tests prevent
example dependencies or provider imports from entering `core`.
