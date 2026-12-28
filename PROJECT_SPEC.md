# Synirmos: project specification

Synirmos is an embedded Python library for building, indexing, and querying
ontology-driven knowledge graphs with verified source evidence. It combines:

- **Source-type and use-case-specific parsers** enriched with structural and
  ontology schema metadata (e.g., code ASTs, repository diffs, directory/heading
  hierarchies, document layout/chunks, and structured record streams);
- **Ontology-informed KG extraction** (joint entity and relation extraction,
  sliced large-vocabulary extractors, bounded agentic extraction loops, and
  conservative entity disambiguation and linking);
- **Advanced graph + hybrid indexing and search** across both ontologies (TBox)
  and knowledge graphs (ABox) with temporal replay and byte-verified citations;
- **Opt-in lifecycle staging** so callers can stage, inspect, and review
  ontology and KG changes before applying them — without multi-user governance,
  authorization policies, or a library-owned job queue.

Built-in inputs include plain text, Markdown, Sphinx RST, local Git history,
Python and TypeScript/JavaScript source, structured PDF/layout documents (via
Docling), OBO 1.4 / OWL / RDF/Turtle ontologies, structured record streams, and
explicitly selected GitHub issues and pull requests.
[Custom parsers](examples/onto_kg/notebooks/custom_parser.ipynb) operate on
captured bytes or native observations without requiring a database or model.

## Source-first joint parsing

`synirmos.enrichment.parse_enriched` invokes `parser(source, out)` once on an
explicitly selected input (a Git comparison, bounded record stream, directory
listing, or captured document). The parser emits deterministic entities,
relationships, layout/schema metadata, and optional passages directly during
reading via `Enricher` or `ParserRegistry`. Native records carry stable source
and observation keys with native evidence locators; captured documents
additionally carry verified UTF-8 byte spans. A separate enrichment pass or flat
text projection is optional. See [custom_enrichment.py](examples/onto_kg/custom_enrichment.py),
[joint_parser.py](examples/onto_kg/joint_parser.py), and the
[structural graph guide](docs/STRUCTURAL_GRAPH.md).

`KnowledgeBase.ingest` and `KnowledgeBase.ingest_many` persist bounded
observations with accumulated supports and provenance in GestaltDB transactions.

## Workspace and opt-in lifecycle staging

`KnowledgeBase.open(path)` (`src/synirmos/workspace/`) is the single graph entry
point for a trusted local workspace directory. Its v2 marker distinguishes the
dataset from legacy v1 and unmarked directories; it is not an access control.
Reads select committed data through a pinned neutral `ReadView` snapshot, and
writes validate graph, profile, evidence, and history invariants without caller
principals or write policies. Applications needing multi-tenant isolation select
or prepare separate datasets outside Synirmos before opening them. Legacy v1
workspaces are refused without modifying existing data. See
[#241](https://github.com/mylonasc/synirmos/issues/241) and
[docs/MIGRATION.md](docs/MIGRATION.md).

- **Ordinary text, document, and resumable ingestion:** `ingest_text(text, key=...)`
  captures UTF-8 text with idempotent redelivery and atomic revision replacement
  via `replace_text(text, key=..., replacing=revision_id)` (retiring only the
  superseded revision's lexical projection while preserving historical reads).
  `document(key, at=...)` and `observation(source_instance, revision_id, at=...)`
  read pinned observations; `withdraw_observation` retires one observation's
  supports and only facts left unsupported. Large batch and Docling PDF runs use
  `ingest_batches_async`, `ingest_docling_async`, and `ingest_docling_resumable`
  with durable local checkpoints (`IngestCheckpointStore`) and non-blocking
  concurrent reads.
- **Opt-in KG and ontology staging:** Ordinary runs never create staging
  journals or ontology release exports. When staged review is desired,
  `kb.staging(path, ...)` opens `KnowledgeStaging` (`StagingStore`) to
  `propose` → `stage` → `review` → `apply` KG candidates atomically;
  `kb.publish_ontology`, `kb.select_ontology`, `kb.stage_ontology_induction`,
  and `kb.apply_ontology_induction` manage immutable versioned ontology releases
  and quote-grounded vocabulary evolution; and `kb.read_view`, `kb.reasoning`,
  `publish_rule_pack`, `publish_world_accessibility`, `merge_entities` /
  `unmerge_entities`, `record_synthesis` / `retract_synthesis`, and
  `revise_support` expose bounded reasoning and reversible audited graph
  amendments directly on `KnowledgeBase`.

## Ontologies at small and large scale

`Ontology.from_dict` and `Ontology.load` (dict/JSON, RDF/Turtle, OWL, and
streaming OBO 1.4) construct one immutable definition without requiring a
database, model, or release export. `Ontology.structural` and `Ontology.compose`
combine structural code/doc/Git packs with domain vocabularies. `vocabulary`
supplies labels, definitions, and aliases; `schema` supplies extraction
constraints; `compiled.native` supplies the GestaltDB ontology program. See
[docs/ONTOLOGY_API.md](docs/ONTOLOGY_API.md).

Local observations bind the active `Ontology` fingerprint (chunking multi-MiB
definitions into SHA-256-verified `LocalOntologyDefinitionChunk` nodes) so
reopening with a newer default never reinterprets prior observations. For large
open-world ontologies, `kb.sync_ontology_index()` builds a standalone
`OntologyHybridIndex` (BM25 + vector TBox search decoupled from GestaltDB
commits), and `HybridOntologySelector` slices relevant classes and predicates
per passage before extraction.

## Core capabilities

1. **Ontology-informed KG construction.** Structural parsers (`Python`,
   `TypeScript/JavaScript`, `Markdown`, `Sphinx RST`, `Git`, `Docling`, and
   custom `Enricher` adapters) emit deterministic structure and owned passages.
   Declarative `Pipeline(extractor=..., context=...)` couples passages with
   schema-constrained extractors (`GLiNER`, `GLiNER-RelEx`, sliced large-ontology
   extractors, JERE, and bounded LangGraph `AgenticLoopExtractor`), prior-context
   reuse (`none`, `structural`, `graph`, `hybrid`), and conservative entity
   disambiguation/linking — all preserving source identity, verified evidence,
   and observation time.
2. **Hybrid + graph indexing, search, and agent context.** `kb.sync_index()`
   incrementally synchronizes a dataset-bound LanceDB sidecar (vector reuse on
   unchanged records, adaptive exact/ANN search, crash-safe atomic pin
   publication, and logical index retirement/pruning). `kb.retrieve(...)`
   unifies `lexical` (BM25), `vector`, `hybrid` (RRF), and `graph` modes with
   SQL metadata prefilters (`filters`, `seed_filters`), subclass/type selection,
   and bounded ontology reasoning into a cited `RetrievalContext`. `kb.subgraph`
   provides deterministic cursor-paginated slices, `kb.search_service()` unifies
   read-only TBox+ABox search (`KnowledgeSearchService`), `kb.cypher(...)`
   exposes trusted local graph queries, and `synirmos.integrations.qa_agent`
   provides read-only bounded ReAct QA tools.
3. **Staged ontology and KG evolution.** Callers can stage KG extraction
   proposals before committing them, run quote-grounded corpus ontology
   induction into staged drafts before activating a new immutable release, and
   record reversible `ReviewedSameAs` merges or cross-passage syntheses without
   rewriting observed evidence. Historical snapshots retain their original
   ontology and data interpretation.

These capabilities compose cleanly but remain independently usable: documents
need no repository identity, deterministic parsing needs no model, and graph
reads need no embeddings or agent. See [docs/README.md](docs/README.md).

## Package boundaries

| Package / Module | Responsibility |
| --- | --- |
| `synirmos.workspace` | Single workspace package (`kb.py` coordinator split by concern: `ingest`, `documents`, `retrieval`, `lifecycle`, `reasoning`, `models`) |
| `synirmos.ontology` | Direct `Ontology` authoring, OBO/OWL/RDF loading, structural packs, composition, vocabulary, and extraction/native compilation |
| `synirmos.pipeline` | Declarative acquisition and context-assisted extraction pipeline (`Pipeline`, no job queue) |
| `synirmos.enrichment` / `synirmos.resumable` | Pure `Enricher` / `parse_enriched` / `ParserRegistry` entry points and resumable async/Docling checkpointed ingestion |
| `synirmos.core` | Validated contracts, neutral `ReadView`, primitives, paging, identity, provenance, configuration, budgets, logging, events, ports |
| `synirmos.sources` | Explicit document capture/projections, Git history, and bounded GitHub evidence discovery |
| `synirmos.parsing` | Pure shared document/code/Git parsing, source maps, structural ontology packs, and deterministic chunking |
| `synirmos.context` | Pinned empty, in-memory, and graph-backed context selection |
| `synirmos.extraction` | Neutral schema/profile/proposer validation seam, GLiNER / GLiNER-RelEx adapters, ontology slicing, prior context, and test fakes |
| `synirmos.staging` / `synirmos.resolution` | Opt-in KG proposal staging (`StagingStore`, `KnowledgeStaging`), entity disambiguation/linking, qualified identities, reversible merges |
| `synirmos.processing` | Ontology compilation/OBO/OWL/induction/TBox hybrid index, JERE & LangGraph `AgenticLoopExtractor`, search tools, linking |
| `synirmos.storage` | Temporal graph mapping, persistence, pinned MVCC `ReadView` readers, incremental index sync, bounded point/range/epistemic reasoning |
| `synirmos.embeddings` | Embedding and hybrid-index contracts, budgets, and deterministic `HashEmbeddings` |
| `synirmos.retrieval` | Unified `RetrievalContext`, SQL filter pushdown, subgraph pagination, bounded reasoning, TBox+ABox `KnowledgeSearchService`, citations |
| `synirmos.integrations` | Optional adapters for OpenAI/Ollama providers, Docling PDF conversion, LanceDB hybrid search, and read-only `qa_agent` |
| `synirmos.runtime` | Atomic staged publication, support revisions, reversible entity merges, and cross-passage synthesis |

The core depends on neither providers nor outer layers. Implementation modules
use canonical domain-package imports rather than legacy flat aliases. Retired
modules (`repo_history`, `synirmos.facade`, `synirmos.governance`,
`storage/write_policy.py`, and the library-owned SQLite job queue) are
intentionally no longer part of `synirmos`.

GestaltDB is the current embedded graph backend, LanceDB the optional
lexical/vector index, and GitHub the current work-item provider.

## Configuration, examples, and host applications

`load_config(path)` requires a caller-supplied TOML file; `configs/repository.toml`
is documentation, not an installation-time dependency. Applications own checkout
locations, credentials, caches, output paths, and network consent.

Executable examples (`examples/onto_kg/` including 24 offline notebooks and
commit-pinned repository intelligence `repo_demo*.py`, `examples/drammar_sherlock/`,
and `examples/plant_ontology/`) and standalone apps (`apps/kg-onto-studio-full/`
which owns the durable SQLite job queue, `apps/kg-studio/`, and
`apps/repo_intelligence/`) are separate consumers of the installed library.
Library tests under `tests/` use synthetic inputs and do not read example files.
Examples and apps are excluded from both wheels and source distributions.

## Evidence and temporal semantics

- Keep source evidence, normalized events, and derived analysis distinct.
- Source validity, capture observation, justified `info_horizon`, and DB commit
  time are separate clocks. Neutral capture defaults knowledge to observation;
  earlier availability requires explicit verified evidence.
- Replay events deterministically and never use post-horizon information for an
  earlier decision.
- Preserve provenance and evidence IDs on derived results and graph writes.
  Corrections and withdrawals append versions rather than overwriting history.
- Missing ancestry, unavailable historical revisions, unsupported content,
  exhausted budgets, and truncated results surface as explicit coverage gaps.
- Resumable local ingest checkpoints (`IngestCheckpointStore`) and opt-in
  staging journals (`StagingStore`) verify prefixes and avoid duplicate
  assertions on retry.
- Temporal cutoffs (`ReadPoint`), query/metadata filters, and pinned `ReadView`
  bounds apply **before** ranking and traversal to records, endpoints, and
  evidence. Missing or stale historical snapshots/indexes fail explicitly and
  never silently fall back to current data.
- Agents propose; validation, staging/review, and resolution decide; storage
  persists. Names are not canonical entity identity, native equality never
  approves physical merges, `ReviewedSameAs` equivalence bridging is strictly
  opt-in (`include_equivalence=True`), and distinct supports survive replay.

## Safety, non-goals, and limits

Repository and document content is untrusted data. Parse source code without
importing or executing it, and never run indexed hooks, builds, or document
commands. Git fetch/clone, Docling conversion, and remote LLM/GitHub requests
are explicit operations; cached evidence replays offline. Never mutate remote
work items or persist credentials in evidence files.

Explicit non-goals for the core library: multi-user authentication, ACL/policy
enforcement, hosted multi-tenant facades, full OWL/SHACL reasoning, autonomous
unreviewed publication, and library-owned distributed or SQLite job queues
(host applications own scheduling and multi-user isolation).

## Development and quality contract

The distribution and import namespace are both `synirmos`. `uv` manages the
packaged project, build backend, Python selection, development dependencies, and
committed `uv.lock`. Build with `uv build`. Python 3.11–3.13 are tested in CI.

`uv run python scripts/check.py` is the shared local/pre-push/CI entry point:
Ruff lint and formatting (McCabe complexity cap 30), library tests with a 90%
combined statement/branch coverage floor, example and notebook regressions
(`examples/onto_kg/tests`, `examples/drammar_sherlock/tests`), Radon metrics,
distribution builds, and an isolated installed-wheel smoke test.
[GitHub Actions](.github/workflows/quality.yml) runs `scripts/check.py` across
Python 3.11–3.13 alongside dedicated `kg-onto-studio-full` and
`repo-intelligence` CI jobs, and uploads reports under `reports/`.
