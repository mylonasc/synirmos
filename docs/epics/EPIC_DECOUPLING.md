# EPIC: Source-neutral documents, storage and context

Architectural prerequisite **#10** of [ONTO-KG #1](EPIC_ONTO_KG.md).
The baseline used GestaltDB 0.17.0 on LMDB.

## Execution status — update during delivery

**Priority change (#154):** [Architecture simplification](../EPIC_PRIORITY_ARCH_SIMPLIFICATION.md)
now owns the forward design, stage dependencies and acceptance for acquisition,
graph reuse and hybrid context. Prior lifecycle and review requirements describe
the governed path, not mandatory local construction steps. Preserve the history
below; reconcile affected sections as each replacement is verified. [S0A #155](../S0_REFERENCE_WORKLOADS.md)
now records three offline baselines and the comparison/replacement gaps tracked by
#157 and #158. PR #166: S0A gate passed; S0B native probes, workload measurements
and migration inventory recorded. S0B local gate passed at `1964eb0` (92.56%
library coverage; two expected example gaps). Merged at `610aa1e`, all four CI
checks passed. S1A #156 adds isolated local capture, replay and historical
document summaries; #167 passed the full local gate at `97cfd3b` (92.59%).
S1A merged at `bd69703`. New #154 PRs target `priority-api-simplifications`,
including retargeted #168. S1B #169 removes ontology administration from ordinary
use: direct definitions, local file loading and shared vocabulary/native views.
Full gate on `5a0ca66` passed (1,419 library tests, 92.64% coverage, examples,
build and installed-wheel smoke). PR #169 awaits review; CI tracked separately.

**S2A #157 joint parser follow-up:** `parse_enriched(source, parser, ...)` supports
native input streams and captured documents. Eight focused tests and both
offline examples passed. Full local gate passed (1,407 tests, 92.58% coverage).
S3 owns direct persistence and index reuse, including
graph-only batches with no document or passages.

**Integration:** #169 and #168 reviewed and merged into
`priority-api-simplifications`. S2B/C add tested Python AST, selected listing,
Markdown, structured rows and Git comparison adapters. The S0 repository
workload verifies shared file identity. PR #170 passed the full local gate at
`5385bca`; the S3 persistence slice builds on that branch.

**S3A #158 checkpoint:** local acquisition can write joint parser results and
query the native graph without going through publication. The structural graph
example verifies Git plus AST across persisted observations. PR #171 is stacked
on #170; full local gate passed at `4b29ec4` (1,436 library tests, 92.38%). Replacement and
scoped agent retrieval are not covered by local Cypher.

**S3 #158 local text replacement:** scoped reads authorize retiring one exact
revision's lexical records in the same commit as its replacement. A prior pin
and independent same-text owners remain unchanged. Governed append and support
maintenance are unchanged. PR #172 passed the full local gate at `bced70b`
(1,439 library tests and 92.38% coverage); remaining S3 work is tracked in the
priority epic.

**S3 #158 observation binding:** parser configuration and optional ontology now
travel with structural observations. Historical local lookup restores the exact
definition without treating it as an approved activation. Existing governed
release semantics are unchanged. PR #173 passed the full local gate at
`56d9866` (1,443 library tests, 92.39% coverage). Next: validated semantic
extraction and independent supports.

**S3 #158 semantic supports:** repeated observations of one payload keep a
single current row whose supports accumulate; an exact replay writes nothing.
Relation identity is now observation-independent (`enrichment-v2`), and
`withdraw_observation` retires only facts left without any support while
reinforcing the rest. Merges stamp at the learning time, so earlier pins keep
the supports known then. The full local gate passed on this branch (1,453
library tests, 92% coverage, example regressions, build and wheel smoke).
Older workspaces keep pre-v2 edges as history; see the structural graph guide.

**S2A #157:** After S0 merge `610aa1e`, the [repository extension plan](EPIC_REPOSITORY.md#parser-extension-target)
introduced bounded graph contributions. Four
focused tests and the offline example passed. Full gate at `30fc7f7` passed with
1,400 tests (92.56% coverage), PR #168 unmerged. Source adapters and Git projection
remain S2B/C; see the priority epic for status.

**Synirmos Job Runtime ([#142](https://github.com/mylonasc/synirmos/issues/142),
single implementation [draft PR #148](https://github.com/mylonasc/synirmos/pull/148)).**
- **Integration:** documentation PR #141 merged first, preserving historical
  Strata findings without treating them as tests of the new runtime. PR #147
  was closed as superseded; its queue commit and all worker work stay in #148.
- **Slice A (#143):** `synirmos.runtime.jobs` implements a dedicated SQLite
  queue with versioned immutable plans, delayed readiness, success/output
  dependencies, serial claims, fenced completion, snapshots and cursor events.
  The offline `examples/onto_kg/local_job_queue.py` demonstrates the
  extraction-to-linking handoff with fake data and a database reopen. Use a
  fresh queue file; neither Studio catalogs nor existing worker envelopes are
  migrated or reinterpreted in this slice.
- **Slice A verification (not merged):** 11 focused tests and the offline
  handoff example passed. The full quality gate with CI extras passed on
  Python 3.11: 1,345 library tests, 92.60% coverage, example regressions,
  package build and installed-wheel smoke. Two opt-in model tests were skipped.
- **Slice B (#144, not merged):** an application-owned `JobDispatcher` runs
  typed handlers on one background thread per queue. A local POSIX advisory lock
  excludes a second dispatcher; its loss is not provider cancellation. Job
  pause/resume and task/job abort are durable, progress is a bounded stream of
  stage codes and optional counts, and retry delays and attempt budgets survive
  reopen. Commit authorization is serialized with abort; it is not atomic
  with the external write. Startup marks managed orphans interrupted and
  reconciles only via an explicit handler decision (verified receipt or safe
  replay); unknown effects never silently retry. Manual claims are not stolen.
  Stop older clients before opening a v1 queue with Slice B. The queue upgrades
  its own SQLite schema additively, not Studio's catalog; mixed versions are
  not supported.
  Run `uv run python examples/onto_kg/job_worker_lifecycle.py` for the fake
  provider progress and pause/resume walkthrough.
- **Slice B verification:** 26 queue/worker tests passed on Python 3.11–3.13.
  A subprocess exited after writing a fake staging receipt; a replacement
  worker recovered it and dispatched the consumer without rerunning the
  original handler. Also verified a real Slice A queue upgrades with completed
  outputs, pending work and events intact. The Python 3.11 library suite with
  CI extras passed 1,360 tests at 92.66% coverage (two model tests skipped).
- **Slice C (#145, not merged):** `runtime/extraction_jobs.py`
  composes the extraction, linking and staging handlers with a separate bounded
  local candidate store and the existing staging ledger. The host must reopen
  the exact authorized source, provider/consent and graph pin; handlers reject
  drift and use the existing schema, evidence and linking boundaries. Staging
  never approves or publishes. Subprocess tests stop after candidate or ledger
  persistence and verify restart consumes the saved result without replay or
  duplicate staging. JERE with scripted chat and GLiNER with a stub backend use
  the same handlers. The focused runtime/extraction/architecture gate passed
  129 tests; the Python 3.11 full gate passed 1,369 library tests at 92.59%
  coverage, the example suites and the installed-wheel smoke. Two opt-in library
  model tests were skipped in that checkpoint. The worker now records sanitized
  JERE model waits, tool calls and validation with nested attempt ordinals. A
  failed or timed-out JERE response no longer settles a queued task as an empty
  success. Abort and local timeout gate subsequent tool/model work at their
  boundaries, without asserting upstream cancellation. The 188-test focused
  gate includes a gated fake provider and a verified timeout path. Run
  `uv run python examples/onto_kg/queued_passage.py` for the offline host example.
  The updated Python 3.11 full gate passed 1,373 library tests at 92.58%
  coverage, example suites, package build and installed-wheel smoke. Two
  opt-in library model tests were skipped.
- **Slice D (#146, not merged):** Studio uses the shared dispatcher. Two
  independent jobs can compute concurrently with one in-flight passage each;
  explicit prerequisite passages block dispatch and workspace writes stay
  serialized. Model discovery and inference run outside the workspace lock.
  Review-only jobs use a saved graph pin, while opt-in auto-publication takes
  a fresh pin per new passage and preserves it on retry. Saved candidates are
  checked against source bytes, release, operation and pin before replay.
  The UI shows active jobs, passage counts, blocked reasons, stage, attempt
  and elapsed wait; controls apply to the selected job or passage. Stop drains
  the active passage. Abort gates new work and writes not yet authorized; it
  does not guarantee remote cancellation. Existing app-local records remain
  read-only. Queue schema v3 upgrades v1/v2 queue files in place while stopped;
  mixed versions are unsupported.
- **Breaking Studio API:** submit extraction via `POST /api/jobs/extract`.
  List at `GET /api/jobs`; status, events, Stop, Resume, Abort and task abort
  are under `/api/jobs/{job_id}`. No `/api/extract/jobs` alias, and no Studio
  submission route for unsupported job kinds. `POST /api/proposals` is unchanged.
- **Slice D verification:** 38 Studio tests passed with optional indexed,
  OpenAI and Ollama adapters. The Chromium walkthrough on a disposable
  workspace used a gated localhost chat fixture to verify two simultaneous
  model waits, progress after reload, and Stop targeting the selected job.
  API tests verified dependency blocking, Stop/Resume after restart, and
  staging recovery without recomputing. The Python 3.11 full library gate
  passed 1,374 tests at 92.53% coverage, example regressions, package build and
  installed-wheel smoke. Opt-in live model tests were skipped. No live
  workspace changes or new live-provider acceptance. Review #148 next;
  #131 and #140 retain live acceptance and broader lifecycle work.

**Long-running Studio extraction — [#140](https://github.com/mylonasc/synirmos/issues/140).**
The merged passage jobs (#134) track passage progress and support Stop/Resume
but hold the workspace lock during model calls; the replacement in #148 moves
inference outside that lock. The live measurements below came from the earlier
A+B preview, not the merged job path or the replacement runtime.
Progressive publication, retention and live provider capability verification
remain follow-up work under #140. Shared composed-run spending recovery remains
#16 under #73.
- **Live diagnostic, read-only:** Studio showed zero proposals for a 16-passage
  Strata run and logged `model returned no final answer`. Correlated provider
  logs showed all 16 completions stopped at the configured 1,800-token cap
  with reason `length`; thinking used about 1,300 tokens before the JSON answer.
  Earlier 401s and a separate 30-second timeout were not the last run's cause.
  Mitigation to verify on one passage: give the answer more tokens and/or use
  lower thinking effort. In #140, surface sanitized provider finish reasons
  and usage where available so truncation, timeout and empty valid proposals
  are distinct. No settings or provider state changed during diagnosis.
- **Live follow-up:** `/api/models` saved a 4,096-token output cap and 90 s
  JERE timeout; Strata logs confirmed the request cap changed. With tools
  enabled the first passage made nine tool calls before the final reply hit
  `length`; without tools it also hit `length`. Tightening candidate limits
  produced parseable JSON, but the first passage's proposal failed verbatim
  quote validation. Do not bypass evidence checks. The Studio cap is shared
  across chat providers and bounded to 4,096; Strata's shared defaults don't
  override an explicit request cap. Prefer a scoped request setting over
  changing every Strata client's defaults if provider tuning is needed later.
- **Verified mitigation on one passage:** with the 4,096-token cap, 90 s
  attempt timeout, no tools, at most 6 entities / 4 relations / 16 evidence
  spans, and two JERE attempts, the first attempt failed quote validation;
  the feedback retry staged 5 entities and 2 relations in about 54 s. The
  schema excluded one relation. Nothing was published by the probe. These
  settings remain saved in the test workspace; they are not new defaults.
  Full-chapter acceptance and live progress remain outstanding under #131
  and #140; inspect the staged proposal before scaling the run.

**KG Onto Studio Full — Baskerville demo ([#131](https://github.com/mylonasc/synirmos/issues/131)).**
- **Slice A (#132, [PR #136](https://github.com/mylonasc/synirmos/pull/136)):**
  bundled Drammar Turtle/policy pair, editor preset and explicit publication;
  verified member-exact restore and byte-exact export drift checks.
- **Slice B (#133, [PR #137](https://github.com/mylonasc/synirmos/pull/137)):**
  SHA-256-pinned complete novel, server-side capture into 15 Markdown sources,
  430 byte-verified chunks, and a review list that covers the raised proposal
  budget. The capture response returns chapter handles, not the full novel.
- **Slice C (#134, [PR #138](https://github.com/mylonasc/synirmos/pull/138)):**
  `/api/extract/jobs*` replaces `/api/proposals/batch` (documented demo-API
  break). Single active job, passage progress and durable checkpoints, Stop
  between passages, and Resume from staged work with release and consented
   provider/model binding. Jobs use an independent status path during an
   in-flight passage. The runtime replacement above adds JERE stage events and
   task dependencies and replaces these routes.
- **Slice D (#135, [PR #139](https://github.com/mylonasc/synirmos/pull/139)):**
  Rules pane and additive `/api/rules*`: publish release-bound RulePacks, apply
  optional reviewed equality and run bounded point reasoning, including exact
  saved-history replay. Proof citations open the matching Sources passage.
  Narrative and alibi presets publish; typed alibi evaluation needs a future
  range-evaluation pane.
- **Integration:** #136 and #137 landed first. #138 retains the expanded
  proposal list and adds job status; #139 retains both the job and proof
  citation walkthroughs. Offline verification covers job recovery, byte-exact
  citations and saved-pin replay. Keep #131 open for the live CPU GLiNER
  full-novel Stop/Resume acceptance; range, modal reasoning and synthesis are
  also deferred.

**Relex relation hardening for camelCase ontologies ([#149](https://github.com/mylonasc/synirmos/issues/149), refs [#119](https://github.com/mylonasc/synirmos/issues/119)) — branch `relex-hardening`.**
- Probe (#119) established that the bundled Drammar + Baskerville example
  stages zero relex edges: camelCase relation labels are out-of-distribution
  for `knowledgator/gliner-relex-base-v1.0` (`relations_seen=0`, all drop
  counters zero). Implemented deterministic natural-phrase label projection
  in the release seam (default-on, fingerprint-covered, collision fallback),
  docstring caveats across the GLiNER adapters, and a UI hint that
  distinguishes model abstention from gate drops.
- Measured 12 configurations over Hound chapter 1 chunks 0-2 (script:
  disposable, evidence on #149): predicate projection is the decisive lever
  (projected+tuned → 2-4 admitted edges incl. correct `holds belief` @0.75;
  raw labels+tuned gates → still 0). Entity gate 0.40 removes fragment
  endpoints (`gn`, `his`) that pollute otherwise-correct edges; sentence
  distance 2 recovers cross-sentence narrative edges, 3 adds nothing.
  Class-label projection alone changes nothing; release definitions
  (entity-label descriptions) measurably suppress abstract-class firing —
  a future per-vocabulary description toggle is noted, not implemented.
- New Studio `RelexOptions` defaults from the grid: entity 0.40, relation
  0.35, adjacency blank, distance 2. Offline gates green incl. the extended
  opt-in live relex test (now asserts a grounded works-for edge through the
  projected seam); end-to-end `workflow.propose` re-probe stages two
  grounded `holds_belief` edges in chunk 1.
- Draft PR #150 opened against `main` (breaking-default note included);
  the full per-configuration assessment is recorded on #149 and all
  completion criteria are ticked there. #131 live full-novel acceptance
  stays open and can now actually exercise relex edges. A per-vocabulary
  label-description toggle (definitions suppress abstract-class firing;
  desc-OFF raises recall but admits fragment endpoints) remains future
  work, not shipped here.

**KG Onto Studio Full source-text entity & relation annotation sync (`fix/studio-source-annotations`).**
- Fixed `workflow.py:graph_view()` & `structure.py:approved_structure()` to union
  all visible `MENTIONS` edge `evidence_ids` onto each resolved entity, include
  them in `graph["evidence"]`, and expose `mention_evidence` per `MENTIONS` edge;
  simplified `_script()` to emit bare entity quotes under JERE v4 multi-occurrence
  grounding.
- Upgraded `graph-viz.js` & `studio.css` with exact mention span refinement for
  sentence-level entity quotes, passive clickable relation annotations &
  predicate pills (`Show relations` toggle) synced with `graph.supports`,
  non-dropping co-spanning entity pills, `repOf(...)` click resolution in
  Resolved view, and dual-track entity/relation minimap ticks.
- Verified with `ruff`, `node --check`, Studio pytest (`21 passed` including
  cross-chapter mention/support evidence assertions), and real Chromium
  Playwright checks on both fresh 4-chapter Aurora (`24` entity marks + `12`
  relation pills) and legacy sentence-span (`14` entity marks + `9` relation
  pills) workspaces.

**Baskerville UI handoff — [#132](https://github.com/mylonasc/synirmos/issues/132)
and [#133](https://github.com/mylonasc/synirmos/issues/133).** The bundled
Drammar preset is in [PR #136](https://github.com/mylonasc/synirmos/pull/136);
the novel sample is in [PR #137](https://github.com/mylonasc/synirmos/pull/137).
Both are on `main`. A disposable preview combining them passed Chromium:
**Ontology → Load Drammar narrative (Sherlock) → Preview mapped JSON →
Publish immutable release** published `drammar-sherlock-v2`; **Sources →
Hound of the Baskervilles (15 chapters)** then populated all 15 chapters
in the same workspace. No feature flag or manual file upload is needed.

**Ontology-guided GLiNER/Relex calibration, neuro-symbolic post-extraction
correction, and JERE inline progressive KG context (consolidated onto
`fix/lancedb-hybrid-search-ui` / [PR #125](https://github.com/mylonasc/synirmos/pull/125),
[#127](https://github.com/mylonasc/synirmos/issues/127),
[#128](https://github.com/mylonasc/synirmos/issues/128),
refs [#126](https://github.com/mylonasc/synirmos/issues/126)).**
- **Pillar 1 (#127):** Added decoupled `relation_threshold`, co-occurring-span
  `max_sentence_distance`, `enforce_schema_endpoints`, and deterministic
  span-containment/article-stripped `_endpoint()` matching to
  `GlinerExtractor` and `GlinerRelexExtractor`; added neutral
  `synirmos.extraction.correction` (`CorrectionPolicy`, `CorrectionReport`,
  `correct_candidates`, `CorrectingExtractor`) and
  `canonical_inverse_pairs`/`correction_policy_for_release` in
  `processing.ontology.compiler`.
- **Pillar 2 (#128):** Upgraded `JereExtractor` to `JERE_PROMPT_VERSION = "v4"`
  with `inline_known_entities`, `enable_graph_tools`,
  `allow_repeated_entity_quotes`, `evidence_spans_for`/`locate_all_quotes`,
  `render_known_entities`, and verified reused-entity hydration; wired Pillar 1
  & 2 controls and `CorrectingExtractor` into KG Onto Studio Full.
- **Measured Aurora 4-chapter benchmark results:** `gliner-small-refined`
  `0.59 → 0.91` Rel F1 (`1.00` Ent F1, `66 ms/ch`, `0` gaps);
  `gliner-relex-strict` `0.35 → 0.78` Rel Precision (`10 → 0` schema gaps);
  `jere-strata-inline` `24 → 2` tool steps (`1.00/1.00` F1) and
  `jere-strata-notools` `53.4s → 29.9s` (`1.78×` speedup, `1.00/1.00` F1);
  `jere-gpt41-inline` `14.5s → 11.6s` (`1.00/1.00` F1) and
  `jere-gpt41-isolated` `0.88/0.86 → 1.00/1.00` (`9.5s`, Ch2 abstention
  eliminated).

**LanceDB hybrid projection, multi-channel indexed retrieval, and Studio indexing
fixes (`fix/lancedb-hybrid-search-ui`, [#123](https://github.com/mylonasc/synirmos/issues/123),
[#124](https://github.com/mylonasc/synirmos/issues/124)).**
- **Core LanceDB & hybrid/graph search (#124):** Upgraded projection to
  `graph-hybrid-v5` excluding non-domain bookkeeping nodes and structural edges
  (`PART_OF`/`NEXT_CHUNK`), attached `ReviewedSameAs` equivalence peer/decision
  IDs in entity metadata (keeping indexed text strictly observed), upgraded
  `retrieve_indexed()` to multi-channel seeding (`chunk`, `entity`, `relation`)
  with strict relation policy gating and `include_inferred=True` `ReviewedSameAs`
  bridging, added single-query embedding caching per search on
  `LanceDBHybridIndex`, and improved vector dimension mismatch diagnostics.
- **KG Onto Studio Full indexing UX & native dimensions (#123):** Enabled 1-click
  auto-snapshot + build from `Current graph` in **Index settings**, fixed
  `#index-pin` / `#index-status` synchronization, raised workspace `ReadLimits`
  for multi-chapter graphs, made `BuildRecipe.dimension` optional with native
  dimension auto-detection for OpenAI-compatible/Ollama providers, redacted &
  surfaced concrete embedding error details, and displayed matched entity and
  relation counts in search summaries.
- **Verification (verified locally on `fix/lancedb-hybrid-search-ui`):**
  `ruff format --check .` & `ruff check .` (374 files), `node --check` on
  `studio.js` & `graph-viz.js`, `scripts/metrics.py --check`, `uv lock --check --offline`
  (all 3 lockfiles), `uv build` + `scripts/check_package.py` + Studio wheel
  assets check, core library `1,324 passed, 2 skipped` (**92.58% branch
  coverage**), Studio `20 passed`, examples `41 passed, 1 skipped`, and real
  Chromium Playwright verification (`browser_smoke.py` + 1-click auto-snapshot
  / auto-dimension / hybrid search walkthrough).

**Interchangeable LLM providers, JERE hardening, stage logging, and pipeline
entity linking (`feat/llm-provider-factory` — merged in PR #122 `11a8afe`, [#121](https://github.com/mylonasc/synirmos/issues/121)).**
Implemented on branch `feat/llm-provider-factory` (worktree):
- **OOP LLM provider seam & factory (`synirmos.integrations.llm_providers`):**
  `LLMProvider[ConfigT]`, typed `ProviderConfig`/`ChatModelConfig`/`EmbeddingModelConfig`/`ModelDescriptor`,
  `OllamaProvider`, `OpenAIProvider`, `LLMProviderFactory`/`default_factory`,
  polymorphic `list_models()`, secret-safe fingerprinting, and probing grounds
  wired in `LanceDBHybridIndex.create_indexer`, `JereExtractor.from_provider`,
  `induction_chat_backend_from_provider`, and `document_hybrid_search.py`.
- **JERE hardening & core stage logging:** `JereLimits(max_tool_steps=10,
  request_timeout_seconds=30.0)`, dynamic tool budget in `JERE_PROMPT_VERSION="v3"`,
  omission of graph lookup tools when no graph context is provided, and
  stdlib-only `synirmos.core.logging` (`SYNIRMOS_LOG_LEVEL`, hierarchical
  `log_stage(...)`, credential redaction) instrumented across library stages.
- **Pipeline Entity Linking Phase 1 (#121):** Neutral contracts in
  `synirmos.core.linking`, `EntityLinker` port in `synirmos.core.ports.linking`,
  composable linkers (`ExactNameEntityLinker`, `FuzzyNameEntityLinker`,
  `LLMDisambiguatingEntityLinker`, `CompositeEntityLinker`), `ReviewedSameAs`
  canonicalization, and `apply_link_proposals(...)` with verified exposure receipts.
- **KG Onto Studio Full upgrades:** Named OpenAI-compatible (e.g., Strata) &
  Ollama providers + catalog discovery + startup `OPENAI_API_KEY` seeding,
  interactive Graph + Sources visualization with transparent entity types,
  flexible force-directed layout, Observed/Resolved toggle for `ReviewedSameAs`
  merges, automatic pipeline entity linking with review link overrides
  (`/api/proposals/{handle}/links`), Full reset (`/api/workspace/reset`),
  and collapsible Backend logs drawer (`/api/logs`).
- **Verification (verified locally and pushed to `feat/llm-provider-factory`):**
  `ruff check .` & `ruff format --check .` (374 files), `node --check` on
  `studio.js` & `graph-viz.js`, `scripts/metrics.py --check`, `uv build` +
  `scripts/check_package.py` + `uv lock --check --offline` (all 3 lockfiles),
  core library `1,322 passed, 2 skipped` (**92.63% branch coverage**), Studio
  `16 passed`, examples `41 passed, 1 skipped`.
- **Remaining / follow-up:** Review PR from `feat/llm-provider-factory` into
  `main`; Phase 2 of #121 tracks a bounded agentic entity-linking loop over the
  evolving graph subset and LanceDB-backed semantic candidate generation.

**Full ontology/KG studio ([#116](https://github.com/mylonasc/synirmos/issues/116) — closed).**
The existing extraction workbench changes merged separately in
[PR #115](https://github.com/mylonasc/synirmos/pull/115) (`237c748`). The new app owns
`apps/kg-onto-studio-full/` and its local data, and does not depend on that PR.
The app uses Synirmos for ontology bundles, source capture, proposal staging,
approved supports, same-pin cited reads, reviewed induction, and temporal
identity/support maintenance. The optional `indexed` extra builds a scoped
LanceDB generation from a saved pin with labeled hash-embedding fixtures.
Verified offline/CPU: four API integration tests (publication gating,
independent supports, restart/old-pin replay, release growth, and index
generation binding), Chromium walkthrough of all six stages plus the indexed
path, app wheel static assets, and the library's full quality gate (1281
passed, one opt-in checkpoint test skipped; 92.89% coverage; all examples and
installed-wheel checks passed). Live providers, synthesis and resumable batch
jobs are outside this release (shared-budget recovery remains under #73).
PR #117 follow-up: Turtle is now the primary authoring format. Strict import,
JSON/schema preview, verified companion policy and syntax highlighting passed
focused API and Chromium checks. The Sources tab displays the exact sample it
just captured and can open UTF-8 text files without normalizing unedited line
endings. The fixture workflow remains, but custom sources can now use GLiNER2.5
or JERE over an explicitly configured local Ollama server, and select a subset
before approving. Ontology induction accepts chosen source chunks with local
Ollama and carries the Turtle namespace to the new release. Evidence: cached
GLiNER2.5-small on CPU staged four entities and two relations from a custom
source; the Ollama transport test checks consent, `num_gpu=0`, review gating,
and grounded induction preserving a custom namespace. Hosted providers,
synthesis and resumable job UI remain out of scope. Next: review PR #117;
the original KG Studio continues independently.

Turtle editor follow-up (#116 / PR #117): reproduced a browser loading the
previous JSON editor script at the same URL into the new Turtle page. Versioned
the entry assets, separated the Turtle input identity from the old JSON field,
and made UI responses revalidate. All eight app integration tests passed, and
Chromium populated the Turtle draft and completed the walkthrough with the
stale script still available at its old URL. No workspace data changes or
server restart are required for the static fix when running from this checkout;
reload the page to pick it up.

Workflow map follow-up (#116 / PR #117): the six stages are now clickable
nodes with workspace status, processing arrows, reviewed feedback loops and
dashed connections from Model settings to extraction and ontology evolution.
Reproduced the Sources bug in Chromium: switching saved samples updated the
preview but left the previous sample in the editor. The demo buttons and
captured-source picker now both load the text and select it downstream;
reopening a saved source does not recapture it. Verified all eight app API
tests, the full offline Chromium walkthrough (including 360 px and desktop
connector layout, review status, keyboard navigation and sample switching),
and wheel asset inclusion. No backend or workspace migration is required.
Next: review PR #117.

Extractor/index configuration follow-up (#116 / PR #117): adopted the shared
GLiNER description support and Relex adapter from #115 without taking the
original KG Studio UI. The full app adds validated CPU model controls, including
Ollama decoding and JERE limits. A separate LanceDB configuration node feeds
Graph & search; each immutable recipe binds to an approved pin. Exact/IVF_FLAT
generations coexist, with BM25, vector and fused search and bounded traversal.
Ollama embeddings use loopback with explicit document/query sharing consent;
BM25 makes no embedding calls. Existing hash generations still open without a
migration. Fresh all-extras testing found PyTorch 2.16 dropped the DeBERTa
dependency `torch.jit.script`; the GLiNER extras now constrain PyTorch to <2.16.
Verification: 1291 core tests passed, two opt-in model tests passed separately
on locked CPU dependencies, coverage 92.83%, examples/build/installed-wheel
smoke green. Nine app API tests and the Chromium walkthrough passed, including
both LanceDB strategies, exact-pin isolation and local Ollama test transport
(not real Ollama inference). Live demo on 8776 was restarted on its existing
workspace with the extras; original KG Studio was not restarted. Next: review
PR #117, noting the shared adapter code also present in #115.

Feedback arrows follow-up (#116 / PR #117): make the existing loops explicit
in the workflow map. Separate opt-in graph context for JERE from manual
selection of cited source passages for extraction or ontology evolution.
Reviewed releases feed the compiled extraction schema. No search-result
transfer, automatic rerun, or backend behavior changed. The Chromium walkthrough
verified the three new arrows, accessible labels, and unobstructed routes at
desktop and 360 px; all nine app API tests passed. Refresh the existing app to
load the versioned assets; no service restart or migration is needed. Next:
review PR #117.

Chapter enrichment follow-up (#116, stacked on PR #117): reuse the lexical
`PART_OF`/`NEXT_CHUNK` graph and approved extraction `MENTIONS` links. Add
section-aligned Markdown chunking, chapter tags and cross-chapter inspection in
Studio, with a four-chapter Aurora report. Structural records and reviewed
domain claims remain separate. Verified exact UTF-8 coverage including BOM/CRLF,
chapter membership and adjacency before extraction, 12 reviewed supports across
seven individuals, a cross-chapter citation from one search seed, and replay of
the structure-only pin. Ten API tests and the Chromium walkthrough passed.
Both live GLiNER adapters staged candidates on chapter 2 on CPU (4 entities
each; 2 GLiNER2.5 and 3 Relex relations); Ollama live inference was not run.
The full library gate passed (1,292 tests, two opt-in skips, 92.83% coverage,
examples/build/wheel smoke). No migration or retagging of old captures. Next:
review the stacked follow-up after the base PR. Automatic adjacency expansion,
name-based merging, and cross-chapter synthesis are not enabled by this demo.

Identity-revision and batch-staging follow-up (#116, stacked on PR #118, branch
`kg-onto-studio-identity-batch`): fix two review frictions found in the chapter
demo. A second identity decision for a pair that already had one failed with the
runtime's stale-version rejection. `POST /api/identity/merge` now accepts an
optional exact `revision` target (`entity_id`/`version_id`); Maintain labels
individuals by full entity id, groups them under approved equality decisions,
shows the current record/version for the selected pair, and relabels submit to
"Revise approved identity decision" so a reviewed update replaces that exact
version instead of a stale one. The backend still rejects mismatched pairs,
absent-current and older-version targets, same-individual pairs, and never
treats a fresh decision as a replay; retracted pairs can be decided freshly
again, and history/undo semantics are unchanged. New bounded
`POST /api/proposals/batch` stages up to 8 distinct in-range chunks as one
independent proposal per chunk inside a single read session; Ollama consent,
chunk validation and whole-batch catalog capacity are checked before any model
call, per-chunk staged/empty/failed results keep earlier durable proposals
when one passage fails, and nothing is approved, published, graph-written or
cross-chapter reused inside the run. Reasoning and Maintain views now show
equality classes with the exact record/version each evaluation used. Verified:
thirteen app API tests (new: current/stale/mismatched revision targets, revised
decision exposes one active record with a changed version, undo-then-fresh
merge, batch consent enforced with zero model requests, batch validation and
partial failure, retained `chunk_index`/spans and separate reviews), and the
Chromium walkthrough now merges A. Vale/Ada Vale, revises once, evaluates the
supporting decision version, undoes, re-merges freshly, retracts a support, and
stages a two-passage custom capture via **Stage every chapter** without graph
change. Core suite unchanged at 1,293 passed, two opt-in skips, 93% coverage;
full `scripts/check.py` gate passed. Assets are `studio.css?v=6`/`studio.js?v=7`;
running demos need a restart for the new routes. Delivered as
[PR #120](https://github.com/mylonasc/synirmos/pull/120); next: review it.

[PR #91](https://github.com/mylonasc/synirmos/pull/91) squash-merged at `a08b122`,
raising the backend floor to GestaltDB 0.18.1 and adding cited temporal reasoning,
support revision, opt-in equality and inferred retrieval, and reviewed synthesis.
See the [reasoning guide](../CONTEXT_READERS.md), [ontology mapping and migration](../ONTOLOGY_COMPILATION.md),
and [read measurements](../READ_PATH_PERFORMANCE.md). The integrated LMDB example is
`uv run --locked pytest -qs tests/test_temporal_story.py`. The original plan and
acceptance evidence are [preserved in Git](https://github.com/mylonasc/synirmos/blob/a08b122236962abe5b701d6b0761947b65692bef/EPIC_TEMPORAL_REASONING-v2.md).

Temporal follow-ups:

- [#87](https://github.com/mylonasc/synirmos/issues/87): confirm whether native
  `resolve(infer=False)` over approved facts at each pin satisfies the original
  `resolve_history` requirement. Reversible equality, synthesis, and bounded
  discourse shipped in #91.
- [#89](https://github.com/mylonasc/synirmos/issues/89): integrate and measure
  upstream visibility-checksum reuse ([GestaltDB #621](https://github.com/mylonasc/gestaltdb/issues/621))
  and reduced payload copying ([GestaltDB #622](https://github.com/mylonasc/gestaltdb/issues/622))
  when released. The matching #88 fixture does not replace the broader #71
  workload matrix. Batched commit reads and exhaustive minimal supports
  ([GestaltDB #616](https://github.com/mylonasc/gestaltdb/issues/616)) are outside
  the delivered first-witness contract.

[PR #93](https://github.com/mylonasc/synirmos/pull/93) prepares Synirmos 0.5.0
for PyPI with the already-merged backend requirement and records the [upgrade
notes](../../CHANGELOG.md#050). Published 0.4.0 still resolves GestaltDB 0.17.x.

Post-0.5.0 audit trackers (created from `main` at `df624e7`):

- [#94](https://github.com/mylonasc/synirmos/issues/94) — Core bugs & invariant
  gaps ([#95](https://github.com/mylonasc/synirmos/issues/95)–[#98](https://github.com/mylonasc/synirmos/issues/98)):
  implemented and verified on branch `bugfix-audit-94` (UTF-8 boundary bundle
  chunking & subject encoding/citation guards, `AttemptJournal` discourse/known-context
  fingerprint & `method_version` alignment + `JereExtractor`/`RollingDiscourse`
  fixes, `KnowledgeQuery.direction` conformance & multimodal induction/schema/
  readiness/304-scope/GLiNER guards, read-only Git root-commit diffing, worktree
  handle cleanup, and atomic `fsync` temp writes with `job_id` validation),
  prepared for `0.6.1` release in [PR #112](https://github.com/mylonasc/synirmos/pull/112).
- [#99](https://github.com/mylonasc/synirmos/issues/99) & [#92](https://github.com/mylonasc/synirmos/issues/92) —
  Architectural/structural debt ([#100](https://github.com/mylonasc/synirmos/issues/100)–[#105](https://github.com/mylonasc/synirmos/issues/105))
  and user-facing API simplification (#92): squash-merged to `main` in
  [PR #110](https://github.com/mylonasc/synirmos/pull/110) (`218b6f8`).
- [#106](https://github.com/mylonasc/synirmos/issues/106) — Documentation,
  packaging & repo-hygiene debt ([#107](https://github.com/mylonasc/synirmos/issues/107)–[#109](https://github.com/mylonasc/synirmos/issues/109))
  plus CI deduplication and `0.6.0` release bump: squash-merged to `main` in
  [PR #111](https://github.com/mylonasc/synirmos/pull/111) (`cc30284`).

Flagship narrative example (branch `example-drammar-sherlock`):
`examples/drammar_sherlock` now also carries the offline interactive HTML
explorer and a **default** CPU-pinned real-model extraction flow (library
`GlinerExtractor` with the 74M GLiNER 2.5 pin) publishing under a separate
`resolution:gliner-cpu` source through the same
propose→validate→review→publish→retrieve seam. The curated fixture walkthrough
(reasoning showcase + explorer) is now the `--fixture` override; the offline
suite pins both flows (model flow via injected stub backend, fixture flow via
the deterministic flagship numbers) and the real-checkpoint test stays
`SYNIRMOS_MODEL_TESTS=1`-gated CPU-only, consistent with the #8/#9 live-model
policy. No core API changes; breaking example-CLI change: `--gliner` removed,
model flow is the default, `--fixture` overrides it and `--html` now requires
`--fixture`. The default flow now builds its extractor via
`gliner_for_release(published.release, ...)`, so release class/property names
and definitions condition the checkpoint's open-vocabulary schema; the adapter
gained `predicate_descriptions` (predicate-definition conditioning, included in
the task fingerprint) and `gliner_for_release` now projects predicate
definitions next to class definitions. Observed 74M-checkpoint effect on the
14 scene chunks (CPU, threshold 0.3): more specific typing (e.g.
`onto:physical_clue` 2→16, `onto:action` 5→15, `onto:drama_object` 34→3) with
zero validation gaps; relations at 0.1 threshold publish through the same seam.

A second grounded proposer implementation,
`synirmos.extraction.gliner_relex.GlinerRelexExtractor` (branch commit
`55aedd8`), runs Knowledgator GLiNER-relex checkpoints (joint entity+relation
scoring, arXiv 2605.10108) on the original `gliner` v1 package via a lazy
import behind a new bounded `gliner-relex` extra; the example's default flow
is unchanged (GLiNER 2.5 small, CPU-pinned). Measured A/B on the same 14 scene
chunks against the 42 curated gold relations (CPU, identical label/definition
conditioning): GLiNER 2.5-small proposes 0/8 raw relations at thresholds
0.3/0.1 (2 published, all conf ≤0.13), while `gliner-relex-base-v1.0`
proposes 25/815 raw (8/102 published) and activates the schema's full
narrative vocabulary at 0.1 (`siblingOf` 0.59–0.68 on the real sibling pair,
plus `protects`, `deceives`, `boundTo`, `hasGoal`, `motivatesPlan`). Exact
gold-pair recall stays 0 for both models: 31/42 gold endpoints are curated
abstract names that exist as no surface text, and concrete pairs ground the
right relation onto alias/coreferent spans (e.g. `locatedAt 'black-bearded
spy'→'Hall'` for Barrymore→Hall). Span selection and mention resolution, not
relation capability, are now the binding constraint. Offline conformance runs
against stub v1 models; the real 225M checkpoint test is
`SYNIRMOS_MODEL_TESTS=1`-gated and CPU-pinned.

Wrapper verification outside the example (2026-12-22, CPU): both adapters were
driven over a brand-new maritime mini-ontology (Person/Organization/Location +
bornIn/worksFor/locatedIn) and four non-sherlock texts (fact-dense English,
Greek/accented Unicode, a 1395-word text exceeding `long_above_chars`, and a
blank input), plus a fresh-store facade cycle (publish → ingest → per-chunk
propose → review → publish → prepare_reads → cited retrieval) per model. All
invariants passed for both checkpoints: deterministic re-propose, every
admitted evidence span re-verifies byte-exactly (118 and 309 spans), relation
endpoints bind to same-proposal candidates, ids stay inside the closed schema,
blank input abstains with zero backend calls, and retrieval citation quotes
ground in the ingested bodies. This exercised the real long-document paths for
the first time: the gliner2 `AutoExtractor` provides `extract_long` natively
(single adapter-level call, tail fact still found), and the relex adapter's
own 1024-word windowing produced no truncation and kept the tail fact. On the
long text relex proposed 244 raw relations across windows (188 after dedup,
184 admitted); the validation boundary honestly excluded exactly 4
endpoint-class mismatches (`locatedIn` location→location/person→location) as
`extraction-schema-violation` gaps — closed-world domain/range enforcement
working as designed, no wrapper change required.

KG Studio extractor work (branch `kg-studio-extractor-configs`, 2026-12-22,
all runs CPU-pinned): the studio's GLiNER selection was broken by
`neutral.limits_for(max_model_calls=0)` — present since the app's first commit,
untested for model strategies — so every GLiNER chunk abstained with "no model
calls allowed"; model-backed operations now get the library default call
budget, pinned by a new app regression test that drives `run_pipeline` with an
injected gliner2 stub backend (20 entities with real confidences where the old
behavior produced 0). Library `GlinerProposalReport` gained per-candidate
`confidences` keyed to final local keys (entity max across mentions, relation
scores remapped after truncation), surfaced through both GLiNER adapters into
the studio's previously-always-0.0 confidence display. The studio registers a
new `gliner-relex` strategy behind an app-level `gliner-relex` extra. A new
Extractors tab persists named extractor configurations (JSON under
`KG_STUDIO_DATA`): seeded built-in presets per strategy (CPU-pinned), editable
and resettable built-ins, freely copyable/deletable user copies, validated
through the same field descriptors the forms render, applicable from the Studio
tab's strategy panel. `POST /api/extractor-configs/{id}/test` probes each
backend without a document: Ollama reachability + installed-model presence
(metadata only, never loads a model) and one real probe extraction through the
neutral boundary for GLiNER/GLiNER-Relex (first use may download weights).
Verified live: heuristic 8 entities; GLiNER2.5-small 6 entities/2 relations in
3.8s; GLiNER-Relex-base 6 entities/4 relations in 4.3s (relation-first margin
reproduced in-app); Ollama 5 models listed. App suite 24 tests; repo suite
1292 tests green.

KG Studio label descriptions (same branch, 2026-12-23): the GLiNER backends do
support short label descriptions — gliner2 conditions both entity and
relation schema entries (`entities({label: description})` /
`relations({label: description})`), while gliner-relex v1 conditions only
entity labels (relation descriptions are recorded in the task fingerprint as
soft guidance, never round-tripped). The studio now exposes this where it
exists: `PredicateSpec` gained a `description` field (classes already had one),
the Schema editor shows a "Short description (GLiNER hint)" input for classes
and predicates, and both GLiNER adapters forward non-blank descriptions as
`label_descriptions`/`predicate_descriptions` to the library extractors, which
fold them into the task fingerprint and backend conditioning. Strategy
descriptor details state the per-backend support level, and the extractor-config
probe schema carries example hints. App suite 26 tests (new: stub-gliner schema
assertions pin the exact description maps reaching the gliner2 backend, plus a
relex adapter forwarding test); live CPU probe with hints extracted 6
entities/2 relations in 4.2s; repo suite and gates green.

The four starter presets now carry one-line descriptions for every class and
predicate so GLiNER conditioning is exercised out of the box (guard test: no
preset label ships blank). Measured on the research sample with the cached
small checkpoints (CPU): class descriptions raise resolved entities
24→27; predicate descriptions condition gliner2.5-small toward true relations
but shift relation scores down (a correct `affiliated_with` scores 0.155 with
hints vs 0.305 without), so the descriptor tells users to retune the threshold
when enabling hints (0.15 recovers 4 true relations). Relex relations are
unaffected by predicate hints by design (v1 bare relation labels).

The table below covers the original shared infrastructure.

| Track | Current capability | Remaining acceptance |
| --- | --- | --- |
| D0–D2 / #11–#13, closed | Neutral contracts; transactional writer; explicit capture and byte-mapped Markdown/plain-text chunking | Preserve provenance, capability parity and format boundaries in consumers |
| D3 / #14, closed | Pinned, scoped reads and source evidence; empty, in-memory and graph contexts | #7 owns selective reads; #17 verifies integration. A result limit is not a physical-work limit |
| D4 / #15 and #5, closed | Neutral extraction, verified evidence, and durable staging/review | Opt-in agent delivered under #9 |
| #2/#3, closed | Versioned ontology artifacts, v4 bundle publication, exact scoped reads, native compilation; frozen v3 reads | Full OWL/SHACL is out of scope |
| #48, closed | Completed ontology simplification track ([REFACTOR-ONTO](EPIC_REFACTOR_ONTO.md)): Stages 0–6 in #49–#55, hardening in #61/#64, superseding the earlier A–E simplification plan | Old Phase B2 (hierarchical retrieval expansion) was rejected in Stage 4; merged-class logical equivalence (old Phase C) remains optional and unimplemented |
| #4, closed | Scoped lexical/vector/hybrid candidates carry pinned record and generation IDs without reprojecting the graph | Performance testing is deferred separately to #71 |
| #6, closed | Reviewed reversible resolution and idempotent publication of independent supports | Published-fact retraction implemented on PR #91 (#81); #43 replay fix is merged |
| #7, closed | Opt-in candidate-first retrieval, exact ontology verification, selective graph reads and citations; lexical reference remains available | Cross-feature verification passed under #17 |
| #8, closed | Offline public-document walkthrough with citations, identity review, historical replay and policy changes | Fixtures are not real-model evaluation; live-model reruns require consent/cost limits |
| #9, closed | Explicitly configured chat-based JERE; optional local GLiNER also implements the neutral extractor interface | Agent evaluation remains opt-in; no live-model requirement |
| D5 / #16, closed / deferred | Frozen resumable document pages, versioned jobs, journal append and pure repository projections | Shared restart and budget recovery is deferred under technical debt #73; not a #17 blocker |
| D6 / #17, closed / [PR #74](https://github.com/mylonasc/synirmos/pull/74) | Both retrieval paths return byte-verified citations for reviewed claims, exclude proposed and later-known passages, and report missing evidence after idempotent replay; CI passed on Python 3.11–3.13. Post-merge verification on `main` re-ran the four `tests/test_integration.py` cases and the `D6_integration` notebook execution test | No performance or crash-recovery gate; #71 owns performance and #73 owns shared recovery |
| #71, deferred | Non-functional testing backlog for scoped search and cited retrieval | Opt-in benchmark harness and workload targets only when requested; not a gate for #4, #7, or #17 |
| #46, closed / [PR #68](https://github.com/mylonasc/synirmos/pull/68) | Bounded reference induction in 0.3.0: byte-grounded corpus proposals, optional same-pin graph context, explicit review and a new ontology release | No automatic indexed induction integration; external bulk onboarding and recurring scheduling are separate |

## Documentation and API review — PR #91

The [learning path](../../examples/onto_kg/README.md) follows one graph from source to maintenance. Keep public guides about supported usage, constraints, measurements and migration. Put issue ownership, proposals and acceptance here or in the [owning epic](README.md). Historical [PR #23 findings](PR23_CORRECTNESS_REVIEW.md) refer to the original review only.

**API friction ([#92](https://github.com/mylonasc/synirmos/issues/92), design follow-up).** The following are proposals, not available options:

| Friction observed | Simplification to evaluate | Acceptance |
| --- | --- | --- |
| `KnowledgeStore.ingest_text` constructs `TextParser` and `LangChainChunker`, collects chunks and evidence lists and returns only the document ID. Custom structure forces callers down to `DocumentMapper`. | Inject the existing parser/chunker ports and expose a reusable capture result. | Same Unicode spans and retries, bounded batches and measured peak memory for a large document. |
| The quickstart needs a profile with four artifact roles even for a deterministic fixture, separate evidence and claim writers, IDs, contexts and pins. | Configure once per run; derive routine lineage from actual components. Keep a direct mapper route for authoritative structured records. | Same rejected proposals, citations and replay as explicit composition. No dummy model or prompt for a parser. |
| `simplified_lifecycle.py` repeats principal, fingerprint, sources and collections in read and write objects. Review decisions, staging IDs and publication receipts are visible plumbing for one link. | Let the host provide separate grants and one explicit publication decision. Carry the decision through internally; expose the trace on demand. | Never infer read authority from writes, auto-approve or auto-join; test denial, independent supports, withdrawal and stale decisions. |
| Rebuilding a reader or index for each query hides the cost of verification. | Make scoped session reuse obvious; separate index construction from queries. | Compare equal grants and data, cold/warm time, scans, commits and RSS; no unbounded cache. |

Documentation gate passed: 23 notebooks executed in fresh processes, local Markdown and notebook links checked, and `uv run --locked --extra rag python scripts/check.py` passed including installed-wheel smoke. The parser example checks a UTF-8/CRLF citation, writes sections and chunks to LMDB and supplies a section to extraction. The docs cleanup shipped in PR #91 without API, persisted format or index changes of its own. API simplification remains #92.

Shared restart must preserve spending and avoid duplicate results (#73). Multi-collection approval needs explicit isolation tests before extending the composer. Repository capture and consumer migration: #19/#20.

## 1. Purpose and scope

Standalone documents and captured repository text share capture, parsing,
chunking, scoped context, extraction, validation, resolution, review, temporal
persistence and cited retrieval. Documents never require fabricated repositories.
Context providers are independently usable without an agent or real model.

Deliver documents and Git/GitHub composition, not new hosting providers, full
OWL/SHACL, autonomous publication, a second graph engine or every item in the
[repository refactoring roadmap](EPIC_REPOSITORY.md). Untracked
`ref_ontokg_files/` is reference material, not a runtime/package dependency.

## 2. Architecture and ownership

```text
explicit text/bytes/files       captured repository text
          |                         | pure projections
          +------------+------------+
                       v
             immutable document revisions
                       v
             pure parsing -> byte-mapped chunks
                       v
                ExtractionSubject
                       |
approved release -> schema/profile    scoped reader -> context/exposure
                       +--------------------+
                                            v
                                  Extractor proposes
                                            v
                         validation -> staging/review -> resolution
                                            v
                               approved publication composer
                                            v
                             mappers -> neutral writer -> GestaltDB
                                            v
                             pinned policy-driven cited retrieval
```

| Owner | Responsibility | Must not own |
| --- | --- | --- |
| `sources/` | Explicit capture and pure captured-text projections | Extraction, hidden crawling, ontology decisions |
| `parsing/` | Structure, original-byte maps, deterministic chunking | Git traversal, DB handles, models, target-code execution |
| `context/` | Read/select through neutral scoped ports | Authorization issuance, graph mutation, handle lifetime |
| `processing/agentic/` (opt-in, #9) | Model/tool loop; unapproved proposals | Canonical IDs, lossy predicate folding, publication |
| `extraction/`, `staging/`, `resolution/` | Admissibility, durable review, conservative identity | Treating schema conformity as factual truth |
| `storage/` | Profiles, mappings, native transactions/history/index readiness | Source acquisition or merge approval |
| `runtime/` | Inject resources/policy/budgets; compose replay and publication | A monolithic universal context object |

## 3. Identity, evidence and time

- Logical document identity is source/native-key qualified, independent of
  collection membership. Equal bytes may share artifacts, never access rights.
- Keep document, revision, content, parse artifact, chunk content/occurrence,
  mention, canonical entity, statement, assertion support and run identities
  distinct. Chunk ordinal and normalized names are not canonical identity.
- Original immutable bytes and half-open byte spans are authoritative. Preserve
  Unicode, CRLF, BOM, repeated text and overlap mappings; never recover provenance
  with ambiguous substring lookup or loader metadata.
- Source validity, observation, justified information horizon and DB commit time
  are independent. Old validity does not justify old knowledge. Readers select
  the eligible historical winner, not merely filter today's latest value.
- Retry identity excludes incidental run IDs; changed payload under the same key
  conflicts. Deliberate new analysis/configuration needs a new versioned identity.
- Distinct supports and positive/negative claims remain distinct. Names,
  embeddings and native scoped equality are signals, not physical merge authority.

Specifications: [documents](../DOCUMENT_CONTRACTS.md),
[graph/context](../GRAPH_CONTEXT_CONTRACTS.md),
[extraction](../EXTRACTION_CONTRACTS.md).

## 4. Storage and scoped reads

Use GestaltDB's native transactions, temporal history and authenticated MVCC
views, not a parallel temporal engine. Bounded neutral batches publish history
and current projections atomically on LMDB. An external journal is a separate
durability boundary recovered through idempotent replay.

Compose immutable profiles deterministically; reject vocabulary, mapping and
reserved-property conflicts. Profile changes produce reviewed migration/index
plans, not automatic data conversion. Writers establish index readiness;
scoped readers never repair indexes or silently fall back to current data.

Runtime issues finite grants and adapter-issued pins, intersects requested
scope, owns bounded sessions and closes them on all paths. Readers enforce
collection/source/approval/time scope on entities, endpoints and evidence before
ranking. Dependency-closed pages and receipts bind exact selection/provider/pin
identity. Deserializing a grant, receipt or pin does not authenticate authority.

Output caps are not physical-work, RSS or deadline guarantees. Native physical
usage is unknown where unmeasured; unsupported requested guarantees fail before
session work. See [readers](../CONTEXT_READERS.md),
[storage](../STORAGE_PROFILES.md) and the [scale review](../GESTALTDB_SCALE_REVIEW.md).

## 5. Ontology, extraction and publication

New releases use immutable v4 bundles with exact native compilation bindings;
activation is last. Scoped loading verifies the approved bundle under the same
pin as retrieval. The frozen v3 member reader preserves historical pins; see
[ontology persistence](../ONTOLOGY_PERSISTENCE.md).

Closed-vocabulary extraction validation is separate from native entailment.
Multiple allowed domains/ranges are alternatives, not several conjunctive
native axioms. Compile the supported logical subset through GestaltDB and record
extraction-only constraints explicitly.

`allowlist_for_schema`, `profile_for_schema` and `propose_and_validate` connect
schemas to any neutral `Extractor`. The runner verifies returned lineage and
validates the proposal; hosts must verify source/access/schema before dispatch.
The agent proposes only. Byte/schema validation, durable review and canonical
resolution remain outside its tool loop. `publish_approved` revalidates approved
staged candidates and preserves evidence, polarity, review and support identity.

`CapitalizedMentionFake` is a test fixture, not a semantic extractor. The
opt-in JERE provider uses LangChain `create_agent` and `StructuredTool`; its
offline integration exercises the provider through review and publication, not
real-model quality or production scheduling.

## 6. Runtime, migration and verification

Standalone document runs have separate configuration, frozen source pages and
explicit continuation/status/gaps. Pure commit-message, work-item-body and
repository-path projections preserve origin identity and source horizons without
fetching. Shared recovery across composed runs remains #16 acceptance.

Prefer one more capable neutral replacement over parallel legacy paths. Document
breaking versions; never reinterpret persisted hashes/envelopes or destructively
convert user stores. Use trusted recapture/reprojection into separately selected
stores. Live handles/models/providers never belong in serializable jobs.

### Studio extraction task lifecycle (#142, #146; follow-up #140)

- **Execution vs. display:** a job fixes the selected source revisions, ontology
  release, mode, provider/model and consent. Plan ordered passage tasks and
  record explicit prerequisites. JERE model invocations and tool calls are
  attempt events, not separately resumable tasks. For progressive context,
  a downstream task depends on the prior published result or an explicit gap
  decision; a fixed-context run need not wait for preceding publication.
- **Ownership:** reuse neutral envelopes, checkpoints and attempt diagnostics
  from `synirmos.runtime`; don't expose the work-item queue as a generic
  scheduler. Run a bounded local task store with one managed dispatcher,
  a small worker pool and serialized workspace writes. Claim tasks durably,
  fence stale attempts, and checkpoint
  artifacts by stable task/operation identity. Prepare immutable inputs and
  authorized context under a short workspace operation; perform slow model
  work outside the workspace lock, using bounded captured inputs or a
  worker-owned scoped read. Validate, stage, review and publish through the
  existing boundaries. Use receipts to reconcile a crash between task and
  graph/staging writes; don't assume these stores commit atomically.
- **Controls:** Pause halts dispatch and lets the in-flight task checkpoint.
  Abort prevents new work and races with authorization of the task's local
  write; it does not retract existing output. Only verified provider support
  can establish remote cancellation;
  a local worker timeout or termination cannot. Resume from a committed task
  or its durable output, not a partial model response. Reconcile usage on
  restart with #16; unknown provider work stays unknown. Archive terminal work
  before adding a distinct purge action for unreferenced artifacts. Prevent
  deletion of active dependencies and never treat archive/purge as retraction
  of reviewed graph history.
- **Studio:** return a job handle without waiting for inference. Poll status
  snapshots for the UI and expose cursor-based task events for clients. Report
  dependency reasons, counts, and elapsed provider wait, never a synthetic
  model completion percentage. Exercise a deliberately blocked fake provider,
  browser reload, duplicate delivery, restart and Stop/Resume. Dependency-aware
  archival remains follow-up scope under #140.

Each slice includes code, focused tests, migration notes and an executable
example. Run `uv run python scripts/check.py` for lint/format, 90% coverage,
example/notebook regressions, metrics, build and installed-wheel checks. Keep
isolation, evidence, corrections/replay and resource-lifetime failures explicit.

## 7. Scope ownership and design decisions

| Owner | Required outcome / boundary |
| --- | --- |
| #10 / D0–D6 | Shared source-neutral contracts, storage/context/runtime and integration gates |
| #2 | Registry, artifact round-trips, collision/merge consistency, immutable releases; seed is optional example vocabulary |
| #3 | Exact immutable persistence, selected native compilation, linked bindings and horizon-safe release reads |
| #4 | Lexical content/occurrence graph and scoped, generation-qualified ranked candidates without a full graph read |
| #5 | Dynamic schema IDs, evidence/endpoint validation, persisted candidates/gaps/reviews; mapper owns writes |
| #6 | Qualified conservative resolution, reviewed reversible merges, distinct supports and idempotent publication; published-fact retraction belongs to #81 |
| #7 | Approved same-pin ontology policy, selective graph hydration and scoped retrieval/citations |
| #8 | Sole final public-document demonstration; licensing, context comparisons, cited answers and measured findings |
| #9 | JERE prompts, tools, model plumbing, exposure adapter, evaluation and agent runtime wiring |
| Refactoring P1/P4/P5 | Only document-relevant seams here; full provider/Git/language migration stays separately scoped |

No full OWL/SHACL, new hosting providers or autonomous publication. Do not add
whole-tracker #9 blockers or treat backend optional features as integrated merely
because they exist. Define workload/SLO targets before claiming scale readiness.

## 8. Slice acceptance

These requirements remain in force; closed tracker status is not a replacement
for evidence. Notebook paths are under `examples/onto_kg/notebooks/`.

| Slice | Acceptance | Executable example |
| --- | --- | --- |
| D0 | Qualified identity/collision and multi-origin/collection tests; independent UTC/time semantics; immutable JSON round-trips; recursive import boundaries; scope/approval/session ownership; logical vs physical limits | `D0_contracts.ipynb` |
| D1 | Repository capability parity on neutral storage; arbitrary non-repository profiles; conflict/provenance checks; bounded native record/byte batches; LMDB history/current rollback; correction/retraction/idempotent replay; explicit indexes; commit-growth measurement | `D1_graph_profiles.ipynb` |
| D2 | Explicit bounded text/bytes/file capture; symlink/decoding/limit cases; shared Markdown capability parity and plain text; Unicode/CRLF/BOM/repeated-text maps; deterministic chunking/cache invalidation; no hidden I/O or execution; bounded batches and byte-growth reporting | `D2_text_sources.ipynb` |
| D3 | Model-free empty/in-memory/backend conformance; future-invisible/older-wins; endpoint/evidence/collection/approval filtering; staged excluded; truncation vs empty; cache identity; pinned concurrent writes; session reuse/close, index checks and honest work instrumentation | `D3_context_providers.ipynb` |
| D4 | Same extraction API for standalone/repository text; interchangeable contexts; supplied Person/Organization/custom predicates; fake-model grounding/cache tests; rejected-never-written; explicit legacy-schema migration | `D4_extraction_profiles.ipynb` |
| D5 | No-DB extraction and indexed standalone/composed runs; preserved PR/commit identities/horizons; pure projections including source-mapped Python docstrings (#36); shared restart and budget recovery deferred under #73; versioned jobs/replay; journal prefix integrity and nonquadratic append characterization | `D5_standalone_and_composed.ipynb` |
| D6 | Synthetic ontology-guided indexing/resolution/replay/scoped retrieval; repository parity; no staged/future leakage; installed-wheel and CI notebook execution; accurate migration/API docs and verified backend scope | `D6_integration.ipynb` |

The deferred #71 performance harness can vary cold/warm reads, corpus growth,
graph degree, scope selectivity, payload sizes and concurrency. It must report
measured work separately from unknowns and limit any claims to the measured
backend and workload. No performance threshold is part of D6 acceptance.

#8 additionally requires a clearly licensed, revision/hash-pinned public corpus,
selection rationale and competency questions; ontology approval through cited
answers; empty/collection/graph context comparisons and repository-text
projection; constraint rejection and approved policy change; separate extraction,
resolution and retrieval measurements; reproducible offline path with labeled
fakes/recordings. Live-model reruns require consent/cost limits, and unavailable
live validation must be reported honestly.

## 9. Dependencies and completion

| Slice / issue | Completion prerequisites |
| --- | --- |
| D0 / #11 | Baseline |
| D1 / #12; D2 / #13 | #11 (independent of each other) |
| D3 / #14 | #11, #12 |
| #3 ontology persistence | #2, #12, #14 |
| #4 lexical/embeddings | #12, #13 |
| D4 / #15 | #11, #13, #14 and the #9 prototype, not tracker closure |
| #5 extraction/staging | #3, #4, #15 |
| #6 resolution/publication | #5 |
| D5 / #16 | #12, #13, #14, #15 |
| #7 retrieval | #3, #4, #6, #14 |
| D6 / #17 | #7; #16 recovery is deferred under #73 |
| #8 final demonstration | #2–#7, #17 |

These are completion gates, not a ban on independent preparation. #1 owns
#2–#8 and architectural child #10; #10 owns #11–#15 and #17. #73 owns deferred
#16. #9 is related, not a
whole-tracker blocker. Do not block a parent on itself or merge either feature
branch automatically.

Completion means documents are independently capturable, parsable, extractable,
indexable and queryable through interchangeable scoped contexts; repository
evidence composes through the same seams; and #8 demonstrates traceable results.
It does not mean every refactoring, governance or optional backend capability
has shipped.
