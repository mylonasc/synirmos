# Changelog

Notable changes to Synirmos are recorded here. Unreleased changes are not yet
available on PyPI.

## [Unreleased]

## [0.8.0] - 2027-01-02

### Added

- **Structured synchronous progress reporting (#273, #278):**
  - Added immutable, JSON-serializable `ProgressUpdate` (with `.to_dict()` and
    `.fraction`), `ProgressOperation`, `ProgressPhase`, and `ProgressCallback`
    (lazily exported from `synirmos`).
  - Added optional `on_progress=` (and cooperative `cancel_event=`) across
    `KnowledgeBase.ingest_many(..., total=...)`, `ingest(...)`,
    `ingest_text(...)`, `replace_text(...)`, `sync_index(...)`,
    `sync_ontology_index(...)`, and `link_corpus(...)`, with automatic `Sized`
    detection, zero overhead when omitted, and a guarantee that callbacks are
    never invoked while holding `KnowledgeBase._write_lock`.
  - Added `on_progress=` and CLI `--progress` streaming to `stderr` in
    `examples/onto_kg/repo_demo.py`, plus `docs/PROGRESS_REPORTING.md`.
- **Bounded parallel document preparation & atomic temporal grouping (#270 S2/S3, #274, #275):**
  - Added optional `batch_limits=` on `KnowledgeBase.ingest(...)` and
    `ingest_many(...)` to bound per-commit temporal groups while sharing one
    atomic LMDB transaction per observation.
  - Added bounded parallel preparation (`workers`, `max_in_flight`,
    `max_in_flight_bytes`, `parallel_callbacks`, `cancel_event`) on
    `KnowledgeBase.ingest_many(...)` with ordered publication, preserving
    sequential semantics by default and keeping graph/hybrid prior context
    strictly ordered.
- **Opt-in two-pass corpus ingestion and cross-document linking (#270 S5, #279):**
  - Added `strategy="corpus"` on `KnowledgeBase.ingest_many(...)` and retryable
    `KnowledgeBase.link_corpus(manifest, ...)` with revision- and
    passage-scoped mention identities, compact `CorpusManifest`, pinned ABox
    index barrier with drift detection, suggestion-only `CorpusLinkSuggestion`
    output (zero automatic merges), and offline example
    `examples/onto_kg/corpus_linking.py`.

### Performance

- **Prepare-once observation writes & support endpoint reuse (#270 S1/S4, #248, #254, #265, #272, #277):**
  - Moved native write preparation, preflight oversize rejection, and group
    publication into `GestaltGraphWriter.write_packed(...)` to prepare each
    record once per write (`seed_probe` 2×500 median `2.209 → 1.731 s`;
    stamps `8,018 → 4,009`, entity builds `24,054 → 8,018`, version ID
    derivations `42,094 → 8,018`).
  - Reused authenticated endpoint rows across edge pages during pinned support
    resolution in `storage/local_supports.py`, reducing reader audits by
    33–40% on overlap workloads (`support_overlap_probe`).
  - Added offline diagnostic probes under `scripts/experiments/`
    (`write_admission_probe.py`, `seed_probe.py`, `parallel_ingest_probe.py`,
    `support_overlap_probe.py`).

### Fixed

- Fixed `_project_property_item()` in
  `synirmos.processing.ontology.hybrid_index` to read `DatatypeProperty.kind`
  instead of `.value`, unblocking `sync_ontology_index()` on ontologies with
  datatype attributes such as `Ontology.structural()` (#276).

## [0.7.6] - 2027-01-02

### Performance

- Meet the `< 50 ms` p50 warm retrieval SLO at 100,000 domain records (#231) and
  eliminate quadratic write-batch packing (#254):
  - Cache verified read-only sealed `LanceDBHybridIndex` table handles in a
    bounded LRU validated against raw `generation.json` / readiness-tag bytes
    and `_versions` / `_indices` stat metadata (fail-closed on any tamper or
    retirement), and build LanceDB BTREE scalar indexes on `col_source_id` and
    `col_target_id` for ABox generations.
  - Parallelize independent read-only LanceDB queries along a strict
    deadlock-free DAG: lexical+vector legs in hybrid search, multi-channel seed
    queries (`chunk`/`entity`/`relation`), hop-1 outgoing+incoming edge
    lookups, and TBox candidate search overlapped with ABox `search_graph()`
    inside `search_context()`.
  - Verify `commit_horizon` atomically inside `open_candidates_pinned()` (one
    GestaltDB MVCC snapshot open instead of two) and skip the redundant
    `index_status()` open in `search_context()` when a pin file is present.
  - Cache canonical record bytes and schema/scope/artifact fingerprints with
    automatic invalidation on `ContractModel.model_copy(update=...)`, make
    `PreparedPages.base` lazy for single-page reads, construct materialized
    `EntityRecord` / `RelationshipRecord` directly from validated
    `StoredWrite` fields, and remove generator allocations from
    `_is_strict_json()`.
  - Replace O(B²) per-item batch re-serialization in `iter_write_batches()`
    with exact O(B) incremental neutral and native-encoded byte sizing.
- Measured on GestaltDB `0.18.7` (CPython 3.11.14, LMDB, catalog off):
  - Full 100k-domain-record botanical fixture (50,000 specimens, full
    1,659-class Plant Ontology, 100×500-specimen commits, 4 GiB LMDB):
    warm `search_graph` p50 **86.55 → 47.47 ms** ANN / **49.87 ms** exact
    (`p95 53.38 / 56.62 ms`), warm `search_context` p50 **107.20 → 48.84 ms**
    ANN / **51.37 ms** exact (`p95 53.69 / 52.96 ms`), ABox `sync_index`
    **83.16 → 65.87 s** exact / **66.53 s** ANN.
  - 1,000-specimen `abox_hydration_probe` (7 repeats): `search_graph`
    **49.29 → 33.20 ms**, `search_context` **56.73 → 33.20 ms**.

## [0.7.5] - 2027-01-02

### Performance

- Require GestaltDB `0.18.7` (`gestaltdb[lmdb,arrow]>=0.18.7,<0.19`) across
  Synirmos and both Studio apps, adopting MVCC-sequence-pinned snapshot
  descriptor/metadata reuse (`mylonasc/gestaltdb#636`), write-propagated LMDB
  horizon/prefix verification (`mylonasc/gestaltdb#641`, `#630`), and writer
  targeted destination/metadata reads. No snapshot migration is required.
- Avoid rebuilding `StoredWrite.native()` / `entity()` during `_verify_version`
  for digest-stamped records, add a strict-JSON fast path in `canonical_json`,
  borrow immutable `MappingProxyType` audit tables directly in
  `GestaltScopedReader._audit_intents()`, and batch seed-channel hydration in
  `retrieve_local()` (#231, #248, #250, #254).
- Measured on published GestaltDB `0.18.7` (CPython 3.11.14, LMDB, catalog off):
  - Full 100k-domain-record botanical fixture (50,000 specimens, full 1,659-class
    Plant Ontology, 101 ~2,004-version commits): fresh seeding **1,509.2 →
    157.32 s** (9.6× faster, `635.6` domain records/s), ABox index build
    **106.28 → 83.16 s**, warm `search_graph` p50 **1,172.92 → 86.55 ms**
    (13.5× vs `0.18.5`, 50× vs `0.18.3`), warm `search_context` p50
    **1,209.33 → 107.20 ms** (11.3× vs `0.18.5`).
  - `write_admission_probe` (512-version prior commit): `wide-new`
    **22.79 → 3.67 ms** (514 → 2 decodes), `wide-existing` **25.07 → 3.94 ms**
    (514 → 3 decodes); `ingest_history_probe` `wide-update` **27.08 → 8.51 ms**
    (270 → 15 decodes); 1,000-specimen `abox_hydration_probe` `search_graph`
    **76.33 → 49.29 ms**.
- Require GestaltDB `0.18.6` across Synirmos and the bundled apps. Its LMDB
  write path avoids repeated retry-ID history scans when index coverage can
  be verified; otherwise it retains canonical verification. No snapshot
  migration is required ([GestaltDB #627](https://github.com/mylonasc/gestaltdb/issues/627)).
- In three matched `langchain-ollie` builds per version, median end-to-end
  ingestion dropped from 99.71 s to 87.70 s; separate profiles recorded
  6,903 → 0 strict retry-miss history visits (#250).

## [0.7.4] - 2027-01-01

### Performance

- Require GestaltDB `0.18.5` (`gestaltdb[lmdb,arrow]>=0.18.5,<0.19`), which
  skips full-commit decoding of verified assertion-only horizon commits in
  `open_temporal_view()` on unchanged verifiable MVCC snapshots (#250, #231,
  #248; `mylonasc/gestaltdb#630`).
- On the 1,000-specimen botanical ABox hydration probe, warm
  `open_temporal_view()` drops from `18.97 → 0.23 ms` (82× faster), total
  version decodes drop from `318 → 118` (exact 1:1 with hydrated audit records,
  zero wasted decodes), native `copy_payload` drops from `4 → 0`, and unified
  `search_context` median improves from `120.96 → 114.35 ms`.
- On the ingestion history probe, `wide-update` drops from `36.70 ms`
  (`526` decodes) to `29.83 ms` (`270` decodes, -18.7% default; `30.92 ms` /
  `270` decodes with the opt-in writer catalog).

## [0.7.3] - 2027-01-01

### Performance

- Require GestaltDB `0.18.4` (`gestaltdb[lmdb,arrow]>=0.18.4,<0.19`), picking up
  targeted single-version snapshot decoding, MVCC sequence-verified view-prefix
  reuse, and faster detached payload cloning (#250, #231, #248).
- Batch write-admission destination and relationship-endpoint history lookups via
  `iter_node_versions_batch` / `iter_edge_versions_batch` in
  `GestaltGraphWriter` (`_Admission.prefetch_destinations`), reducing wide-update
  ingestion median by 24.0% (`48.29 → 36.70 ms`, `783 → 526` decodes) and
  deep-update ingestion median by 29.7% default (`26.35 → 18.52 ms`,
  `347 → 182` decodes) and 43.9% with the opt-in writer catalog (`18.09 →
  10.15 ms`, `186 → 21` decodes) (#250, #248, #254).
- Batch targeted entity, relationship, directed peer, and evidence history
  lookups via `iter_node_versions_batch` / `iter_edge_versions_batch` in
  `GestaltScopedReader` and `range_reads`, replacing the 0.7.2 per-id
  commit-locality workaround and cutting 1,000-specimen warm ABox hydration
  median by 40.0% (`176.19 → 105.67 ms`, `2,026 → 318` decodes, `118 → 4`
  payload copies) and unified search by 35.3% (`186.97 → 120.96 ms`) (#231).

## [0.7.2] - 2027-01-01

### Performance

- Require GestaltDB 0.18.3 and use its validated metadata-only commit accessor
  for write admission (#250, #248, #252). The experimental writer catalog
  remains off by default.
- Avoid copying unused commit payloads in read-side search readiness checks
  (`current_commit`) and read-side audit metadata lookups (`_audit_intents`),
  and add an offline botanical ABox hydration probe (#231, #253, #257).
- Support bounded same-pin ABox indexing across graphs exceeding
  `LOCAL_RETRIEVAL_READ_LIMITS.max_results` (100,000 records) without raising
  default caps or recomputing full discovery per page (`PreparedPages` active
  continuation reuse on `GestaltScopedReader.read()`, streaming SHA-256
  projection fingerprinting, and `prepare_items()` in `run_incremental_sync`),
  and remove a quadratic `set(by_id)` rebuild in `with_visible_evidence()`
  (#255, #256).
- Resolve targeted `direction="any"` relationships together with their evidence
  and endpoints in commit-local groups inside `GestaltScopedReader.read()`,
  cutting 100k exact-index warm hydration median by 34.8% (3,299.93 →
  2,151.70 ms) and cold commit decodes from 29 to 19 (#231, #257).

## [0.7.1] - 2026-12-30

### Performance

- Overlapping observations reuse one pinned temporal view for support merging
  rather than opening it twice (#249). Read and write audits no longer copy
  version payloads when they only need validated commit metadata (#248, #231).
- Added a reproducible [cross-version ingestion probe](docs/READ_PATH_PERFORMANCE.md#ingestion-history-probe-250).
  On GestaltDB 0.18.2, the measured one-File update after a 128-File seed dropped
  from 98.32 ms to 65.38 ms. The GestaltDB dependency range is unchanged.

### Breaking Changes (Governance & Authorization Phase-Out, #241, #239)

- See [the migration guide](docs/MIGRATION.md) before upgrading an existing
  governed or v1 workspace. These architecture changes landed on `main` after
  0.7.0 and are included in this release.
- **Retired hosted governance & authorization stack (#241):** Removed
  `synirmos.governance`, `synirmos.facade` (`Synirmos`, `KnowledgeStore`,
  `KnowledgePublisher`, `OntologyGateway`, `Session`, `TrustedAccess`),
  `synirmos.storage.write_policy` (`WritePolicy`, `WritePolicyError`),
  `ScopeGrant`, `ScopeRequest`, `GraphScope`, and `scoped_session`.
  `KnowledgeBase` is now the single supported graph entry point, all reads use
  neutral `ReadView(snapshot, limits)`, and `GestaltGraphStore.writer(profile=...)`
  validates graph/profile/history/endpoint invariants without caller principals
  or authorization metadata. Local workspace v2 refuses legacy v1 and unmarked
  directories without modification.
- **Moved SQLite job queue into Studio (#241):** Moved `SqliteJobQueue`,
  `JobDispatcher`, `PassageArtifacts`, and `PassageJobHandlers` out of
  `synirmos.runtime` into `apps/kg-onto-studio-full/src/kg_onto_studio_full/job_runtime/`.
- **Opt-in lifecycle staging & reasoning directly over `KnowledgeBase`:**
  Added policy-free `kb.staging(...)` (`synirmos.staging.KnowledgeStaging`),
  `kb.ingest_document(...)`, `kb.publish_ontology(...)`, `kb.select_ontology(...)`,
  `kb.stage_ontology_induction(...)`, `kb.apply_ontology_induction(...)`,
  `kb.read_view(...)`, `kb.reasoning(...)`, `kb.publish_rule_pack(...)`,
  `kb.publish_world_accessibility(...)`, `kb.merge_entities(...)` /
  `kb.unmerge_entities(...)`, `kb.record_synthesis(...)` /
  `kb.retract_synthesis(...)`, and `kb.revise_support(...)`. Freed ontology
  induction, point reasoning, rolling discourse context, and indexed retrieval
  from `GraphScope` / `ApprovalStatus.APPROVED` gates.
- **Isolated `ReviewedSameAs` equivalence projection (#239):** Ordinary shared
  search projection and traversal no longer consult `ReviewedSameAs` by default;
  pass `include_equivalence=True` on `GraphHybridIndexer` and `retrieve_indexed`
  when opting into reversible entity equivalence bridging.
- **Dataset- and recipe-bound index pins:** Local LanceDB index sidecars verify
  both `database_id` and `read_view_recipe` on status checks, fast no-op sync,
  and retrieval, refusing copied or recipe-mismatched sidecars cleanly.

## [0.7.0] - 2026-12-27

### Breaking Changes (Priority Architecture Simplification, Epic #154)

- **Top-level governance exports moved to `synirmos.governance` (#163, #164):**
  `Synirmos`, `KnowledgeStore`, `KnowledgePublisher`, `OntologyGateway`,
  `Session`, `TrustedAccess`, `PublishedRelease`, `IngestedDocument`,
  `ValidatedProposal`, and `PublicationTrace` are no longer exported from
  top-level `synirmos`. Import them from `synirmos.governance` alongside
  `WritePolicy`, `StagingStore`, `ReviewDecision`, `SqliteJobQueue`,
  `JobDispatcher`, and `PassageArtifacts`. Top-level `synirmos` now exposes
  the ordinary workflow (`KnowledgeBase`, `Ontology`, `Pipeline`,
  `RetrievalContext`) plus neutral config/logging helpers. See
  `docs/MIGRATION.md`.
- **Store format & index schema boundaries (no silent conversion):**
  Local workspaces created by `KnowledgeBase.open` carry a `.synirmos-local-v1`
  marker and refuse governed `Synirmos.open` stores or non-empty directories
  without modifying existing data. LanceDB hybrid generations use schema v4
  (`graph-hybrid-v6`) with typed scalar/multi-owner metadata columns; older or
  mismatched generations fail closed with `StaleIndexError` until explicitly
  rebuilt via `kb.sync_index(force_rebuild=True)`.
- **Removed superseded legacy repository/pipeline modules (#177, PR #178):**
  Early phase-out retired legacy GitHub/repository crawling pipelines,
  duplicate document/topic runners, and unused reporting helpers (`-8,849`
  source LOC / `-8,053` test LOC / `-4,670` markdown LOC) in favor of the
  source-neutral `Enricher` / `ParserRegistry` / `KnowledgeBase` stack.

### Added

- **Large-scale ontology ingestion, indexing, & unified TBox+ABox search (Epic #218, L0–L7; #219–#226):**
  - **Architectural decouplings (#220 / L1):** Introduced cached `TBoxIndex`
    (`synirmos.processing.ontology.tbox`) for fast subclass/subproperty and
    ancestor queries, per-passage `OntologySlice` / `slice_release(...)` while
    pinning `ExtractionProfile.schema_fingerprint` to the authoritative
    `ExtractionSchema`, chunked `LocalOntologyDefinition` storage in GestaltDB,
    and weight-sharing `.with_vocabulary(...)` views on `GlinerExtractor` and
    `GlinerRelexExtractor` (`0` encoder reloads across vocabulary switches).
  - **Streaming OBO 1.4 & OWL/RDF ingestion (#221 / L2):** Added
    `import_obo_document` (`synirmos.processing.ontology.obo`),
    `import_owl_document` (`synirmos.processing.ontology.owl`), `OntologyReadLimits`,
    `Ontology.load(...)`, and `canonical_curie_id(...)` supporting
    thousand-term biomedical/domain ontologies such as Planteome Plant Ontology
    (`po.obo` / `po.owl`), preserving `OBO:` CURIEs and scoped synonyms
    without weakening strict ID uniqueness.
  - **Standalone TBox hybrid index (#222 / L3):** Generalized the shared
    `LanceDBHybridIndex` engine for immutable per-fingerprint TBox indexes and
    added `OntologyHybridIndex` (re-exported from top-level `synirmos`, with
    `OntologyIndexBuildReport`, `OntologySearchHit`, `OntologyTermCard`, typed
    upper-branch/parent filters, zero-embed warm reopen, and calibrated RRF +
    query-length weighting).
  - **Unified read-only TBox+ABox search & large-graph ABox scaling (#223 / L4):**
    Added `KnowledgeSearchService` (top-level `synirmos`, returning
    `UnifiedContextResult`, `TBoxExposureReceipt`, `GraphEntityCard`) sharing a
    single query embedding across TBox and ABox with cross-seeding and strict
    bitemporal/horizon/project/withdrawal isolation; eliminated remaining ABox
    full-graph scans via SQL endpoint adjacency pushdown, delta `sync_index()`
    maintenance, and bounded `prior(graph)` reads.
  - **`OntologySelector` seam & sliced local extraction (#224 / L5):** Added
    `OntologySelector`, `FullOntologySelector`, `HybridOntologySelector`, and
    `TwoPassSlicedExtractor` (`synirmos.extraction.ontology_selection`),
    wired into `Pipeline(ontology_selector=...)` with full slice/index-lineage
    cache invalidation.
  - **Bounded LangChain / LangGraph agentic loops (#225 / L6):** Added
    `AgenticLoopExtractor` (`AgenticLoopLimits`, `AgenticLoopReport`) on a
    bounded 4-node LangGraph `StateGraph` backed by `KnowledgeSearchService`
    LangChain `StructuredTool`s (`synirmos.processing.agentic.search_tools`,
    with `ExposureAccumulator`), `AGENTIC_LOOP_PROMPT_VERSION`, byte-span
    grounding checks, repair retries, and 100% ambiguity preservation (never
    auto-merging on name similarity).
  - **Plant Ontology showcase, Studio UI demo & benchmarks (#219, #226 / L0 & L7):**
    Added `examples/plant_ontology/` (`fetch_corpus.py`, `baselines.py`,
    `run_showcase.py`), deterministic CI fixtures, `scripts/benchmark_largescale_ontokg.py`,
    review notebooks under `review-notebooks/` (including live OpenAI validation),
    architecture diagram `docs/LARGESCALE_ONTOKG_ARCHITECTURE.html`, and Simplified
    KG Onto Studio Full support (`simple_large_ontology.py`, `LargeOntologyPanel`)
    with OBO/OWL upload, Plant Ontology preset, TBox/ABox unified search, and
    graph spotlight navigation.

- **Ordinary local workspace & version-addressed enrichment (#156, #157, #158):**
  `KnowledgeBase.open(path, ontology=..., embeddings=...)`, `ingest(...)`,
  `ingest_many(...)`, `ingest_text(...)`, `replace_text(...)`,
  `withdraw_observation(...)`, `observation(...)`, and read-only `cypher(...)`;
  source- and language-agnostic `Enricher` / `parse_enriched` /
  `ParserRegistry`, `Ontology.structural()` / `Ontology.compose(...)`,
  version-addressed `FileVersion` identities, Python AST, TypeScript/JS,
  Markdown, and two-parent Git change enrichers, plus `Pipeline` and
  `extract(passage, schema, context=None)`.
- **Unified retrieval, SQL filter pushdown & bounded ontology reasoning (#159, #160):**
  `kb.retrieve(query, mode="hybrid"|"lexical"|"vector"|"graph", ...)` returning
  `RetrievalContext` (`to_dict`, `to_json`, `to_markdown`, token budget
  diagnostics, verified citations), validated LanceDB SQL prefilter pushdown
  (`filters` vs `seed_filters`, support-level multi-owner isolation),
  `entity_types` + `include_subclasses`, and explainable bounded reasoning
  (inverse, symmetric, subproperty, cycle-guarded transitive, property chains)
  with GestaltDB `DatalogEngine` parity.
- **Context-assisted ingestion & incremental LanceDB sync (#161, #162):**
  `Pipeline(context="none"|"structural"|"graph"|"hybrid")` with `ExposureSet`
  delivery, conservative entity linking (#121: `reused_exact_id`, `candidate`,
  `ambiguous`, `new`; never auto-merges), `kb.sync_index()` with incremental
  vector reuse and crash-safe `pending.json` resume, `kb.index_ready`,
  `kb.index_status()`, `kb.last_sync`, and `kb.retire_index(...)`.
- **Explicit governance namespace & migration guide (#163, #164):**
  Lazy `synirmos.governance` module separating application review journals and
  SQLite job queues from ordinary `KnowledgeBase` imports/artifacts,
  `docs/MIGRATION.md`, migrated S0 workloads (`examples/onto_kg/s0_migrated.py`),
  and S0 vs S9 release evidence (`docs/S9_RELEASE_EVIDENCE.md`).

- Direct `Ontology.from_dict` / local `Ontology.load` entry points with a shared
  vocabulary, extraction schema and cached GestaltDB compilation (#156 / S1B).
  No database activation or artifact export is required. GLiNER/Relex factories
  reuse the same vocabulary projection; description-free model options are
  explicit and fingerprinted. No stored data, approval or ID migration is implied.

- Natural-phrase label projection for GLiNER-family extractors (#149, refs
  #119): `natural_phrase_label` in `synirmos.processing.ontology.gliner`
  deterministically maps release names to model-facing phrases
  (`holdsAsset` → `holds asset`, `works_for` → `works for`) with a
  collision-resolved fallback; `gliner_for_release`/`relex_for_release`
  apply it by default (`project_labels=False` opts out). Measured on the
  bundled Drammar + Baskerville preset: camelCase relation labels produced
  `relations_seen=0` on the real relex checkpoint, while projected labels
  fire supported edges (`holds belief` @0.75, `takes place at` @0.76).
  KG Onto Studio Full `RelexOptions` defaults re-calibrated from the same
  grid (entity `0.5 → 0.40`, relation `0.65 → 0.35`, adjacency `0.55 →
  follow-entity`, sentence distance `1 → 2`), saved settings keep their
  stored values; the proposal UI now states when the model itself proposed
  no raw relations. The opt-in live relex test asserts relations, not only
  entities.
- Ontology-grounded neuro-symbolic post-extraction correction (#127, refs #126):
  neutral `synirmos.extraction.correction` (`CorrectionPolicy`,
  `CorrectionAction`, `CorrectionReport`, `correct_candidates`, and composable
  `CorrectingExtractor` port decorator) plus
  `canonical_inverse_pairs`/`correction_policy_for_release` in
  `synirmos.processing.ontology.compiler` to align recurring entity classes from
  unambiguous approved KG priors, fold declared inverse predicates while
  preserving verbatim evidence spans, and optionally repair/prune invalid
  endpoint pairs before closed-world validation.
- GLiNER2.5 & GLiNER-Relex calibration and gating (#127): added decoupled
  `relation_threshold`, co-occurring-span `max_sentence_distance`
  (`dropped_distant_sentence`), `enforce_schema_endpoints`
  (`dropped_schema_mismatch`), and deterministic span-containment /
  article-stripped `_endpoint()` matching in `GlinerExtractor` and
  `GlinerRelexExtractor` (lifting `gliner2.5-small-v1` Aurora Relation F1 from
  `0.59 → 0.91` at `66 ms/ch` CPU and doubling `gliner-relex` Relation
  Precision from `0.35 → 0.78` with `0` schema gaps).
- JERE `v4` inline progressive KG working-set context & resilient
  multi-occurrence grounding (#128, refs #126): added `locate_all_quotes` /
  `evidence_spans_for`, `JereLimits.inline_known_entities` (default `32`),
  `JereLimits.enable_graph_tools` (default `True`), and
  `JereLimits.allow_repeated_entity_quotes` (default `True`), plus
  `render_known_entities` and verified reused-entity hydration in
  `JereExtractor` (eliminating `gpt-4.1` isolated Ch2 abstention `0.86 → 1.00`
  Rel F1 and cutting Strata-Qwen tool calls `24 → 2`, or `0` with `1.78×`
  speedup under `enable_graph_tools=False`), wired into KG Onto Studio Full.
- Object-oriented interchangeable LLM provider seam and factory
  (`synirmos.integrations.llm_providers`): abstract `LLMProvider[ConfigT]`,
  typed `ProviderConfig`/`ChatModelConfig`/`EmbeddingModelConfig`/`ModelDescriptor`
  with `SecretStr`-safe option fingerprinting, concrete `OllamaProvider` and
  `OpenAIProvider`, registry-backed `LLMProviderFactory` (`default_factory`),
  and explicit polymorphic catalog discovery (`list_models()` via `GET /models`
  or `GET /api/tags`). Probing grounds wired in `LanceDBHybridIndex.create_indexer`,
  `JereExtractor.from_provider`, `induction_chat_backend_from_provider`, and
  `examples/onto_kg/document_hybrid_search.py --provider ollama|openai`.
- Stage-contextualized, environment-controlled core logging
  (`synirmos.core.logging`, re-exported from `synirmos`): top-level
  `SYNIRMOS_LOG_LEVEL`, `configure_logging`/`set_log_level`, `ContextVar`-backed
  hierarchical `log_stage(...)` with automatic credential redaction, and
  instrumentation across LLM providers, JERE & its tools, extraction validation,
  entity linking, publication, LanceDB indexing, and indexed retrieval.
- Pluggable pipeline Entity Linking seam (#121): neutral contracts in
  `synirmos.core.linking`, runtime-checkable `EntityLinker` port in
  `synirmos.core.ports.linking`, concrete `BaseEntityLinker`,
  `ExactNameEntityLinker`, `FuzzyNameEntityLinker`,
  `LLMDisambiguatingEntityLinker`, `CompositeEntityLinker`, `ReviewedSameAs`
  canonicalization (`canonical_representatives`), and trust-boundary
  `apply_link_proposals(...)` attaching verified `ExposureSet` receipts.
- KG Onto Studio Full (`apps/kg-onto-studio-full/`) upgrades: named OpenAI-compatible
  (e.g., local Strata) and Ollama providers with separate secret storage,
  pre-save/post-save catalog discovery, automatic startup seeding from
  `OPENAI_API_KEY` (without persisting env secrets to SQLite), interactive
  Graph + Sources visualization with transparent ontology types, unconstrained
  2D force-directed physics, Observed/Resolved view toggle for `ReviewedSameAs`
  merges, automatic pipeline entity linking with per-entity review overrides
  (`POST /api/proposals/{handle}/links`), workspace **Full reset**
  (`POST /api/workspace/reset`), and a collapsible **Backend logs** viewer
  backed by `/api/logs`.
- Flagship offline reasoning example `examples/drammar_sherlock/` (#113):
  ingests Arthur Conan Doyle's complete 15-chapter public-domain novel
  *The Hound of the Baskervilles* into a single LMDB store using the public
  `0.6.1` API (zero direct `gestaltdb` imports), demonstrating native Drammar
  ontology axioms + typed attributes, versioned `RulePack`s, single-store
  bitemporal `SameAs` detective deduction, graph-backed `evaluate_range` alibi
  reasoning, native `evaluate_epistemic` dramatic irony, cross-chapter
  `record_synthesis`, and `include_inferred=True` cited retrieval, wired into
  `scripts/check.py`.

### Changed

- JERE execution defaults & prompt (`JERE_PROMPT_VERSION = "v3"`): raised
  `JereLimits.max_tool_steps` from `3` to `10` (dynamically injected into the
  system prompt), added `JereLimits.request_timeout_seconds = 30.0` with
  per-request wall-clock enforcement, and omitted graph lookup tools
  (`search_entities`, `get_entity`, `list_relations`, `neighbors`,
  `find_relations`) when no `known_entities`/`known_relationships` are supplied.
- LanceDB hybrid projection & indexed retrieval (`graph-hybrid-v5`, #124):
  `GraphHybridIndexer` now excludes non-domain bookkeeping nodes (`Document`,
  `Section`, `Evidence`, `OntologyRelease`, `OntologyClass`, `OntologyProperty`,
  `OntologyArtifact`, `OntologyBundle`, `OntologyBundleChunk`, `ReviewedSameAs`,
  `ReviewedSynthesis`, `RulePack`, `WorldAccessibility`) and structural edges
  (`PART_OF`, `NEXT_CHUNK`) from the sidecar projection, keeping `Chunk`,
  domain `Entity`, `MENTIONS`, and domain relations, and projects humanized
  ontology predicate/class terms (e.g. `Ada Vale works for North Observatory`)
  alongside raw IRIs. `retrieve_indexed()` now seeds across
  `seed_kinds=("chunk", "entity", "relation")` by default (strictly checking
  allowed predicates and positive world claims before hydrating relations),
  bridges active `ReviewedSameAs` equivalence groups when
  `include_inferred=True`, reuses a single query embedding per search across
  all channels in `LanceDBHybridIndex`, and returns unified, relevance-ranked
  `ranked_results` (with normalized `[0, 1]` scores, graph-corroboration
  bonuses, multi-support statement grouping, hop decay, and relevance-ordered
  `citations`, also available in `retrieve()`).

### Fixed

- Catalog capacity vocabulary and enforcement (#119): the KG Onto Studio Full
  workspace guard `require_room()` is renamed to the conventional
  `require_capacity()` (internal API; no behavior change), and `indexed.build()`
  now capacity-checks the `index` catalog kind — the last uncapped kind — before
  starting a generation build (rebuilding the same pin+recipe upserts and stays
  exempt). `LangChainChunker.artifact` now includes the bound `section_parser`
  (distinguishing section-aligned from default chunking for hosts that key run
  identity on the chunker artifact; emitted chunk artifacts additionally bind
  the exact parser fingerprint), section-aligned chunking now rejects custom
  `DocumentParser` results with gaps, overlaps or uncovered tails so a chunk
  can never straddle a section end (section algorithm fingerprint bumped to
  v2), the induced-release publisher validates
  `base_iri` before writing the audit artifact, unexpected `OSError`/
  `RuntimeError` server faults return JSON 500s, the local-JSON middleware
  normalizes `Content-Type`, and `studio.js` guards non-JSON responses and
  empty section headings.

- KG Onto Studio Full Source Evidence Reader entity & relation annotations:
  `graph_view()` now unions all visible `MENTIONS` edge `evidence_ids` onto
  each resolved entity and includes them in `graph["evidence"]` (plus
  `structure.mention_evidence`), restoring cross-chapter highlights for linked
  entities; `graph-viz.js` now narrows sentence-level entity evidence spans to
  exact surface mentions, renders passive clickable relation underlines and
  predicate pills (`Show relations` toggle) for every `graph.supports` edge,
  emits pills for all co-spanning entities without dropping overlaps, and
  routes clicks through `repOf(entity_id)` in Resolved view.
- KG Onto Studio Full LanceDB indexing UX, embedding dimensions, & search UI (#123):
  **Index settings** now allows 1-click snapshot + index builds directly from
  the current graph when no snapshot exists (and preserves an actionable target
  when viewing `Current graph`), raises the workspace read-limit ceiling for
  multi-chapter graphs, auto-detects the model's native embedding dimension
  when the dimension input is left blank for OpenAI-compatible/Ollama providers
  (clearing the `32` hash default automatically), surfaces concrete,
  secret-redacted error details on embedding failures and dimension mismatches,
  and upgrades **Graph & search** results to a compact, scrollable ranked item
  list with kind filters, top-level title/hop/score badges, and click-to-expand
  citations; adds a demo fast-iteration **Auto-approve & publish** default for
  single-passage and sequential multi-chapter extraction (opening a fresh read
  session after each chapter so progressive graph context and entity linking
  flow automatically across chapters, up to 32 chunks per run); and adds
  tutorial hover/focus tooltips (`data-tip`) to every action button in the UI.

### Fixed

- Hardened large-ontology and live OpenAI workflows (#224, #225, #226): resolved
  OBO CURIE casing in `resolve_entity_types()`, propagated link suggestions and
  per-passage slice reports through `.with_vocabulary()` and `Pipeline`,
  backfilled/deduplicated `LinkSuggestion` surface names/classes, tuned
  `OntologyHybridIndex` RRF fusion and batched OpenAI embedding (`_EMBED_BATCH_SIZE=256`),
  and passed explicit `device="cpu"` on stubbed `GlinerExtractor` /
  `GlinerRelexExtractor` configurations when the `gliner` extra is absent.
- Fixed `kg-onto-studio-full` document structure projection where `Document`'s
  `kind="text"` property overwrote structural `kind="Document"`, and deduplicated
  identical `(title, media_type, text)` captures to prevent extra chunk nodes.
- Fixed `graph-viz.js` parsing of `ReviewedSameAs` endpoints under
  `decision.properties.decision` so reviewed identity merges render properly in
  both Observed and Resolved graph views.

## [0.6.1] - 2026-12-22

### Fixed

- Multi-byte UTF-8 and encoding provenance (#95): split oversized ontology
  bundles on UTF-8 codepoint boundaries (`max_chunk_bytes >= 4`), propagate
  `subject.revision.encoding` with BOM awareness to `EvidenceSpan` in
  `JereExtractor`, `evidence_span_for`, and `CapitalizedMentionFake`, and
  validate quote byte lengths under recorded encodings while handling missing
  evidence IDs without raising `KeyError` in `retrieval.common.citations`.
- JERE attempt lineage, limits, prompts, and rolling discourse (#96): aligned
  `JereAttemptRecord.method_version` with `JERE_METHOD_VERSION` (`"3"`), bound
  `known_entities`, `known_relationships`, and `discourse` context ID into
  `attempt_fingerprint()` so changed context never replays stale abstentions,
  enforced `operation.profile.limits` and optional `schema_fingerprint` in
  `JereExtractor` (and fixed `JereExtractor.tools_spec`), documented optional
  claim fields in `prompts.py` (`JERE_PROMPT_VERSION = "v2"`), switched
  `RollingDiscourse` to canonical tight JSON sizing, pruned orphaned
  relationships on entity eviction, and trimmed records/evidence within
  `max_context_bytes` in `RollingDiscourse.window(evidence=...)`.
- Scoped query direction, induction blocks, and validation/read guards (#97):
  enforced `KnowledgeQuery.direction` (`"out"`, `"in"`, `"any"`) consistently
  across `InMemoryContextProvider` and `GestaltScopedReader`, extracted text
  from multimodal list-block `AIMessage.content` payloads in
  `induction_chat_backend`, validated `"onto:"` prefixes on
  `AttributeRule.property_id`, added `check_ready()` to
  `GestaltGraphStore.current_node()`, enforced `_check_scopes()` on HTTP 304
  responses in `GitHubClient.get()`, and short-circuited `GlinerExtractor` when
  `max_entities == 0` while assigning contiguous `r0..rN` relation local keys
  after filtering and sorting.
- Read-only Git ODB safety, worktree cleanup, and atomic persistence (#98):
  replaced `TreeBuilder().write()` root-commit diffing with non-mutating
  `commit.tree.diff_to_tree(swap=True)`, closed linked-worktree `pygit2`
  handles in `try/finally` and added `__enter__`/`__exit__` to `GitHistory`,
  rejected path-traversal/separator `job_id`s in `JobQueue`, and hardened
  atomic writes with unique PID+UUID temp filenames, `os.fsync()`, and
  `os.replace()` across `JobQueue`, `CheckpointStore`, `AgentCache`, and
  `EvidenceCache`.

## [0.6.0] - 2026-12-22

### Added

- Simplified custom-parsing and approved KG publication API (#92):
  `KnowledgeStore.ingest_document` (and `ingest_text`) accept injected
  `DocumentParser`/`DocumentChunker` ports, stream bounded batches lazily, and
  record parser config fingerprints; `profile_for_extractor` derives truthful
  lineage without dummy model/prompt specs; `KnowledgePublisher`
  (`kg.publisher(...)`) reuses compiled schemas, staging, resolution, and
  writers while keeping write policies and read grants independent; direct
  structured writes are exposed via `kg.publish_records(...)`; `TrustedAccess`
  accepts explicit `ReadLimits`; and `Synirmos` facade entry points are lazily
  re-exported at package root (`from synirmos import Synirmos, TrustedAccess`).
- Updated `00_quickstart.ipynb`, `custom_parser.ipynb`, and
  `simplified_lifecycle.py` to use the simplified API without manual mapper,
  writer, or 4-role profile boilerplate.

### Changed

- Internal architectural & structural debt cleanup (#99, #100–#105): moved
  `ResolutionMap` into `synirmos.resolution.map` so coverage and Radon metrics
  include it; extracted `synirmos.core.paging` (breaking `storage ↔ context`
  cycles), `synirmos.core.primitives`, `synirmos.retrieval.common`, and
  `synirmos.runtime.amendments`; consolidated positive-world edge filtering and
  reasoning citation/equality helpers; standardized mapper `capture_id` support
  and opt-in mixed built-in `compose_profiles`; updated `storage.capabilities`
  for GestaltDB 0.18.1; and eliminated O(G²) paging, triple-read staging
  reviews, and full-table LanceDB `lookup` scans.
- Documentation, packaging, and CI hygiene (#106, #107–#109): moved
  `EPIC_REFACTOR_ONTO.md` under `docs/epics/` so sdist links stay intact,
  completed `README.md`/`PROJECT_SPEC.md` package inventories, refreshed stale
  guides and default `user_agent` (`synirmos/0.6`), resynced `apps/kg-studio`
  lockfile/README/Ollama adapter, bumped `uv_build` ceiling to `<0.14`, pruned
  stale `dist/` builds in `scripts/check.py`, and scoped `quality.yml` `push`
  runs to `main` with PR concurrency cancellation.

## [0.5.0] - 2026-12-22

### Added

- Scoped `ReasoningSession` queries with cited positive and signed point
  results, finite-range evaluation, versioned rule packs, and four-valued and
  one-step modal queries. See [scoped readers and reasoning](docs/CONTEXT_READERS.md).
- Typed attributes, per-claim validity, polarity, and world/holder qualifiers
  carried through reviewed publication. Ontologies can declare ordered chains,
  named Horn implications, validation-only constraints, and identity signals.
  See [ontology compilation](docs/ONTOLOGY_COMPILATION.md).
- Reviewed support correction and withdrawal, reversible read-time equality,
  and reviewed multi-span synthesis. Extraction remains single-subject;
  optional bounded JERE discourse supplies previously published context.
- Opt-in inferred retrieval. Derived edges are labeled and cite admitted
  observed edges. Default retrieval remains observed-only.
- Task-based notebook paths for building and maintaining KGs, including an
  offline [custom parser walkthrough](examples/onto_kg/notebooks/custom_parser.ipynb).

### Changed and upgrading

- **Dependency floor:** `gestaltdb[lmdb,arrow]>=0.18.1,<0.19`, locked to 0.18.1.
  Existing v3/v4 ontology bindings were verified on LMDB after reopening. Do
  not rewrite historical bindings. See [storage and index preparation](docs/STORAGE_PROFILES.md);
  old unstamped records still use audited history when the optional knowledge
  filter cannot be enabled.
- Full-scope reads select winners in one pass and reuse verified commit
  metadata within a bounded pinned session. Restart pagination after upgrading;
  [old continuation tokens](docs/READ_PATH_PERFORMANCE.md#resolved-round-two-every-full-scope-read-decoded-all-history-twice)
  do not carry over.
- Rebuild the [default hybrid sidecar](docs/CONTEXT_READERS.md#typed-and-world-qualified-inputs)
  using recipe v4 to filter negative and non-default-world edges before fanout.
  Custom `CandidateSession` adapters now need `incoming`; custom
  `ReasoningSession` implementations need `evaluate_signed_point`.
- JERE caches miss once after the namespace bump. Regenerate any draft windowed
  jobs using [captured revision and evidence bindings](docs/EXTRACTION_BOUNDARY.md#rolling-discourse-context).

## [0.4.0] - 2026-12-20

### Added

- Opt-in indexed retrieval ranks scoped passages, hydrates selected graph
  records at the same pin and checks byte-backed citations. The offline
  [integration gate](docs/INTEGRATION_GATE.md) exercises both retrieval paths.
- Richer JERE context tools: bounded subject-text search with exact offsets and
  adjacent windows, exact subject excerpts, and relationship lookup filtered by
  source, target, or predicate. Outputs respect the observation limit, and
  malformed arguments return model feedback instead of crashing the proposal.
- Versioned, pure JERE prompt/tool-spec builders and explicit `JereLimits`
  constructor bounds. Prompt version and effective limits participate in the
  cache key, and a committed prompt golden makes wording changes require a
  version bump. Limits are library configuration, not a new TOML surface.
- Deterministic JERE evaluation: `score_jere` compares agent proposals with
  labeled entity/relation fixtures using fixture-local `(name, class_id)`
  identity, reporting precision/recall/F1 separately from structural diagnostics
  such as duplicates, evidence failures and empty proposals. A committed golden
  guards the scripted-provider regression; it is not a real-model quality claim.
- Scoped candidate sessions expose ranked graph record versions from an existing
  hybrid generation without reprojecting the graph. Opt-in indexed retrieval
  uses those results for same-pin policy traversal and source citations.
  No on-disk migration; the existing lexical reference remains available.
- Durable JERE runtime wiring: `run_recorded_attempt` journals full
  per-attempt diagnostics (identity, tool steps, cache hits, abstention
  causes) and resumes identical attempts without spending model calls
  twice; worker processes execute versioned JERE job envelopes with
  crash-resumable results and durable attempt records. No new
  configuration surface.

### Changed

- Import `JereExtractor` from `synirmos.extraction.agentic` in place of
  `BasicJereProvider`.
- **Breaking:** resolved mapping v3 keys domain edges by reviewed source support.
  Replaying a changed endpoint raises `WriteConflictError` even without `MENTIONS`
  (#43). [Reproject v2 data into a fresh store](docs/RESOLUTION.md#approved-publication).
- Simplified the JERE provider: no shared ledger, no token estimation or
  usage charge-back, no consent gate. The loop is bounded by attempts, tool
  steps, context and candidate limits; the model is injected and may live
  anywhere (in-process, sidecar, or remote service such as a hosted
  extractor). Cost, privacy, and transport enforcement belong to the
  deploying layer. `JereExtractor` no longer takes a ledger, the worker
  JERE envelope carries no budget snapshot, and attempt records carry no
  spend telemetry.
- The settings-based `build_chat_model` factory now lives in
  `synirmos.processing.agentic.models` and is exported from
  `synirmos.processing.agentic`; `synirmos.processing.enrichment` no longer
  re-exports it. Provider-specific factories remain under
  `synirmos.integrations.llm_providers`.

## [0.3.0] - 2026-12-02

### Added

- Reviewed corpus-level ontology induction: propose new classes and relationships
  from byte-verified source quotes, optionally use bounded context from a pinned
  graph, and publish explicitly approved additions as a new ontology release.
  Historical pins keep their original vocabulary; extraction cannot add terms.
  See [ontology induction](docs/ONTOLOGY_INDUCTION.md).
- GLiNER setup from an ontology release, using its names and class definitions
  without maintaining a second vocabulary for the extractor.
- An offline [quickstart notebook](examples/onto_kg/notebooks/00_quickstart.ipynb)
  and a worked [induction notebook](examples/onto_kg/notebooks/09_ontology_induction.ipynb).
- [KG Studio](apps/kg-studio/README.md), a separately versioned, local review app
  in the repository. It is not part of the Synirmos wheel.

### Changed

- Updated the guides to describe supported workflows and limitations, with
  Git and GitHub analysis covered in a [dedicated guide](docs/REPOSITORY_ANALYSIS.md).

## [0.2.1] - 2026-11-30

### Fixed

- Scope the PyPI publish job to the `pypi` environment so trusted publishing
  matches the registered pending publisher. No runtime changes. This is the
  first version published to PyPI; 0.2.0 was versioned in-repo but its
  distributions never left CI.

## [0.2.0] - 2026-11-30

### Added

- Optional `gliner` extra and `extraction.gliner.GlinerExtractor`: a model-free
  local GLiNER2.5 checkpoint (default `fastino/gliner2.5-multi-v1`) implementing
  the same neutral `Extractor` port with closed-vocabulary label projection,
  byte-grounded spans and deterministic budget abstention. Device-aware CPU/MPS/CUDA
  loading; fp16 quantize restricted to CUDA. Offline conformance tests use an
  injected stub; real-checkpoint tests are opt-in and CPU-pinned. See
  `docs/EXTRACTION_GLINER.md` and `examples/onto_kg/notebooks/08_gliner_extractor.ipynb`.
- `HybridVectorGraphStore` owns configured graph-to-LanceDB generations and
  persisted logical retirement. **Breaking:** new chunk writes no longer accept
  vectors or embedding model arguments; use generation-qualified sidecar IDs.
  Rebuild pre-v3 sidecars at a new path; existing graph history is unchanged.
- Thin LangChain chat/embedding factories for OpenAI and Ollama. Optional
  `rag` extra provides a persistent local LanceDB sidecar with lexical, exact
  vector and hybrid search, including flexible metadata prefilters. See
  `docs/LLM_HYBRID_RAG.md` for the authorization and lifecycle boundaries.
- The Wikipedia hybrid-search demo (`examples/onto_kg/document_hybrid_search.py`)
  proposes its broad RAG schema with the local GLiNER2.5 checkpoint by default
  (`--extractor rule` keeps the narrow lead-pattern smoke without torch).

### Fixed

- Confined document-job I/O to descriptor-anchored, symlink-refusing hashed
  filenames with strict full-envelope/identity checks and atomic conflict-safe
  concurrent submission. **Breaking:** document-job v2 replaces v1; no implicit
  migration or modification of existing files. See `docs/RUNTIME_COMPOSITION.md`.
- Journal append failures now durably roll back before retry and only commit
  deduplication state after fsync. Failed rollback requires inspection/reopen;
  same-size external changes and crash-incomplete tails are rejected.
- Scoped reads now own native MVCC/temporal views, discover historical IDs from
  that same prefix, and apply authenticated neutral retraction horizons.
  **Breaking:** reader/pin v2 requires adapter-issued explicit-horizon pins;
  invented/unverified pins fail instead of silently reading latest. Unsupported
  physical guarantees are refused before session opening; unknown work is not
  reported as zero. See `docs/CONTEXT_READERS.md` for scope/cost boundaries.
- Context pages now keep evidence/endpoints together, return only the remaining
  final page and bind cursors to full selection payloads. Memory context chooses
  temporal winners before querying; graph receipts include selector identity.
  A neutral temporal evidence mapping supports scoped evidence reads and explicit
  gaps for unavailable dependencies. Old context-provider cursors must be restarted.
- **Breaking ontology storage/profile v2:** immutable, source/release-qualified
  artifacts and exact member manifests precede final activation. Scoped loading
  rejects incomplete/mixed/mutated releases and honors explicit activation pins;
  creator/introduction metadata is preserved. Global retired-member projections
  are removed. Existing v1 graph data is not converted or reinterpreted; see
  `docs/ONTOLOGY_PERSISTENCE.md` for explicit reconstruction and remaining gates.
- Ontology merges now rewrite dependent class/property references before release;
  self-aliases are accepted without allowing cross-owner collisions. Closed
  constraint compilation preserves subclasses and inherited property constraints.
  **Breaking:** extraction-schema v2 has deeply immutable maps and explicit empty
  sets deny all classes; the superseded registry dictionary compiler is removed.
  A bounded native GestaltDB compiler returns exact application/schema/native
  bindings and explicitly reports extraction-only domain/range alternatives.
- **Breaking staging v2 / extraction validation:** staged identity excludes
  incidental run IDs (retries merge run lineage into one row); bounded paging,
  record-integrity checks, symlink refusal and atomic lineage/review rewrites.
  Reviews are durable guarded transitions with duplicate/illegal-transition
  rejection. `validate_proposal` rechecks schema admissibility and exact evidence
  bytes (violations become gaps, byte mismatches fail closed).
- Standalone document runs expose partial status/gaps and configuration/frozen-
  source-bound continuation instead of silently omitting later capture pages.
  Relation spans retain saved match offsets for overlapping names and Unicode.
  **Breaking names:** the deterministic proposer is explicitly
  `extraction.fakes.CapitalizedMentionFake`; neutral subject composition moves to
  `extraction.subjects`. No old misleading extractor/module aliases remain.
- **Breaking ontology v3 / retrieval API:** exact native compilation bindings
  persist with immutable artifacts and final activation. Runtime injects a narrow
  trusted ontology-context provider that verifies policy through the borrowed
  reader's same approved-only grant/pin; caller-authoritative `release=` is
  removed. One complete bounded context is reused rather than repeatedly scanned
  or ranking a truncated prefix. Citations contain actual source evidence
  quotes/spans; uncited records are explicitly partial, never cited entity IDs.
  The retrieval notebook now executes a native curated/pinned/tag-flip example.
- Final demo (#8, not complete): the CC0 corpus now executes the full
  composed vertical — capture, chunk-evidence linkage, staged approval,
  support-preserving publication, cited retrieval and an old-pin replay plus a
  data-driven policy flip. Competency answers and retrieval timings are
  recorded; workload gates remain characterization-only. Chunk nodes link
  caller-minted chunk-span evidence so cited retrieval never invents support.
- **Breaking support-preserving publication (#6):** `ResolvedMapper` v2 records
  evidence IDs, polarity, review provenance and distinct assertion/statement
  identities; relationship identity derives from the assertion. Direct mapper
  calls cannot substitute for `runtime/publication.py::publish_approved`, which
  gates on an APPROVED review, re-validates schema/bytes and resolves qualified
  mentions. In-tree scaffolding now passes explicit assertion IDs; the hand-built
  retrieval edge is replaced by a configured domain predicate.
- **Breaking qualified resolution v2:** entity identity derives from qualified
  mention IDs, never names; merges/unmerges require approved `ReviewDecision`,
  replay idempotently, reverse without alias leaks and persist across restart.
  Name overlap is a review candidate, not an automatic merge.

### Earlier 0.2.0 additions

- **Breaking embedding honesty fixes (#4):** `cosine_similarity` computes true
  cosine and rejects zero vectors; brute-force `search` returns explicit
  hits/admitted/complete instead of silently scanning an insertion-order prefix;
  stored chunk vectors require a caller-supplied `embedding_model` identity.
- Pure repository document-view projections (`sources/projections.py`): captured
  commit messages, work-item bodies and repository paths map to stable
  `TextDocument` identities with `OriginReference` bindings; no I/O, network or
  clock reads. Docstring projection remains deferred to #36.
- Initial D2 explicit bytes/text/root-confined file captures, frozen bounded
  source pages/read handles, shared Markdown/plain-text parsing with original-
  byte spans and a narrowly scoped LangChain recursive-split adapter. A minimal
  lexical Document→Section→Chunk projection reuses the neutral writer; see the
  D2 notebook and `docs/TEXT_PIPELINE.md`.
- Scoped empty/in-memory/graph context providers with pinned history prefixes;
  see the D3 notebook and `docs/CONTEXT_READERS.md`.
- Neutral extraction schema plus deterministic grounded proposals with identical
  standalone/repository APIs; see the D4 notebook and `docs/EXTRACTION_BOUNDARY.md`.
- Thin standalone/combined run composition with single-writer journals,
  document observed events and versioned job envelopes; docstring projection
  deferred to #36; see the D5 notebook and `docs/RUNTIME_COMPOSITION.md`.
- Ontology releases persist as versioned graph data with horizon-enforced active
  reads and retired supersessions; `compile_schema` emits the closed vocabulary;
  see the Slice 1 notebook and `docs/ONTOLOGY_PERSISTENCE.md`.
- Guided extraction stages compiled-schema proposals with byte-verified evidence;
  see the Slice 5 notebook and `docs/GUIDED_EXTRACTION.md`. Full worker/job
  versioning remains active, not silent debt.
- Conservative resolution with alias-preserving merge/unmerge and operation-bound
  idempotent writes; see the Slice 4 notebook and `docs/RESOLUTION.md`.
- Tag-driven retrieval with lexical entry, MENTIONS hop and contextualizing
  traversal; vectors deferred to #29; see the Slice 7 notebook and `docs/RETRIEVAL.md`.
- Lexical chunk layer with co-located hash embeddings and bounded brute-force
  index; ANN/scale deferred; see the Slice 4 notebook and `docs/LEXICAL_EMBEDDINGS.md`.
- Reproducible CC0 final demo with pinned corpus, cited answers and policy flip;
  see the Slice 8 notebook and `docs/FINAL_DEMO.md`.
- Ontology artifact I/O, merges and consistency validation; see Slice 0 notebook.
- Synthetic integration gate with indexed/resolved/replayed/scoped retrieval and
  characterization-only benchmarks; see the D6 notebook and `docs/INTEGRATION_GATE.md`.
- Python 3.11–3.13 CI with linting, formatting, coverage, complexity and
  maintainability reports, package builds, and installed-wheel checks.
- PyPI trusted publishing through `publish-pypi.yml`, gated on passing CI and
  version increases merged to `main`.
- Local pre-commit and pre-push quality hooks.
- Provider-neutral platform contracts and explicit GitLab/Jira placeholders.
- A detailed extensibility plan for remote-authoritative Git capture,
  interchangeable platform integrations, and multi-language parsers.
- ONTO-KG Slice 0 ontology registry/seed scaffold and introductory notebook.
- Document-first decoupling architecture and D0–D6 delivery plan, plus a tagged
  GestaltDB 0.17 capability/scale review and reproducible characterization script.
- First D0 contracts: versioned immutable document/revision/content values,
  qualified identities, collection membership, verified byte spans, chunk versus
  occurrence identities, explicit validity/observation/knowledge times, bounded
  document batches and narrow source/content-reader ports. These are additive
  values/interfaces, not a capture/parser implementation.
- D0 document/time notebook with automated plain-Python cell execution for
  shipped ONTO-KG notebooks in the full quality gate; installed-wheel smoke
  coverage for the new core values and nested ports.
- D0 graph/profile/write values, trusted finite-grant intersection, deeply
  immutable JSON properties, explicit physical-budget capabilities, complete
  scoped context/exposure receipts and read-session ports. Extraction contracts
  separate proposals, retry-stable operations, canonical assertion supports and
  trusted review metadata; real adapters/agents/policy enforcement remain later
  slices. No legacy IDs or dependency floors change.
- D0 notebook now covers graph scopes, shared exposure budgets and extraction/
  assertion identity in nine executable cells, with expanded installed-wheel
  checks and isolated Pydantic 2.8.2 contract compatibility verification.
- First D1 storage increment: pure deterministic profile composition with
  conflict rejection, fail-closed record validation against declared
  vocabulary/required/reserved keys, backend capability checks, and reviewed
  migration plans that refuse silent drops. No existing sink behavior changes.
- D1 source-independent GestaltDB backend and explicit index readiness, with
  repository vocabulary/mappings separated from persistence. The intermediate
  compatibility facade was superseded and removed before release.
- D1 profile hardening: required/reserved conflicts (including all `prov_` keys),
  unlabelled-entity rejection, constituent mapping/version-bound composition
  fingerprints and fuller migration diffs, with an offline D1 notebook explaining
  profile composition and migration/readiness boundaries.
- D1 neutral writer: finite trusted policy/profile/context admission; bounded
  mixed native temporal batches and LMDB history/current atomicity; authenticated
  retraction audits, non-cascading node tombstones, cross-run retry conflicts and
  replay that cannot rewind projections. Notebook/wheel checks now exercise the
  neutral path. Repository consumers now use a streaming mapper and record/wire/
  native-byte-bounded packer; the per-record sink/records are removed. Evaluation
  prefix recovery uses bounded frozen captures, not mutable branch/API recapture.
- Domain-neutral link values/scoring with arbitrary predicate IDs; explicit
  repository linker and inspector specializations with configurable role vocabulary.

### Changed

- Require `gestaltdb[lmdb,arrow]>=0.17,<0.18` (locked to 0.17.0) and use its
  `database.temporal` service instead of removed GraphDB temporal wrappers.
  This backend upgrade alone did not change logical IDs. Back up persisted
  stores and test a copy before upgrading; the small LMDB/JSON reopen check
  does not certify all histories/serializers or downgrade compatibility. See
  `docs/GESTALTDB_SCALE_REVIEW.md` for compatibility scope and deferred work.
- The distribution and Python import package are both named `synirmos`, using
  the standard `src/synirmos/` layout and uv's native build backend. Build the
  wheel and source distribution with `uv build`; no module-name overrides or
  package-name translation are required.
- Implementations are grouped into `core`, `sources`, `processing`, `storage`,
  `runtime`, `reporting`, and `platform_integrations` packages.
- The `tf_gnns` example owns its scripts, configuration, recordings, tests, and
  historical artifacts independently of the library and its distributions.

### Breaking changes

- Remove `storage.graph`, `storage.records`, `core.protocols.GraphSink`, old mapping/
  per-record correction helpers and processing-owned `link_edge_writes`. Use the
  shared neutral graph writer, `VersionIntent`, and `RepositoryMapper` for repository
  inputs. Mapper/profile/intent format is v2; rebuild explicitly into a new store,
  never silently append to/reinterpret graph-v1 data. See `docs/STORAGE_PROFILES.md`.
- `processing.linking` now exposes neutral link values/scoring only. Repository
  entry points move to `processing.repository.linking`; `LinkRelation` is replaced
  by string predicates and `RepositoryLinkVocabulary` (no `.relation.value`).
  Repository inspection moves to `reporting.repository.inspection`. No aliases
  preserve the domain-specific APIs under general module names.
- Backend history convenience methods return native `NodeVersion`/`EdgeVersion`;
  counts/index requirements are explicit, and no reads implicitly rebuild indexes.
- Replace `repo_history` imports with canonical `synirmos` imports, for example
  `repo_history.git.GitHistory` becomes `synirmos.sources.git.GitHistory`.
  The old namespace and flat compatibility aliases are no longer installed.
- `load_config(path)` requires an explicit TOML configuration; the library no
  longer implicitly selects the `tf_gnns` example.
