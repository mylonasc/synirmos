# Migration guide: ordinary workspaces and explicit governance

Stage S8 ([#163](https://github.com/mylonasc/synirmos/issues/163)) separates
ordinary single-owner knowledge graph construction and retrieval from
application-hosted governance, review journals, and durable job queues without
duplicating storage or extraction logic.

## Old-to-new call table

| Task | Previous API | Ordinary local API (`synirmos`) | Governed / hosted API (`synirmos.governance`) |
| --- | --- | --- | --- |
| Open a store | `Synirmos.open(path)` + `WritePolicy` + `TrustedAccess` | `KnowledgeBase.open(path, ontology=..., embeddings=...)` | `from synirmos.governance import Synirmos, TrustedAccess, WritePolicy` |
| Define an ontology | `OntologyRegistry` → export TTL/JSON → `kg.ontologies.publish(...)` | `Ontology.from_dict(...)`, `Ontology.load(path)`, `Ontology.structural()`, `Ontology.compose(...)` | `kg.ontologies.publish(...)` (immutable release activation) |
| Custom parser / enrichment | `DocumentParser` + storage profile + `WritePolicy` | `parse_enriched(src, parser)` + `kb.ingest(src, parser=...)` | `kg.ingest_document(..., parser=...)` |
| Extract entities & relations | `kg.publisher(staging_path=...)` → `propose` → `ReviewDecision` → `publish` | `kb.ingest(..., pipeline=Pipeline(extractor=..., context="hybrid"))` or `extract(text, ontology.schema, extractor=...)` | `KnowledgePublisher` + `StagingStore` + `ReviewDecision` |
| Replace / withdraw text | Append via `ingest_document` (did not withdraw old text) | `kb.replace_text(text, key=..., replacing=rev_id)` / `kb.withdraw_observation(...)` | `kg.revise_support(...)` (`ReviewedSupportChange`) |
| Native graph inspection | Low-level `GestaltGraphStore.query_local` | `kb.cypher(query, params=...)` (trusted local read-only) | Scoped `Session` reads (`TrustedAccess` + `ReadPoint`) |
| Build / sync hybrid index | `HybridVectorGraphStore.build(...)` + `GraphHybridIndexer` + `BudgetLedger` | `kb.sync_index()` (incremental vector reuse, `kb.index_ready`, `kb.index_status()`) | `HybridVectorGraphStore` pinned to `session.scope` |
| Retrieve agent context | `session.retrieve(...)` or `retrieve_indexed(q, candidates=..., ontology=...)` | `kb.retrieve(q, mode="hybrid"\|"lexical"\|"vector"\|"graph", filters=..., reasoning=True)` → `RetrievalContext` | `session.retrieve(...)` or `retrieve_indexed(...)` |
| Durable job queue & workers | `synirmos.runtime.jobs`, `job_worker`, `extraction_jobs` | Not required (synchronous `Pipeline`, `extract`, `suggest_links`) | `from synirmos.governance import SqliteJobQueue, JobDispatcher, PassageArtifacts` |

## Minimal import and extra boundaries

| Install / Import | Loads | Does **not** require or import |
| --- | --- | --- |
| `import synirmos` | Core contracts, config, logging | `gestaltdb`, `lancedb`, `pyarrow`, `pygit2`, `langchain`, `synirmos.staging`, `synirmos.runtime`, `synirmos.governance` |
| `KnowledgeBase`, `Ontology`, `Pipeline`, `mode="graph"` | GestaltDB graph + pure parsers/extractors | `lancedb`, `pyarrow`, `synirmos.staging`, `synirmos.runtime.jobs`, `synirmos.governance`, SQLite queues |
| `synirmos[rag]` (`mode="lexical"\|"vector"\|"hybrid"`) | `lancedb`, `pyarrow`, incremental LanceDB index | Hosted LLM credentials, PyTorch, job queue |
| `synirmos.governance` queue (`SqliteJobQueue`, `JobDispatcher`) | Stdlib `sqlite3` + Pydantic job contracts | `gestaltdb`, `lancedb`, `pyarrow`, `synirmos.facade` |
| `synirmos[gliner]` / `synirmos[gliner-relex]` | Local CPU/GPU GLiNER extractors | Mandatory for deterministic ingestion or retrieval |
| `synirmos[openai]` / `synirmos[ollama]` | Provider-backed chat & embedding adapters | Mandatory for offline hash embeddings or local workflows |

Ordinary `KnowledgeBase` runs create **zero** SQLite job databases, **zero**
staging `.jsonl` journals, and **zero** `.ttl`/`.policy.json` ontology export
files. Local extracted facts stay `ApprovalStatus.PROPOSED` and are never
silently promoted to `APPROVED`.

`KnowledgeBase` opens the embedded graph directly. The local and hosted APIs
share document projection, byte-backed evidence and storage-level write checks,
not the hosted lifecycle facade. Existing local v1 graphs and index pins retain
their format. Do not point `Synirmos.open` at the workspace or its `graph/`
subdirectory; both are marked as local stores.

For deterministic Git metadata, pass captured `CommitRecord`s by SHA via
`partial(enrich_git_changes, commits=...)`. `Commit.author` is the literal author
name, not an account or person ID; no email or identity decision is published.
The comparisons-only parser keeps its existing output and artifact version.
If adding authors to previously ingested comparisons, use an explicitly new
observation rather than replaying changed metadata under the same revision key.

## Data compatibility and rollback boundaries

- **Format isolation (no silent conversion):** Local workspaces carry a private
  `.synirmos-local-v1` marker paired with `graph/.synirmos-local-v1`.
  `KnowledgeBase.open` refuses to open governed `Synirmos.open` directories,
  and governed hosts never silently widen local proposed records into approved
  facts.
- **LanceDB index schema v4 (`graph-hybrid-v6`):** Index generations are
  rebuildable sidecars under `<workspace>/index/`. Opening an older or
  mismatched generation fails closed with `StaleIndexError`; run
  `kb.sync_index(force_rebuild=True)` to rebuild cleanly from authoritative
  GestaltDB commits.
- **Backup and rollback:** Back up `<workspace>/graph/` (authoritative LMDB)
  and `<workspace>/.synirmos-local-v1` together while closed. Do not mix an
  older `index/` directory with a newer `graph/` backup; delete `index/` and
  run `kb.sync_index()` to reconstruct a consistent generation. To roll back a
  logical generation without deleting files, call `kb.retire_index(gen_id)`.

## Consumer inventory and S9 retirement plan

| Consumer | Route | Status in S8 |
| --- | --- | --- |
| `examples/onto_kg/notebooks/00_quickstart.ipynb`, `custom_parser.ipynb` | Ordinary (`KnowledgeBase`, `Ontology`, `Pipeline`, `parse_enriched`) | Migrated |
| `examples/onto_kg/s0_migrated.py`, `agent_context.py`, `filtered_reasoning.py`, `context_ingestion.py`, `incremental_sync.py`, `multilang_repository.py`, `extract_pipeline.py` | Ordinary (`KnowledgeBase`) | Migrated / shipped |
| `scripts/check_package.py` (installed-wheel smoke) | Ordinary `KnowledgeBase` + neutral contracts + `synirmos.governance` | Migrated |
| `apps/kg-onto-studio-full` (Studio #131, #140) | Governed (`synirmos.governance`: `KnowledgeStore`, `TrustedAccess`, `WritePolicy`, `StagingStore`, `SqliteJobQueue`, `JobDispatcher`, `PassageArtifacts`) | Migrated to `synirmos.governance`; 42/42 tests green |
| `examples/onto_kg/local_job_queue.py`, `job_worker_lifecycle.py`, `queued_passage.py`, `simplified_lifecycle.py` | Governed (`synirmos.governance`) | Migrated to `synirmos.governance` |
| `examples/drammar_sherlock/pipeline.py` | Specialist governed reasoning (`Synirmos`, `RulePack`, `WorldAccessibility`, `EqualityPolicy`, `record_synthesis`) | Retained explicitly on governed opt-in APIs |
| `examples/onto_kg/reference_workloads.py`, `measure_reference.py` | Frozen S0 baseline oracle | Kept until S9 before/after measurement completes |
| Top-level `synirmos.Synirmos`, `KnowledgeStore`, `KnowledgePublisher`, `OntologyGateway`, `Session`, `TrustedAccess`, `PublishedRelease`, `IngestedDocument`, `ValidatedProposal`, `PublicationTrace` | Lazy compatibility exports in `synirmos.__init__` | Slated for removal from top-level `synirmos` in **S9** (import from `synirmos.governance` instead; zero unmanaged consumer dependencies remain) |
