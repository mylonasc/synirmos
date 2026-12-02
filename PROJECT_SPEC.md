# Synirmos: project specification

Synirmos is a flexible, ontology-enabled Python layer for building, indexing,
and retrieving knowledge graphs (KGs) in agentic and knowledge graph
applications. It combines graph traversal with lexical and optional vector
search, while keeping results tied to source evidence and graph history.

Currently the following sources are supported:
* Python Git/GitHub repositories
* Text documents. 

The library will be extended to support multiple indexed artifacts in the future. 

## Core capabilities

1. **Build and index KGs from source evidence.** Specialized source adapters and
   parsers capture and interpret inputs: for example, a repository integration
   reads Git history and structure, parses source code and documentation, and
   captures explicitly selected GitHub issues and pull requests. Structured
   records can map directly to graph writes. For unstructured inputs, an
   ontology-derived schema constrains entity and relationship extraction, and
   validation and review control what is published. Both paths preserve source
   identity, evidence, access scope, and observation time.
2. **Give agents and other applications access to indexed KGs.** Hosts can
   supply scoped, read-only graph context or combine lexical and vector ranking
   with ontology-guided traversal. The indexed retrieval path ranks candidates,
   loads selected records and allowed neighbors at the same graph snapshot,
   and returns source citations or explicit gaps. Applications choose what
   context reaches an agent; a query does not grant access or approval authority.
3. **Use and grow ontologies.** A versioned ontology defines the kinds of
   entities and relationships a graph represents and can guide semantic
   extraction, graph mapping, and retrieval policy. A separate corpus-level
   induction workflow proposes additions grounded in source quotes. Reviewers
   approve changes before publishing a new immutable release. Specialized
   extraction can then use the revised vocabulary when building and indexing
   future graphs; old snapshots retain their original interpretation. An
   ontology does not replace the parser's rules for reading source syntax.

These capabilities compose but can be used independently. A document does not
need a repository identity, structured inputs do not need a model, and indexed
retrieval does not require an agent. Source support requires an adapter or
mapper that preserves the shared contracts; the library is not a universal
importer. See the [documentation](docs/README.md) for supported workflows and
the [execution plan](docs/epics/EPIC_DECOUPLING.md) for open work.

The [extensibility refactoring plan](docs/REFACTORING_PLAN.md) specifies the next
migration: platform integrations independent of repository identity, remote-only
source authority, a dedicated `repository_history` layer, and language-parser
plugins. It distinguishes current functionality from target architecture.

## Package boundaries

| Package | Responsibility |
| --- | --- |
| `synirmos.core` | Validated contracts, identity, provenance, configuration, budgets, events, protocols |
| `synirmos.sources` | Explicit document capture/projections, Git history and bounded GitHub evidence discovery |
| `synirmos.parsing` | Pure shared document parsing, source maps and deterministic chunking |
| `synirmos.context` | Scoped empty/in-memory/graph-backed context selection |
| `synirmos.extraction` | Neutral schema/profile/proposer validation seam |
| `synirmos.staging` / `synirmos.resolution` | Durable reviews, qualified identities, reviewed reversible merges |
| `synirmos.processing` | Repository content, ontology, topic labeling, enrichment, linking |
| `synirmos.storage` | Temporal graph mapping, persistence, backend capabilities |
| `synirmos.embeddings` | Embedding and search-index contracts, bounded reference search and embedding budgets |
| `synirmos.retrieval` | Graph projections, ranked references, ontology-guided traversal and source citations |
| `synirmos.integrations` | Optional adapters for model providers and hybrid search backends |
| `synirmos.runtime` | Durable journals, checkpoints, temporal replay, process workers |
| `synirmos.reporting` | Read-only inspection, SVG visualization, evaluation metrics |

The core depends on neither providers nor outer layers. Implementation modules
use canonical domain-package imports, not aliases at the package root.
Outer layers compose explicit inputs and configuration rather than locating
application assets relative to the library's installation path. The import
package is `synirmos`, matching the distribution and `src/synirmos/` layout;
old `repo_history` imports are intentionally no longer installed.

GestaltDB is the current graph backend, LanceDB the optional lexical/vector
index, and GitHub the current work-item provider. Provider-independent
contracts support additional integrations without implying those integrations
are already implemented.

## Configuration and application ownership

`load_config(path)` requires a caller-supplied TOML file. The generic template
in `configs/repository.toml` is documentation, not an installation-time dependency.
Applications own checkout locations, credentials, caches, output paths, and
network consent. Configuration paths are interpreted relative to the calling
application's working directory.

The `examples/tf_gnns` workflow is a separate consumer of the installed library.
It owns its pinned configuration, scripts, recorded provider evidence, offline
regression tests, historical reports, and original implementation design.
Library tests use independently constructed repositories and synthetic inputs;
they do not read example files. Example tests run as a separate CI step.
Examples are excluded from both wheels and source distributions.

## Evidence and temporal semantics

- Keep source evidence, normalized events, and derived analysis distinct.
- Source validity, capture observation, justified information horizon and DB
  commit time are separate. Neutral capture defaults knowledge to observation;
  earlier availability needs explicit verified evidence. Repository event replay
  retains its immutable-commit timestamp semantics. Never backdate current issue
  text or labels to an item's creation.
- Replay events deterministically and do not use information from the future
  for an earlier analysis decision.
- Preserve provenance and evidence IDs on derived results and graph writes.
  Corrections append versions rather than overwriting historical evidence.
- Missing ancestry, unavailable historical revisions, unsupported content,
  exhausted budgets, and truncated results are explicit coverage gaps.
- Journal/checkpoint resumes retain budget usage and verify the journal prefix.
  General shared-ledger recovery across composed document execution remains #16.
  Retries and duplicate ingestion must not invent events or duplicate assertions.
- Scope/access/approval and source horizons apply before ranking to records,
  endpoints and evidence. Runtime owns native pinned sessions; unsupported scopes
  or physical guarantees fail explicitly, never silently read current data.
- Agents propose; validation/review/resolution decide and storage persists.
  Names are not canonical identity, and distinct assertion supports survive replay.

## Safety and limits

Repository content is untrusted data. Parse code without importing or executing
it. Do not run indexed hooks, builds, or document commands. Git fetch/clone and
GitHub requests are explicit operations; cached evidence can be replayed offline.
Do not mutate remote work items or persist credentials in evidence files.
Hosted-model enrichment requires explicit enablement and privacy consent, with
bounded retries, request/token budgets, and recorded model/prompt provenance.

Full-history indexing, unrestricted repository agents, universal branch-history
reconstruction, distributed scheduling, and semantic compilation of every
language are not first-release guarantees.

## Development and quality contract

The distribution and import namespace are both `synirmos`. uv manages the
packaged project, native build backend, Python selection, development
dependencies, and committed lockfile. Build with `uv build` without custom
module-name mappings. Python 3.11–3.13 are tested in CI.

`uv run python scripts/check.py` is the shared local/pre-push/CI entry point:
Ruff lint and formatting, synthetic-library tests with a 90% combined
statement/branch coverage floor, separate example regressions, Radon complexity
and maintainability reporting, distribution builds, and an isolated installed
wheel smoke test. Ruff caps function complexity at 30, the initial existing-code
ceiling. Reports are emitted under `reports/` and uploaded by CI on every push
and pull request. Pre-commit hooks provide fast lint/format feedback; pre-push
hooks run the complete suite.
