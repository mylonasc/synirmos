# Migration guide: unified `KnowledgeBase` and retired governance/authorization

[#241](https://github.com/mylonasc/synirmos/issues/241) retires hosted
governance, caller authorization, and the library-owned SQLite job queue from
Synirmos, making **`KnowledgeBase`** the single supported graph entry point for
both direct KG workflows and opt-in staged lifecycle workflows.

## Prepared ingestion (#270)

S4 reuses authenticated endpoints during support merging and withdrawal. Existing
workspaces need no data migration or index rebuild.

Existing `KnowledgeBase.ingest` calls and stores need no migration. All physical
groups of an observation now share one LMDB transaction: a late admission or write
error rolls back that observation. Successful groups remain individually addressable
in temporal history. Chunked ontology binding and prior observations are separate.

For `ingest` and `ingest_many`, keep `limits` as the aggregate neutral observation
budget. Optionally tighten individual commit caps with `batch_limits`, e.g.
`limits=WriteLimits.for_large_document(), batch_limits=WriteLimits(max_records=128)`.
These are record and serialized payload limits, not process memory limits.

`kb.ingest_many(sources, workers=4)` overlaps built-in parsing. The default
`workers=1` retains sequential execution. For parallel custom registries, fallback
parsers or independent pipeline extraction, set `parallel_callbacks=True` only
when the callbacks and their dependencies tolerate concurrent, speculative calls.
Graph/hybrid prior selection and extraction always run in order. A failure leaves
the preceding successful observations committed; later requests may already incur
provider charges. `cancel_event` stops publication cooperatively and waits for
running callbacks to return.

Parallel mode reserves `max_in_flight` equal slots (default: worker count) from
`max_in_flight_bytes` (64 MiB by default). Each slot must fit the captured bytes,
revision JSON and prepared result JSON. This bounds queued payloads, not parser
scratch memory or provider allocations. For larger documents reduce the window
or increase its byte budget.

Opt into two-pass corpus ingestion with `kb.ingest_many(sources, pipeline=..., strategy="corpus")`
(requires `pipeline.context` in `{"none", "structural"}` and workspace embeddings).
Pass one gives extracted mentions revision- and passage-scoped identities so
homonyms survive without name-based merging, while explicit `source_id` values
still merge deterministically. Pass two pins the post-publication commit, syncs
the ABox index once, and returns suggestion-only `report.corpus_links` plus a
compact `report.corpus_manifest` (retry pass two after transient index/linking
errors via `kb.link_corpus(err.manifest)` without re-running extraction).
See [examples/onto_kg/corpus_linking.py](../examples/onto_kg/corpus_linking.py).

## Old-to-new call table

| Task | Previous API (retired) | Current API (`synirmos`) |
| --- | --- | --- |
| Open a store | `Synirmos.open(path)` + `WritePolicy` + `TrustedAccess` | `KnowledgeBase.open(path, ontology=..., embeddings=...)` |
| Define an ontology | `OntologyRegistry` → export TTL/JSON → `kg.ontologies.publish(...)` | `Ontology.from_dict(...)`, `Ontology.load(path)`, `Ontology.structural()`, `Ontology.compose(...)`, or `kb.publish_ontology(...)` |
| Stage ontology evolution | `run_induction(..., scope=GraphScope(...))` + `publish_induced_release(..., policy=WritePolicy(...))` | `kb.stage_ontology_induction(...)` → `kb.apply_ontology_induction(...)` |
| Custom parser / enrichment | `DocumentParser` + storage profile + `WritePolicy` | `parse_enriched(src, parser)` + `kb.ingest(src, parser=...)`, or `kb.ingest_document(..., parser=...)` |
| Direct extraction | `kg.publisher(...)` → `propose` → `ReviewDecision` → `publish` | `kb.ingest(..., pipeline=Pipeline(extractor=..., context="hybrid"))` or `extract(text, ontology.schema, extractor=...)` |
| Stage KG changes before applying | `kg.publisher(ontology=..., policy=..., staging_path=...)` | `staging = kb.staging(staging_path, release=...)` → `staging.propose(...)` → `staging.stage(...)` → `staging.apply(..., decision=ReviewDecision(...))` |
| Replace / withdraw text | Append via `ingest_document` | `kb.replace_text(text, key=..., replacing=rev_id)` / `kb.withdraw_observation(...)` / `kb.revise_support(...)` |
| Native graph inspection & pinned reads | Scoped `Session` (`TrustedAccess` + `ScopeGrant` + `GraphScope`) | `kb.cypher(query, params=...)` or `with kb.read_view(...) as session:` (`ReadView`) |
| Bounded Datalog & modal reasoning | `session.reasoning(...)` + `kg.publish_rule_pack(..., policy=...)` | `kb.publish_rule_pack(...)`, `kb.publish_world_accessibility(...)`, `kb.reasoning(session, ...)` |
| Reversible entity merges / synthesis | `kg.merge_entities(..., policy=...)` / `kg.record_synthesis(..., policy=...)` | `kb.merge_entities(...)`, `kb.unmerge_entities(...)`, `kb.record_synthesis(...)`, `kb.retract_synthesis(...)` |
| Build / sync hybrid index | `HybridVectorGraphStore.build(GraphScope, ...)` | `kb.sync_index()` (incremental vector reuse, dataset-bound pins, `kb.index_ready`, `kb.index_status()`) |
| Retrieve agent context | `session.retrieve(...)` or `retrieve_indexed(...)` | `kb.retrieve(q, mode="hybrid"\|"lexical"\|"vector"\|"graph", filters=..., reasoning=True)` → `RetrievalContext` |
| Equivalence bridges in indexed search (#239) | Implicit `ReviewedSameAs` projection in shared search | Opt-in `GraphHybridIndexer(..., include_equivalence=True)` + `retrieve_indexed(..., include_equivalence=True)` (off by default) |
| Durable SQLite job queue & workers | `synirmos.governance.SqliteJobQueue` / `JobDispatcher` / `PassageArtifacts` | Moved out of the library into host applications (see `apps/kg-onto-studio-full/src/kg_onto_studio_full/job_runtime/`) |

## Removed APIs (intentional breaking changes in #241)

- **Modules removed from `synirmos`:** `synirmos.governance`, `synirmos.facade`,
  `synirmos.storage.write_policy`, `synirmos.runtime.jobs`,
  `synirmos.runtime.job_worker`, `synirmos.runtime.extraction_jobs`.
- **Contracts removed:** `TrustedAccess`, `ScopeGrant`, `ScopeRequest`,
  `GraphScope`, `WritePolicy`, `WritePolicyError`, `Synirmos`, `KnowledgeStore`,
  `KnowledgePublisher`, `OntologyGateway`, `Session`, `scoped_session`.
- **Neutral read/write contracts:** All reads use `ReadView(snapshot=..., limits=...)`
  (`synirmos.core.graph.ReadView`), and `GestaltGraphStore.writer(profile=...)`
  enforces profile, schema, endpoint, history, byte, and exact-version invariants
  without caller principals or authorization metadata.

## Minimal import and extra boundaries

| Install / Import | Loads | Does **not** require or import |
| --- | --- | --- |
| `import synirmos` | Core contracts, config, logging | `gestaltdb`, `lancedb`, `pyarrow`, `pygit2`, `langchain`, `synirmos.staging`, `synirmos.runtime` |
| `KnowledgeBase`, `Ontology`, `Pipeline`, `mode="graph"` | GestaltDB graph + pure parsers/extractors | `lancedb`, `pyarrow`, `synirmos.staging`, `synirmos.runtime` |
| `synirmos[rag]` (`mode="lexical"\|"vector"\|"hybrid"`) | `lancedb`, `pyarrow`, incremental LanceDB index | Hosted LLM credentials, PyTorch |
| `synirmos.staging` (`KnowledgeStaging`, `StagingStore`) | Opt-in external JSONL staging ledger | Required for ordinary `KnowledgeBase` ingestion or retrieval |
| `synirmos[gliner]` / `synirmos[gliner-relex]` | Local CPU/GPU GLiNER extractors | Mandatory for deterministic ingestion or retrieval |
| `synirmos[openai]` / `synirmos[ollama]` | Provider-backed chat & embedding adapters | Mandatory for offline hash embeddings or local workflows |

Ordinary `KnowledgeBase` runs create **zero** staging `.jsonl` journals and
**zero** `.ttl`/`.policy.json` ontology export files. When opt-in staging is
used (`kb.staging(path)`), unapproved proposals live exclusively in the external
staging ledger until `staging.apply(...)` commits them atomically into the graph,
so unpublished drafts never leak into graph queries, traversal, reasoning, or
hybrid search indexes.

## Data compatibility and rollback boundaries

- **Format isolation (no silent conversion):** Local workspaces pair
  `.synirmos-local-v2` with `graph/.synirmos-local-v2`. `KnowledgeBase.open`
  refuses legacy v1 workspaces and unmarked directories without touching
  existing data. Rebuild from sources in a new directory rather than converting
  in place.
- **LanceDB index schema v4 (`graph-hybrid-v6`):** Index generations are
  rebuildable sidecars under `<workspace>/index/` pinned to `database_id` and
  `read_view_recipe`. Opening an older, recipe-mismatched, or copied generation
  from another dataset fails with `StaleIndexError`; run
  `kb.sync_index(force_rebuild=True)` to rebuild cleanly from authoritative
  GestaltDB commits.
- **Backup and rollback:** Back up `<workspace>/graph/` (authoritative LMDB)
  and `<workspace>/.synirmos-local-v2` together while closed. Do not mix an
  older `index/` directory with a newer `graph/` backup; delete `index/` and
  run `kb.sync_index()` to reconstruct a consistent generation. To roll back a
  logical generation without deleting files, call `kb.retire_index(gen_id)`.
