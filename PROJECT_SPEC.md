# Synirmos: project specification

Synirmos is an independent Python library for evidence-backed document and
repository analysis. Sources are selected explicitly: text/bytes/files for
documents; repository, commit anchor, time window and work-item allowlist for
repository analysis. No fabricated repository is required for documents and no
example inputs are needed to import, configure, test, build or install.

Documents and repository text share evidence, extraction, and storage contracts.
Joint entity and relation extraction is opt-in; it proposes candidates without
publication authority. See the [documentation](docs/README.md) for supported
workflows and the [execution plan](docs/epics/EPIC_DECOUPLING.md) for acceptance
and open work.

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
| `synirmos.runtime` | Durable journals, checkpoints, temporal replay, process workers |
| `synirmos.reporting` | Read-only inspection, SVG visualization, evaluation metrics |

The core depends on neither providers nor outer layers. Implementation modules
use canonical domain-package imports, not aliases at the package root.
Outer layers compose explicit inputs and configuration rather than locating
application assets relative to the library's installation path. The import
package is `synirmos`, matching the distribution and `src/synirmos/` layout;
old `repo_history` imports are intentionally no longer installed.

GestaltDB is the current graph backend and GitHub the current work-item provider.
Provider-independent contracts support future integrations but do not imply
that other providers or storage backends are already implemented.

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
