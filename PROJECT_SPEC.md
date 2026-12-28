# Synirmos: project specification

Synirmos helps applications build and maintain knowledge graphs. 
Synirmos does that by combining extraction of metadata from structural properties of the parsed data (e.g., a repo's structure, or the relative position of chunks in a document, or chapter numbers), extraction of entities and relations, and schema constraints (i.e., graph schemas and vocabularies) on the extractions through ontologies. The structural features rely on use of specialized parsers (e.g., AST parsers for code, specialized folder structure parsers, chunk metadata from chunkers).

Applications can query published records with citations and replay earlier views.

Built-in inputs include plain text, Markdown, local Git history, Python source and selected GitHub issues and pull requests. [Custom parsers](examples/onto_kg/notebooks/custom_parser.ipynb) operate on captured bytes.

## Source-first joint parsing

`synirmos.enrichment.parse_enriched` invokes `parser(source, out)` once on an
explicitly selected input. A source may be a comparison, bounded record stream,
directory listing or captured document. The parser contributes deterministic
entities, relationships, layout metadata and optional passages directly during
reading. Native records use stable source and observation keys and native evidence
locators. Captured documents additionally support verified byte spans. A separate
enrichment pass and a text projection are optional. See the [listing](examples/onto_kg/custom_enrichment.py)
and [layout parser](examples/onto_kg/joint_parser.py). `KnowledgeBase.ingest`
persists one bounded observation with evidence and scope in the existing
GestaltDB transaction. See the [structural graph guide](docs/STRUCTURAL_GRAPH.md).

## Local workspace

`KnowledgeBase.open(path)` opens a trusted, single-owner local directory. Its v2
marker distinguishes the local dataset from legacy and hosted layouts; it is
not an access control. Reads select committed data at a bounded snapshot, and
writes validate graph and history invariants without knowing who the caller is.
Use one writer on a trusted filesystem. Applications choose workspace datasets
before opening them. While the legacy hosted workflow remains, it retains its
existing checks; neither format is silently adopted or converted. See [#241](https://github.com/mylonasc/synirmos/issues/241).

`ingest_text(text, key=...)` captures UTF-8 plain text with proposed visibility.
Validity defaults to first capture. Backdating `valid_from` never backdates
knowledge. A `document(key, at=...)` lookup uses that instant for both source
validity and knowledge. Repeating the same text and validity reuses the original
observation. Different text or validity at an existing key is refused by
`ingest_text`; writing a new key is independent evidence, not replacement. Use
`replace_text(text, key=..., replacing=revision_id)` to replace a local plain-text
revision atomically. It retires only that revision's lexical records and evidence
from the replacement time onward. Older scoped reads remain reproducible, and a
retry cannot overwrite a newer revision. A missing visible key returns `None`;
incomplete reads fail explicitly.

## Ontology without publication

`Ontology.from_dict` and `Ontology.load` create one immutable definition without
an export/manifest round trip, database, model or release activation. Its
`vocabulary` supplies labels, definitions and aliases; `schema` supplies extraction
constraints; `compiled.native` supplies the existing GestaltDB ontology program.
Normal construction uses the existing registry validation and native compiler
internally, not another engine. No source availability is inferred from definition
metadata. Compilation is reused for that object. See [input formats and examples](docs/ONTOLOGY_API.md).
Local structural writes bind the optional `KnowledgeBase.open(ontology=...)`
definition and known parser/configuration identity. `observation` resolves the
exact definition visible at the requested time; loading a new default does not
reinterpret existing observations. This is not an approved ontology activation
in a governed store, nor does it constrain source-derived structural labels.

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
importer. See the [documentation](docs/README.md) for supported workflows.

## Package boundaries

| Package | Responsibility |
| --- | --- |
| `synirmos.workspace` | Ordinary single-owner local workspace (`KnowledgeBase.open`, `ingest`, `ingest_text`, `replace_text`, `cypher`, `sync_index`, `retrieve`) |
| `synirmos.ontology` | Direct definition, structural packs, composition, vocabulary and extraction/native compilation without lifecycle administration |
| `synirmos.pipeline` | Declarative acquisition & context-assisted extraction pipeline (`Pipeline`, no job queue) |
| `synirmos.governance` | Explicit application governance, review journals, approved publication, specialist reasoning contracts, and durable SQLite job dispatch (`Synirmos`, `KnowledgePublisher`, `StagingStore`, `SqliteJobQueue`, `JobDispatcher`) |
| `synirmos.facade` | Governed store/session/publisher implementation re-exported via `synirmos.governance` |
| `synirmos.core` | Validated contracts, primitives, paging, identity, provenance, configuration, budgets, events, ports |
| `synirmos.sources` | Explicit document capture/projections, Git history and bounded GitHub evidence discovery |
| `synirmos.parsing` | Pure shared document parsing, source maps and deterministic chunking |
| `synirmos.context` | Scoped empty/in-memory/graph-backed context selection |
| `synirmos.extraction` | Neutral schema/profile/proposer validation seam, GLiNER adapter and explicit test fakes |
| `synirmos.staging` / `synirmos.resolution` | Durable reviews, qualified identities, reviewed reversible merges |
| `synirmos.processing` | Ontology lifecycle/induction, JERE agent, repository content, topic labeling, enrichment, linking |
| `synirmos.storage` | Temporal graph mapping, persistence, scoped MVCC readers, bounded reasoning, backend capabilities |
| `synirmos.embeddings` | Embedding and search-index contracts, bounded reference search and embedding budgets |
| `synirmos.retrieval` | Graph projections, ranked references, ontology-guided traversal, source citations and snapshots |
| `synirmos.integrations` | Optional adapters for model providers and hybrid search backends |
| `synirmos.platform_integrations` | Provider-neutral hosting contracts and explicit GitLab/Jira placeholders |
| `synirmos.runtime` | Durable journals, checkpoints, temporal replay, reviewed publication/amendments, process workers |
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
  Composed document runs do not restore a shared spending ledger.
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
