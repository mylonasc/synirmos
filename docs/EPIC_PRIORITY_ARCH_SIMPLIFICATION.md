# Priority epic: simplify knowledge acquisition, graph reuse and agent context

**Parent: [#154](https://github.com/mylonasc/synirmos/issues/154) · `arch-refactor`**

## Execution status and LOC ledger

**Ingestion performance ([#250](https://github.com/mylonasc/synirmos/issues/250)):**
GestaltDB 0.18.6 ships the LMDB retry-ID improvement for
[GestaltDB #627](https://github.com/mylonasc/gestaltdb/issues/627). The shared
dependency floor and root and Studio locks are updated. The one-File probe
eliminated strict retry-miss commit visits in all five cases; deep-new fell from
14.11 to 5.85 ms, while wide-new was essentially unchanged. Verified 13
Explorer/Intelligence API tests, eight Explorer browser workflows, both Studio
suites (26 and 94 tests), and opening an indexed 0.18.5 snapshot on 0.18.6.
The full Python gate, including the installed-wheel smoke test, passed.
Three matched fresh `langchain-ollie` builds per release reduced median wall
time from 99.71 to 87.70 s (12.0%) with matching output counts, gaps, source
bytes, and index readiness. The separate profiled builds went from 6,903 strict
retry-miss history visits to zero. Destination-history prefetch and audit
rose from 13.10 to 69.59 profiled seconds and support merging still took 37.59 s.
Next: isolate destination-history decoding and audit costs under [#248](https://github.com/mylonasc/synirmos/issues/248)
before changing fresh-store batching. The 0.18.6 integration is on the Explorer
usability branch, not merged or published as a Synirmos release.

[#249](https://github.com/mylonasc/synirmos/issues/249) reuses the existing pinned
session path for local support reads. Tests cover zero/one native opens, cleanup
on failure, and support replay. The fixed-seed probe dropped from 79 to 44 commit
reads; a 24-file checkout replay dropped from 39.3 s to 32.6 s, with identical
file-stage counts. [#248](https://github.com/mylonasc/synirmos/issues/248) and
[#231](https://github.com/mylonasc/synirmos/issues/231): metadata-only audits no
longer detach unrelated native versions (2,334 → 1,818 copies in the wide-seed
probe; 1,299 decodes unchanged). The [cross-version probe](READ_PATH_PERFORMANCE.md#ingestion-history-probe-250)
measured 151.78 → 98.32 → 65.38 ms on the wide update (baseline 0.18.1 →
baseline 0.18.2 → PR on 0.18.2). Unreleased `main` was similar to 0.18.2.
No API, data or dependency migration for the performance changes. PR #251 also
prepares 0.7.1; the changelog covers the earlier governance changes on `main`.
The root and both Studio app locks track the new editable package version.
The [0.18.3 integration](https://github.com/mylonasc/synirmos/pull/252),
read-side readiness copy removal ([#253](https://github.com/mylonasc/synirmos/pull/253)),
bounded same-pin ABox indexing ([#256](https://github.com/mylonasc/synirmos/pull/256),
closing [#255](https://github.com/mylonasc/synirmos/issues/255)), and commit-local
targeted hydration ([#257](https://github.com/mylonasc/synirmos/pull/257)) shipped
in `0.7.2`. `0.7.3` adopts GestaltDB `0.18.4` (`iter_node_versions_batch` /
`iter_edge_versions_batch`, targeted snapshot decoding, and MVCC view-prefix
reuse) across write admission, targeted reads, and range reads, cutting 1,000-specimen
warm ABox hydration by 40% (`176.19 → 105.67 ms`, `2,026 → 318` decodes) and
deep-update ingestion by 30–44%. `0.7.4` adopts GestaltDB `0.18.5`
(skipping full-commit decode of verified assertion-only horizon commits in
`open_temporal_view()`), dropping warm view opens from `18.97 → 0.23 ms`,
cutting 1,000-specimen ABox decodes to `118` (1:1 with hydrated audits, `0`
payload copies), and cutting `wide-update` ingestion from `36.70 → 29.83 ms`
(`526 → 270` decodes). Remaining 100k warm-search SLO validation
([#231](https://github.com/mylonasc/synirmos/issues/231)), write-admission
horizon tuning ([#248](https://github.com/mylonasc/synirmos/issues/248)), and
fresh-workspace seeding ([#254](https://github.com/mylonasc/synirmos/issues/254))
stay tracked under `#250`.
The explorer's [original one-File trace](../apps/repo_graph_explorer/README.md#ingestion-timing-89)
records the 0.18.1 baseline (627/758 s in `get_commit` on a 120-file replay).

**Explorer ingestion rebaseline (#250):** confirmed the usability branch
contains current `main` (`e66b90a`) and uses Synirmos 0.7.4 / GestaltDB 0.18.5.
The original Explorer branch still uses 0.7.0 / 0.18.1. The pinned
[`langchain-ollie` replay](../apps/repo_graph_explorer/README.md#langchain-ollie-replay-on-synirmos-074)
took 365.69 s on the original stack and 101.95 s on the current stack: 94.58 s
for file/history observation ingestion, 5.82 s for the index, and 0.41 s for
parsing, with original snapshot counts, gaps, and blobs unchanged.
`--commits 0 --no-index` cut this to 63.90 s. Python 3.13 eliminates
four parser gaps on newer syntax; the version comparison holds Python at 3.11
for parity. The separate profiled replay isolated 84.55 s in retry-ID checks,
38.17 s in support merging and 12.85 s in publication (profiled totals).
Those measurements predate the GestaltDB 0.18.6 integration above. Keep using
this workload to evaluate safe fresh-store batching
([#254](https://github.com/mylonasc/synirmos/issues/254)).

**Explorer app follow-up:** synchronized the explorer branch with `main` (0.7.4)
in a separate worktree. Runnable Cypher projections, paged typed connections,
graph navigation, and EOF-safe previews are implemented without snapshot migration.
The first real browser run caught a hybrid search result type mismatch; fixed
and verified through exact source citations. Full Python quality gates passed,
plus 11 app Python tests, four UI tests, four fixture browser workflows and two
browser workflows on the [pinned tf_gnns demo](../apps/repo_graph_explorer/README.md#real-repository-demo)
(157 listed files, hybrid index ready). Implementation pushed as `da13fcc`,
not merged. The CI job uses the offline fixture. Index-free literal search
([#261](https://github.com/mylonasc/synirmos/issues/261)) now filters before
capping results and opens captured citations without creating an index; 12 app
tests and five browser workflows passed; pushed as `6de526d`. Snapshot-pinned
view links and a bounded node/source handoff ([#262](https://github.com/mylonasc/synirmos/issues/262))
passed seven fixture and two real-repository browser workflows, including link
rejection across independently built snapshots of the same commit and clipboard
provenance checks on `tf_gnns`. Seven frontend unit tests passed. Next: review
the branch and rerun the fixture job in CI. [#263](https://github.com/mylonasc/synirmos/issues/263)
adds multi-select filters to the current plot rather than rewriting a Cypher
query or rescoping traversal; label browsing remains separate. Compatibility uses
compiled ontology domain/range alternatives. Verified with 10 frontend unit
tests, 12 app Python tests, eight fixture and three demo browser workflows,
including empty matches and saved view round trips. Next: review the branch and
run the CI fixture job. This does not change #250.

**Integration branch:** `priority-api-simplifications` (planning baseline `9051be9`,
Synirmos 0.6.1, GestaltDB 0.18.1). Treat target examples as proposals except where
verified below. Keep this table terse (one row per milestone; link PRs/issues for
details instead of appending prose walls).

**Code & docs anti-bloat ([#177](https://github.com/mylonasc/synirmos/issues/177)):**
Track physical LOC (`src/synirmos`, `tests`, `docs` + root markdown) and Radon SLOC
via `scripts/metrics.py` on every slice. Do not defer all legacy deletions to S8/S9:
triage early vs. incremental (S4–S7) vs. deferred (S8–S9) retirements under #177,
and retire directly superseded code/docs in-slice as new paths reach parity.

| Milestone / PR | Status | `src` LOC (SLOC) | `tests` LOC | Docs MD LOC | Verification |
| --- | --- | ---: | ---: | ---: | --- |
| Baseline `9051be9` | Planning | 40,314 | ~35,944 | 8,511 (`docs/`) | 10 sub-issues (#155–#164) |
| S0 [#155](https://github.com/mylonasc/synirmos/issues/155) ([PR #166](https://github.com/mylonasc/synirmos/pull/166)) | Merged `610aa1e` · closed | — | — | — | 1,396 tests (92.56%), probes + [S0 workloads](S0_REFERENCE_WORKLOADS.md) |
| S1A/B [#156](https://github.com/mylonasc/synirmos/issues/156) ([PR #167](https://github.com/mylonasc/synirmos/pull/167), [PR #169](https://github.com/mylonasc/synirmos/pull/169)) | Merged `bd69703`, `ae686ea` | — | — | — | 1,419 tests (92.64%); `KnowledgeBase` + `Ontology` |
| S2A–C [#157](https://github.com/mylonasc/synirmos/issues/157) ([PR #168](https://github.com/mylonasc/synirmos/pull/168), [PR #170](https://github.com/mylonasc/synirmos/pull/170)) | Merged `c0b965a`, `35af71f` | — | — | — | 1,432 tests (92.42%); `Enricher` + Python/Git/MD/path/row adapters |
| S3 structural, replacement, binding, supports [#158](https://github.com/mylonasc/synirmos/issues/158) ([#171](https://github.com/mylonasc/synirmos/pull/171)–[#174](https://github.com/mylonasc/synirmos/pull/174)) | Merged `428492c`..`7058084` | — | — | — | 1,453 tests (92%); `ingest`, `cypher`, `replace_text`, `observation`, `withdraw_observation` |
| S3 versioned multi-lang & ontology [#158](https://github.com/mylonasc/synirmos/issues/158) ([PR #175](https://github.com/mylonasc/synirmos/pull/175)) | Merged `7cfb2ea` | 43,962 (33,992) | 37,650 | 9,854 (`docs/`) | 1,457 tests (92.28%); `Ontology.structural`/`compose`, `FileVersion`, TS/JS, `ParserRegistry`, `ingest_many` |
| S3 extraction pipeline & anti-bloat [#158](https://github.com/mylonasc/synirmos/issues/158) / [#177](https://github.com/mylonasc/synirmos/issues/177) ([PR #176](https://github.com/mylonasc/synirmos/pull/176)) | Merged `a4be516` | 44,621 (34,713) | 38,013 | 10,248 (incl. root MDs) | 1,463 tests (92.09%), 54 example tests, wheel smoke; `Pipeline` + `extract()` + LOC metrics |
| Early phase-out Buckets 1A–1C [#177](https://github.com/mylonasc/synirmos/issues/177) ([PR #178](https://github.com/mylonasc/synirmos/pull/178)) | Merged `e62209f` | **35,772 (27,387)** | **29,960** | **5,579** | 1,128 tests (91.65%), 51 example tests, wheel smoke; `-8,849` src / `-8,053` test / `-4,670` MD LOC |
| S4 unified retrieval & agent context [#159](https://github.com/mylonasc/synirmos/issues/159) ([PR #179](https://github.com/mylonasc/synirmos/pull/179)) | Merged `a31e2fb` · closed | **37,458 (28,912)** | **30,587** | **5,615** | 1,137 tests (91.55%), 47 example tests, wheel smoke; `kb.sync_index`, `kb.retrieve` (4 modes), `RetrievalContext` |
| S5 filters & bounded reasoning [#160](https://github.com/mylonasc/synirmos/issues/160) ([PR #180](https://github.com/mylonasc/synirmos/pull/180)) | Merged `3cf9bcd` · closed | **38,943 (30,248)** | **31,132** | **5,638** | 1,144 tests (91.41%), 48 example tests, wheel smoke; SQL pushdown, `filters`/`seed_filters`, support isolation, `entity_types`, `reasoning=True` |
| S6 context-assisted ingestion [#161](https://github.com/mylonasc/synirmos/issues/161) ([PR #181](https://github.com/mylonasc/synirmos/pull/181)) | Merged `367f1e0` · closed | **39,995 (31,218)** | **31,697** | **5,653** | 1,149 tests (91.34%), 49 example tests, wheel smoke; `Pipeline` 4 contexts, `ExposureSet`, conservative `#121` linking & feedback safety |
| S7 incremental index sync & recovery [#162](https://github.com/mylonasc/synirmos/issues/162) ([PR #182](https://github.com/mylonasc/synirmos/pull/182)) | Merged `2669f43` · closed | **40,645 (31,778)** | **32,122** | **5,669** | 1,154 tests (91.30%), 50 example tests, wheel smoke; incremental vector reuse, `index_ready`/`index_status`/`last_sync`/`retire_index`, crash-safe resume & S6+S7 fixture |
| S8 governance separation & consumer migration [#163](https://github.com/mylonasc/synirmos/issues/163) ([PR #183](https://github.com/mylonasc/synirmos/pull/183)) | Merged `9f7c018` · closed | **40,896 (31,995)** | **32,526** | **5,740** | 1,159 tests (91.30%), 53 example tests, 42 Studio tests, wheel smoke; `synirmos.governance`, migrated Studio/S0/notebooks/wheel smoke, S6+S7+S8 crash/withdrawal fix & [MIGRATION.md](MIGRATION.md) |
| S9 retire superseded exports & release verification [#164](https://github.com/mylonasc/synirmos/issues/164) (`feat/s9-retire-and-verify`) | Open | **40,857 (31,995)** | **32,723** | **5,744** | 1,163 tests (91.31%), 53 example tests, 42 Studio tests, wheel smoke; top-level governance exports retired, store refusal tests, S0 vs S9 [release evidence](S9_RELEASE_EVIDENCE.md), `README`/`CHANGELOG`/`AGENTS` reconciled |

**Status:** S9 and #154 are closed. The table above records the historical integration milestones.

**Local/governance boundary follow-up (from 0.7.0):** `KnowledgeBase` now opens
the embedded graph directly. The local and hosted entry points reuse document
projection and storage-level admission without loading the hosted facade on the
local path. Git comparisons can carry an observed author name without creating
a person or merge decision. Verified local/hosted isolation and reopening a
pre-refactor graph with its existing index. Source: 54,006 physical lines
(43,425 source lines in `scripts/metrics.py`); tests: 38,249 lines; Markdown:
6,191 lines. [PR #240](https://github.com/mylonasc/synirmos/pull/240) is open for
review. The full gate passed (91.04% coverage, 1,296 library/example tests, 3 opt-in
skips, installed-wheel smoke), as did 54 Studio tests. Reviewed-identity search: [#239](https://github.com/mylonasc/synirmos/issues/239).

**Authorization phase-out & lifecycle simplification ([#241](https://github.com/mylonasc/synirmos/issues/241), [#239](https://github.com/mylonasc/synirmos/issues/239)):**
Retired `synirmos.facade`, `synirmos.governance`, `storage/write_policy.py`,
`ScopeGrant`, `ScopeRequest`, `GraphScope`, `WritePolicy`, `WritePolicyError`,
`TrustedAccess`, and `scoped_session`, and moved the SQLite job queue
(`runtime/jobs.py`, `job_worker.py`, `extraction_jobs.py`) into Studio
(`apps/kg-onto-studio-full/src/kg_onto_studio_full/job_runtime/`). Local and
staged workflows now share `KnowledgeBase` and neutral `ReadView` pins, with
opt-in KG/ontology lifecycle staging (`KnowledgeBase.staging` / `synirmos.staging`,
`publish_ontology`, `stage_ontology_induction`, `apply_ontology_induction`),
bounded reasoning, reversible merges, and synthesis directly on `KnowledgeBase`.
`ReviewedSameAs` equivalence projection/bridging is opt-in
(`include_equivalence=False` default, [#239](https://github.com/mylonasc/synirmos/issues/239)).
`read_view_recipe` is now checked on incremental index sync and pin lookup.
Metrics: **161 modules** (−5), **52,005 physical source lines** (−2,001;
41,804 SLOC, −1,621), **35,815 test lines** (−2,434), **6,186 docs MD lines** (−5).
Verified with full library tests (≥90% coverage), 56 example/notebook tests
(all 24 notebooks + Drammar Sherlock), 120 Studio tests (94 full + 26 studio),
and installed-wheel smoke.

**Workspace package modularization ([#245](https://github.com/mylonasc/synirmos/issues/245)):**
Split monolithic `src/synirmos/workspace.py` (2,142 LOC) into the
`src/synirmos/workspace/` package (`kb.py`, `models.py`, `ingest.py`,
`documents.py`, `retrieval.py`, `lifecycle.py`, `reasoning.py`) with zero
breaking API changes and zero duplicated method signatures.

**Repository demo ([#213](https://github.com/mylonasc/synirmos/issues/213), [draft PR #215](https://github.com/mylonasc/synirmos/pull/215)):** [commit-pinned search, navigation, and exact lines](../examples/onto_kg/REPO_DEMO.md) verified on `tf_gnns@86e3c0db` (90 files, 632 passages) and three offline regressions. Full local gate with `rag`: 1,257 tests passed, 90.88% library coverage, wheel smoke passed. One workspace per commit isolates retrieval; shared-workspace Git membership remains in [#214](https://github.com/mylonasc/synirmos/issues/214). Next: integration-branch review.

**Repo Intelligence UI ([#216](https://github.com/mylonasc/synirmos/issues/216)):** [standalone React client](../apps/repo_intelligence/README.md) and loopback API reuse the pinned snapshot and Studio’s renderer without changing Studio. Verified in Chromium on `tf_gnns@86e3c0db`: model-doc graph links, exact directive and code lines, and mobile width. Clean npm build, two frontend tests, and four focused Python tests passed; standalone CI job added. Next: review in draft PR #215.

**Repo Agentic QA ([#217](https://github.com/mylonasc/synirmos/issues/217)):** hybrid retrieval, metadata filters, guarded parameterized Cypher, and byte-grounded docs-to-symbol links verified on `tf_gnns@86e3c0db` (271 links). Live Chromium QA with `gpt-4o-mini` and `text-embedding-3-small` returned a cited answer, successful tool trace and the linked subgraph. Full local gate passed (1,261 tests, 90.66% coverage, package build and installed-wheel smoke); the separate frontend build and three tests also passed. Next: review in #215.

**Repo e2e walkthrough:** added `apps/repo_intelligence/e2e_workflow.py`: a Playwright script that starts the app, walks Explore (filtered search → DOCUMENTS graph → pinned source) and Agentic QA, asserts hybrid mode and bound Cypher parameters, and stores screenshots plus a Markdown manifest under the shots directory (outside the repo, like other generated reports). Passed live on `tf_gnns@86e3c0db` with `gpt-4.1-mini` + `text-embedding-3-small` (text_to_cypher, hybrid search_sources, one bounded read_source, cited answer). `gpt-4.1-mini` pages through files without explicit guidance, so the agent budget is now middleware-bound (8 model/8 tool calls, recursion 60) with a single-range read_source instruction. Provider-backed e2e stays out of CI because it needs `OPENAI_API_KEY`. Full local gate re-passed after the change (1,261 tests, 90.66% coverage, wheel smoke).

## Decision and motivation

Synirmos should let a developer answer three questions with the same knowledge base:

1. What can I learn from these sources, deterministically and with models?
2. What do I already know that would help interpret the next source?
3. Which passages, relationships and justified inferences should an agent see now?

The existing library solves substantial parts of all three. The friction is in
connecting them. A parser author encounters storage profiles to express a known
edge. A local user encounters release administration, access grants, temporal
intervals and staging to try an extractor. A caller of `Session.retrieve()` gets
the lexical path even though multi-channel indexed search exists. A publisher
given no exposure does not automatically find prior knowledge. Adding another
facade over all the same mandatory steps would leave these problems intact.

**Priority:** eliminate unnecessary work as well as public parameters. Lifecycle,
approval, audit and governance serve applications that need them. They do not
define ordinary acquisition or retrieval. Store useful knowledge with its origin;
do not require a review journal, worker, named release ceremony or fake credentials
to inspect it. A local candidate is never implicitly approved. Keep governed
publication explicit and isolated from exploration.

This document supersedes conflicting forward requirements in `PROJECT_SPEC.md`,
the [decoupling](epics/EPIC_DECOUPLING.md), [ONTO-KG](epics/EPIC_ONTO_KG.md),
[repository](epics/EPIC_REPOSITORY.md) and [JERE](epics/EPIC_JERE.md) plans.
Each slice edits the affected specifications, examples, issue dependencies and
guides in the same PR. Mark historical decisions as such; do not erase results
or silently declare old acceptance satisfied. Avoid a second permanent pipeline.

## Runtime design

```mermaid
flowchart TD
    S[Explicit source capture] --> P[Parse and emit structure in one pass]
    P --> D[Deterministic facts]
    P --> T[Passages with owners and metadata]
    T --> E[NER and relation extraction]
    O[Ontology] --> E
    O --> G[(GestaltDB)]
    D --> W[Resolve and write bounded batches]
    E --> W
    W --> G
    G --> I[Search projection]
    I --> L[(LanceDB)]
    G --> R[Context selection and assembly]
    L --> R
    R --> A[Agents]
    R -->|prior committed context| E
    R -->|identity candidates| W
```

| Owner | Responsibility | Avoid |
| --- | --- | --- |
| Synirmos | Explicit acquisition, source maps, deterministic structure, vocabulary, extraction, linking, contextual ranking, provenance and projection updates | Another graph engine or workflow platform |
| GestaltDB | Authoritative graph, indexes, transactions, history, Cypher and supported ontology reasoning | Duplicating these in Python or buffering a second complete graph |
| LanceDB | Rebuildable BM25/vector index over passages, entities and relationships | Authoritative entity identity, policy decisions or independent facts |
| Host / Studio | Trust boundaries, review decisions, job dispatch, progress, operational recovery | Mandatory application setup in the library quickstart |

GestaltDB is a deliberate dependency. Pure parsers and proposers still run without
opening it. The long-term enrichment architecture is **language- and source-agnostic**:
`Enricher`, pure structural `Ontology` fragments (`document`, `code`, `git`) with
typed `DatatypeProperty` metadata, version-addressed `FileVersion` identities, and
`ParserRegistry` define one stable contract toward storage, retrieval and reasoning.
Specialized Git/GitHub or language-specific adapters (such as future optional
Tree-sitter grammars) build richer observations on top of that same interface rather
than introducing parallel storage pipelines. LanceDB is the supported hybrid engine; retain the explicit `rag`
install path so deterministic use needs no embedding service. No automatic remote
calls, hidden crawling or execution of indexed code. No requirement for another
backend, full OWL/SHACL, unrestricted agent Cypher or general reasoning engine.

### Target: one ordinary workflow

Illustrative end state; `embedder` and `extractor` are supplied by the caller.
The workspace owns resources. `Pipeline` describes acquisition choices, not a
job queue. `Enrichment` is a bounded parser contribution. `Ontology` derives
model and graph views. A shared retriever supplies task-specific context.

```python
from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.sources import Directory, GitRepository

ontology = Ontology.load("software.ttl")
with KnowledgeBase.open("./knowledge", ontology=ontology, embeddings=embedder) as kb:
    kb.ingest(GitRepository("./repo"))  # deterministic, no extractor
    pipeline = Pipeline(extractor=extractor, context="hybrid")
    report = kb.ingest(Directory("./docs"), pipeline=pipeline)
    answer = kb.retrieve(
        "How does the gateway authenticate?", mode="hybrid",
        filters={"project": "Apollo"}, entity_types=["SoftwareComponent"],
        hops=2, reasoning=True, max_tokens=1800,
    )
    print(report.diagnostics, answer.to_markdown())
```

Ordinary ingestion returns counts, diagnostics, affected IDs or a bounded iterator
and index readiness, not a full Python graph. Local, explicitly isolated exploration
may inspect extracted candidates with their status. Default agent context and
feedback use eligible committed knowledge only. A host may explicitly select a
restricted exploratory view; it cannot widen a grant or promote a candidate.
Report when the latest batch is not yet eligible or indexed. The example does not
promise that every newly proposed fact appears in the answer.

### Keep the guarantees that affect answers

| Keep | Simplify |
| --- | --- |
| Stable source-qualified IDs; original-byte spans or native structural evidence; distinct supports | Generate identity and evidence internally, expose useful citations |
| Validity, observation and information horizon distinct from DB time | Source adapters derive known times; document local capture defaults and unknowns |
| Read scope before ranking, expansion, inference and citations; one pinned view | Workspace manages sessions; host supplies trusted grants in shared deployments |
| Endpoint integrity, schema admissibility, grounding and bounded processing | Validate at actual trust boundaries; show rejected proposals as diagnostics |
| Replay, corrections, withdrawals, index consistency and configuration identity | Record the minimum needed to reproduce or repair; avoid mandatory full run ledgers |
| Conservative identity and claim status | Never use name similarity, ontology equality or model confidence as approval |

## Stage dependencies and ownership

Dependencies are **direct completion gates**, not a ban on early design or fixture
work. S1 and S2 run in parallel. After S5, S6 and S7 can proceed independently:
S6 initially uses frozen, explicitly rebuilt generations; integrated continuous
reuse is verified in S8. S8 migration inventory can start at S0. Stage headings
below define the scope of each GitHub sub-issue. Lettered slices are ordered
within a stage unless specified. Each slice includes an offline example, focused
tests and migration/spec updates. Prefer small PRs over a package-wide rewrite.

| Stage | Direct prerequisites | Deliverable |
| --- | --- | --- |
| S0 [#155](https://github.com/mylonasc/synirmos/issues/155) | None | Baselines and capability map |
| S1 [#156](https://github.com/mylonasc/synirmos/issues/156) | S0 | Local workspace and shared ontology |
| S2 [#157](https://github.com/mylonasc/synirmos/issues/157) | S0 | Source-neutral enrichments |
| S3 [#158](https://github.com/mylonasc/synirmos/issues/158) | S1, S2 | Native graph mapping and Cypher |
| S4 [#159](https://github.com/mylonasc/synirmos/issues/159) | S3 | Unified retrieval and agent output |
| S5 [#160](https://github.com/mylonasc/synirmos/issues/160) | S4 | Metadata constraints and reasoning |
| S6 [#161](https://github.com/mylonasc/synirmos/issues/161) | S5 | Context-assisted ingestion |
| S7 [#162](https://github.com/mylonasc/synirmos/issues/162) | S5 | Incremental projection and recovery |
| S8 [#163](https://github.com/mylonasc/synirmos/issues/163) | S6, S7 | Governance separation and consumer migration |
| S9 [#164](https://github.com/mylonasc/synirmos/issues/164) | S8 | Retire superseded paths and release evidence |

## S0 — Establish reference workloads and measure current friction

**Why / current:** `examples/onto_kg/simplified_lifecycle.py` sets up policy,
timing, registry export/import and retrieval for one sentence. It demonstrates
passage retrieval, not extraction. `00_quickstart.ipynb` also teaches reviewed
publication. Neither should be the only measure of a first useful graph.

**Target:** executable comparisons of `kb.ingest(source)`, `kb.cypher(...)` and
`kb.retrieve(...)` with the current paths. Record missing capabilities as gaps,
not passing mocks of a future API.

### A. Freeze three small, offline reference workloads

- [ ] Repository: nested folders, Python symbols, Markdown, Git rename, deletion
  and two-parent comparison. Specify expected paths from commit to changed file
  to defined symbol and a supported semantic mention.
- [ ] Technical corpus: aliases, subclass, inverse predicate, ambiguous names,
  conflicting statements and two projects. Specify accepted graph answers,
  citations and a high-scoring forbidden passage.
- [ ] Growing corpus: ingest A, reopen, ingest B, correct A, replay. Include a
  future observation, duplicate text with distinct owners and a withdrawn alias.
  Use synthetic fixtures and labeled fake/recorded model outputs; no credentials.

### B. Measure cost and map dependencies before refactoring

- [ ] Record environment, corpus sizes, public imports/required arguments, user
  steps, native writes, index rebuild work, embedding/model calls, hydrated
  records, latency and bounded memory observations. Separate cold/warm and
  unavailable measurements. Reuse #71 and `docs/READ_PATH_PERFORMANCE.md`.
- [ ] Record retrieval recall at k, correct citations, linking precision/recall,
  relation quality and context tokens where ground truth exists. Decide numerical
  regression budgets for controlled workloads before performance claims.
- [ ] Map consumers including Studio, scripts, notebooks and installed-wheel smoke
  to keep/consolidate/move/retire decisions. Verify the pinned GestaltDB Cypher
  subset, native inference visibility and LanceDB filters with small probes.
  Publish reproduction commands, failures and baselines for S1–S9.

## S1 — Simplify the local workspace and compile one ontology

**Why / current:** `src/synirmos/facade.py` exposes `Synirmos.open`,
`KnowledgeStore.collections_for`, `WritePolicy`, `TrustedAccess`, `RevisionTiming`,
`ReadPoint`, `OntologyGateway.publish`, release selection and `kg.session`.
These express real host responsibilities. Local callers currently manufacture
much of that configuration before doing useful work.

```python
# Current shape, configured host objects omitted
with Synirmos.open(path) as kg:
    release = kg.ontologies.publish(document, at=now, policy=policy)
    doc = kg.ingest_document(key, title, text, source_instance=source,
                             policy=policy, timing=timing)
    with kg.session(ontology=release, access=access, known_at=point) as session:
        ...

# Target
ontology = Ontology.from_dict({"entities": ["Person", "Organization"],
    "relations": {"WORKS_FOR": {"domain": "Person", "range": "Organization"}}})
with KnowledgeBase.open(path, ontology=ontology) as kb:
    report = kb.ingest_text(text, key=key)
```

### A. Local ownership and defaults

- [ ] Ingest and reopen a local text source in ≤10 user lines without creating
  a policy, scope, review journal, collection list or temporal interval. Allow
  structural ingestion without a domain ontology. No dummy repository identity.
- [ ] Distinguish a new local workspace from a governed store; never reopen the
  latter with broader defaults. Test denied reads/writes, explicit historical
  selection, backdated observations, resource closure and idempotent re-ingest.
- [ ] Return concise counts and diagnostics. Keep source clocks and access checks
  in adapters. Reuse existing transactions and release identities; avoid a second
  local storage implementation or a mandatory file export/import round trip.

### B. Vocabulary and native compilation from one input

- [ ] Support a small dictionary and a documented local ontology file subset via
  `Ontology.load(path)`. Resolve IDs, labels, descriptions, aliases, attributes,
  hierarchy and relation alternatives once. Reject unsupported constructs or
  label collisions explicitly; no implicit remote imports.
- [ ] Reuse `processing/ontology/compiler.py`, `extraction/schema.py` and existing
  label adapters. Demonstrate matching GLiNER, Relex, JERE, linking and retrieval
  vocabulary IDs offline. Coordinate #151; descriptions remain model-configurable.
- [ ] Cache by exact ontology/config identity. Show changes invalidate affected
  artifacts without reinterpreting prior data. Test alternative domain/range
  choices versus native inference; entailment cannot approve an extraction.

## S2 — Make parser enrichment a source-neutral extension point

**Why / current:** `core/parsing.py:ParsedDocument` carries text structure.
`runtime/documents.py:run_standalone` returns revisions, parsed documents and
chunks. `ingest_document(parser=..., chunker=...)` accepts adapters, but adding
custom graph facts entails learning storage mapping. `sources/git.py` already
captures `FileChangeRecord`; the Git projection in `storage/mappings/repository.py`
connects snapshots, parents and branches without exposing those changes as facts.

```python
from synirmos.enrichment import parse_enriched

def parse_rows(rows, out):
    for key, description in rows:
        owner = out.entity("Product", key=key, evidence=key)
        out.native_passage(description, owner=owner, locator=f"{key}:description")

batch = parse_enriched(rows, parse_rows, source_instance="inventory", revision_id="snapshot:42")
```

### A. Bounded enrichment contract

- [ ] Accept a joint parser-enricher. Enrichment describes **what a parser emits**,
  not a mandatory processing stage. One conversion and one visit per layout item
  can emit entities, edges, metadata and passages. Do not require a flat text
  representation, a second enrichment walk or a generic splitter. Standalone
  enrichers remain useful when facts come from independent inputs.
- [ ] Native Git comparisons, listings and record streams must work without a
  document, text, byte offsets or even passages. Source plus revision identifies
  the observation. Captured documents are one specialization with byte evidence.

- [ ] Keep parsing pure. Allow incremental entity, relationship and owned passage
  contributions with stable keys, typed metadata, diagnostics and original spans
  or native evidence. Reject missing endpoints, invalid spans and conflicting IDs.
- [ ] Demonstrate a custom enricher in ≤30 lines without DB, model, authorization
  or storage-profile imports. Verify repeated content preserves occurrences,
  Unicode/CRLF offsets, bounded truncation and deterministic replay.

### B. Files, text, symbols and structured records

- [ ] Explicit bounded directory selection, no hidden crawling, symlink escapes
  or code execution. Produce folder containment, Markdown sections/links, Python
  definitions/imports and contextual docstrings using existing parsers.
- [ ] Map a structured record ID and foreign key without a model. Test missing
  targets and ambiguous references; distinguish syntax from inferred semantics.
  Propagate owner, project, path, language and heading to extraction passages.
- [ ] Execute the joint Python AST adapter in the repository workload; prove one
  AST parse of the captured blob, real `DEFINES` edges, scoped import references
  and original-byte docstring evidence. Never run indexed source code.

### C. Git comparisons

- [ ] Project `Commit → HAS_CHANGE → Change` with comparison identity, status,
  old/new paths, object IDs and links to applicable file versions. Cover root,
  merge parents, copies, renames, deletes, binary files and bounded history gaps.
  Mark similarity-based rename detection as such. Do not fabricate diff hunks.
- [ ] Preserve existing branch, snapshot and GitHub evidence. Coordinate #19/#20
  without making provider migration a blocker. Deliver model-free batch fixtures
  for S3 and update `docs/epics/EPIC_REPOSITORY.md`.

## S3 — Stream enrichments and extracted facts into a Cypher-friendly graph

**Why / current:** a caller can inspect a proposal, but the usual route to a
persisted domain assertion goes through `kg.publisher(..., staging_path=...)`,
`publisher.propose(..., session=...)` and `publisher.publish(..., decision=...)`.
Repository and document mappers also produce different shapes. A graph user
should be able to inspect construction results without administering publication.

```python
# Target, trusted local workspace
kb.ingest(GitRepository(root))
rows = kb.cypher("""
    MATCH (c:Commit)-[:HAS_CHANGE]->(d:Change)-[:MODIFIES]->(f:File)
    WHERE c.sha = $sha RETURN f.path, d.status
""", params={"sha": sha})
report = kb.ingest(notes, pipeline=Pipeline(extractor=extractor))
```

### A. One bounded construction path

- [x] Accept S2 joint output directly, including batches with no passages or document.
  Prove one parser invocation during ingestion
  and no re-conversion for graph projection, indexing or extraction. Retain the
  revision, parser/config identity, owner, native locator and layout metadata.
  Rendered text offsets refer to that rendering only. Never manufacture PDF byte
  spans, or pass native-only evidence into a byte-grounding check as verified text.

- [x] Map S2 batches and ordinary document ingestion through shared GestaltDB
  writers. Persist structural, semantic and evidence links in one graph. No
  whole-corpus Python graph, duplicate source capture or staging round trip.
- [x] Demonstrate a simple `extract(passage, schema, context=None)` adapter for
  existing proposers. Generate profiles and budgets internally. Keep independent
  parser/proposer use. Inspect local candidates without claiming approval.
- [x] Structural integrity and grounding are mandatory. Strict versus reporting
  policy controls how schema errors surface; rejected items remain diagnostics,
  never eligible facts. Preserve governed publication rechecks at trust boundaries.

### B. Native graph shape and access

- [x] Specify collision-safe mapping of ontology IDs to native labels/types and
  stable IDs. Run parameterized queries for folders, changed files, classes,
  `Person → WORKS_FOR → Organization` and mixed structural/semantic paths on the
  pinned backend. A user need not traverse administrative records.
- [x] Distinct supports survive deduplication. Withdraw one then the last support;
  test current and historical reads, replay, rollback and correct truth/status.
  Document how candidate and eligible views stay distinct in native queries.
- [ ] Trusted local Cypher is explicit. Do not expose an unrestricted handle or
  write-capable query to agents. Keep scoped readers where native operations
  cannot enforce visibility. Benchmark bounded transactions versus bulk paths
  before selecting optimizations. Document schema/version and safe migration.

## S4 — Unify hybrid search, graph expansion and agent context

**Why / current:** `Session.retrieve()` calls the lexical `retrieve()`. Indexed
callers separately configure `HybridVectorGraphStore.build`, `open_candidates`
and `retrieve_indexed(query, candidates=..., ontology=..., seed_kinds=...)`.
`retrieval/indexed.py` already ranks chunks, entities and relations, reads by ID
and assembles citations. Use it as the starting point; do not rewrite ranking.

```python
# Current: host assembles a pinned candidate session and ontology provider
result = retrieve_indexed(text, candidates=candidates, ontology=provider,
                          mode="hybrid", max_hops=2, max_fanout=8)
# Target: the workspace selects one consistent graph/index view
ctx = kb.retrieve(text, mode="hybrid", hops=2, fanout=8, max_tokens=1500)
print(ctx.to_markdown())
```

### A. One request path and explicit strategies

- [x] Make the existing same-pin historical context requirement visible in the
  API: a local `as_of` shortcut may set both validity and knowledge time; advanced
  reads can use separate instants. Graph/evidence, ontology and search generation
  must match the requested view. Missing historical index is explicit, never
  a current-data fallback. This is not the native local Cypher snapshot option.

- [x] `lexical` (BM25), `vector`, `hybrid` (fusion) and `graph` (IDs/structured
  selection) share selection and assembly. `hops=0` permits seed-only retrieval.
  Document which modes require the extra, index and embedder. No silent fallback
  from a missing embedder, stale generation or incompatible ontology.
- [x] Reuse one query embedding across channels. Test chunk-only, entity-only,
  relation-only and mixed queries. Deterministic order, score provenance,
  fanout/candidate limits, record-version checks and no full graph hydration.
  Measure metadata scans separately from hydrated records.
- [x] Keep explicit no-index lexical reference until parity/migration is decided.
  Do not call a different scorer BM25. Graph-only lookup needs no embeddings.

### B. Assemble useful, bounded context

- [x] Expose `passages`, `entities`, `relations`, `inferences`, `citations` and
  `diagnostics` with JSON and Markdown renderers. Include source locator, status,
  provenance and why each item was selected. Avoid a universal context object
  passed wholesale into every consumer.
- [x] Deduplicate overlapping evidence, retain distinct supports and prioritize
  complete statements with citations over dangling references. Test tight budgets,
  tokenizer/estimate semantics, empty versus partial results, stale IDs, denied
  endpoints and future evidence. Close borrowed sessions on exceptions.
- [x] Compare against S0 lexical and existing indexed outputs. Update
  `docs/SEARCH_PATHS.md`, `docs/RETRIEVAL.md` and an offline agent example.

## S5 — Make metadata filters and ontology reasoning practical

**Why / current:** `retrieval/graph_hybrid.py:_project` primarily projects IDs,
labels, evidence and class/predicate metadata. `integrations/lancedb.py:_prefilter`
can scan serialized metadata to evaluate a callback. `include_inferred=True`
uses selected inverse, symmetric, subproperty and reviewed equivalence steps;
this is not complete native entailment. `Session.reasoning(frozen_reads=...)`
is a distinct advanced path.

```python
# Current, if the projection contains the field
retrieve_indexed(q, candidates=c, ontology=p, include_inferred=True,
                 metadata_filter=lambda row: row.get("project") == "Apollo")
# Target
kb.retrieve(q, filters={"project": "Apollo"}, seed_filters={"language": "python"},
            entity_types=["SoftwareComponent"], include_subclasses=True,
            relations=["DEPENDS_ON"], reasoning=True, hops=2)
```

### A. Filter before ranking and respect boundaries during traversal

- [x] Propagate S2 owner metadata. Define typed columns for common paths, projects,
  repositories, dates, source/document kind, language, author and ontology IDs.
  Specify missing values, multiple owners, ranges, membership and prefix matching.
  Preserve extra metadata. Reject invalid fields/operators; never interpolate
  arbitrary model-provided expressions into backend queries.
- [x] `filters` constrain all returned context; `seed_filters` only narrow starting
  points. Neither broadens host scope. A Python seed may reach allowed project
  documentation; a shared entity must not expose another project's support.
  Verify rank-before-filter counterexample, mixed-owner citations and scoped
  inference. Apply restrictions to both search channels before top-k.
- [x] Push supported predicates into LanceDB and graph restrictions into native
  lookups. Compare selectivity and scan counts with the callback reference. Keep
  unsupported predicates explicit, never ignore them or silently scan unboundedly.

### B. Bounded, explainable reasoning

- [x] Use the S1 ontology for subclass/type selection and predicate expansion.
  Verify inverse, symmetric and subproperty parity with current examples. Add
  selected transitive steps/property chains only where native support, provenance
  and bounds are verified; document unsupported constructs and query visibility.
- [x] Separate asserted and inferred results; include derivation and visible
  supporting evidence. Test cycles, work-limit truncation, inverse direction,
  stale ontology, restricted premises and withdrawal of the last support.
  Do not imply ordinary Cypher sees inferred edges or persist inferred claims as
  independent evidence. Compare reasoning on/off using S0 competency questions.

## S6 — Reuse committed knowledge during extraction and linking

**Why / current:** `KnowledgePublisher.propose(..., exposure=None)` defaults to
`ExposureSet(scope=session.scope)`. The caller must arrange useful prior context.
`context/providers.py`, `resolution/linking.py` and extraction jobs already have
selection, linking and exposure machinery. Reuse it rather than creating an
independent ingestion search engine. S6 can run on explicitly rebuilt snapshots.

```python
# Current
proposal = publisher.propose(doc, extractor, session=session, exposure=exposure)
# Target
pipeline = Pipeline(extractor=extractor, context="hybrid")
report = kb.ingest(next_batch, pipeline=pipeline)
```

### A. Task-specific prior context

- [x] Support `none` (independent), `structural` (owner and parser hints, default),
  `graph` (eligible identities/neighbors) and `hybrid` (also relevant passages).
  Show effective strategy and missing-index behavior. Never trigger a model or
  external call merely by opening a workspace.
- [x] Pin the eligible prior view for a batch. Detect mentions, find exact IDs,
  aliases and compatible types, then use bounded contextual evidence for ambiguous
  cases and relationship extraction. Use the S4/S5 retriever with task-specific
  budgets; do not send whole graphs or generic agent messages to every model.
- [x] GLiNER/Relex use labels and linking hints; JERE receives grounded context
  with separate prior and source fields. Record actual exposure/config identity
  for cache invalidation. Verify with recorded inputs, no provider credentials.

### B. Conservative linking and feedback safety

- [x] Coordinate #121. Ingest “John Smith leads Apollo”, then “Smith introduced
  the gateway” in Apollo. Show an eligible candidate, explain match features and
  preserve ambiguity with a second Smith. Exact source IDs, not names alone,
  support deterministic reuse. No implicit physical merge or approved publication.
- [x] Exclude the current occurrence as independent evidence, disallowed or
  withdrawn facts, future records, out-of-scope identities and unapproved context
  in governed reads. Inferences may guide selection but cannot support themselves.
  Re-run after correction; invalidate cached decisions when relevant context changes.
- [x] Compare independent, structural, graph and hybrid strategies on S0 ground
  truth; report linking errors, relation quality, model calls, tokens and latency.
  Demonstrate stable batch replay and document batch-order effects, including the
  empty first batch. Update `docs/epics/EPIC_JERE.md` and extraction examples.

## S7 — Incrementally synchronize GestaltDB and LanceDB

**Why / current:** `HybridVectorGraphStore.build` and `GraphHybridIndexer.prepare`
use a complete selected graph for generation construction. `open_candidates`
already ranks without full reprojection. Keep that read property and full rebuild
as a repair oracle; avoid rebuilding every embedding after a small change.

```python
# Target: graph commit is authoritative, readiness is explicit
report = kb.ingest(changed_sources, pipeline=pipeline)
if not report.index_ready:
    kb.sync_index()  # explicit writer action, safe to resume
```

### A. Track affected projections

- [x] Record bounded changed IDs/tombstones with the graph commit or provide an
  equivalent replayable native change cursor. Define version, scope, projection,
  model and ontology identity. Include affected ownership, alias, class and
  relation text when an endpoint name, support or visibility changes.
- [x] Reuse parsed content and embeddings only under matching content/config;
  retain distinct occurrences and access boundaries. Separate extraction cache
  identity from embedding identity. Test rename, metadata-only edit, deletion,
  retraction, merge reversal and model/dimension changes.

### B. Safe generation publication and recovery

- [x] Apply bounded incremental updates/deletes and publish readiness only when
  complete. No assumed cross-database atomicity. Inject crashes after graph commit,
  during Lance writes and before publication. Resume without duplicates; leave
  old pinned readers consistent. Never serve stale current answers, widen scope
  or repair from a scoped reader. Surface rebuild requirements explicitly.
- [x] Compare eligible rows, IDs, exact-mode results and citations with a clean
  rebuild. Characterize ANN recall separately. No embeddings on unchanged replay;
  a one-file edit must not re-embed unrelated records. Measure scan, write and
  storage amplification, including deferred native index maintenance.
- [x] Demonstrate incremental reopen and query without a job queue. Document
  backup, rebuild, retirement and unsupported migration paths. Supply the S8
  integration fixture with consistent graph and index revisions.

## S8 — Separate application governance and migrate real consumers

**Why / current:** `KnowledgeStore` exposes publication, merge/unmerge, synthesis,
rule packs and world accessibility alongside ingestion. `runtime/jobs.py`,
`job_worker.py` and `extraction_jobs.py` support Studio's operational needs.
Application behavior should not dictate every parser, extraction or query call.

```python
# Current reviewed route (retain explicitly for governed consumers)
staged_id = publisher.stage(proposal)
trace = publisher.publish(staged_id, decision=decision, original=data)
# Target ordinary route (no approval transition)
report = kb.ingest(source, pipeline=pipeline)
```

### A. Separate by responsibility, not by duplicating logic

- [x] Move queue dispatch, pause/recovery and durable review orchestration behind
  application/extension imports. Keep the shared extraction/linking functions
  usable synchronously. Verify no queue, review journal or release export created
  by ordinary ingestion. Coordinate Studio #140 and #131; preserve recovery and
  governed revalidation for consumers that need them.
- [x] Keep support correction, explicit review decisions, restricted reads and
  replay. Isolate ontology administration, reviewed merges, synthesis, signed and
  possible-world reasoning where still used (#87). Retire unused paths only after
  documenting capability and version decisions. No silent data conversion.
- [x] Check minimal import/install boundaries and each relevant extra. Avoid new
  distributions solely to move files. Keep GestaltDB first-class and the LanceDB
  hybrid workflow documented, tested and accessible through the same workspace.

### B. Migrate and test end-to-end

- [x] Port the three S0 examples, quickstart, custom parser, repository example,
  Studio and wheel smoke to their appropriate new entry points. Run S6 against
  S7 updates: A → index → B → correct A → reopen → retrieve → replay. Test failure
  between commits and an active old reader. Confirm withdrawn facts no longer
  influence subsequent ingestion or new agent answers.
- [x] Update `PROJECT_SPEC.md`, active epics, API guides and outstanding issues.
  Publish an old-to-new call table, data compatibility boundaries and rollback
  guidance. Explicitly name consumers that keep advanced behavior. No unmanaged
  dependency on an API proposed for removal in S9.

## S9 — Retire superseded paths and verify the release

**Why / current:** adding a convenience facade without removing duplicate
orchestration and competing documentation increases maintenance. The target is
one taught construction path, one retrieval service and explicit advanced tools.

### A. Remove obsolete requirements and implementations

- [x] Reconcile S0 inventory with S8 migrations. Remove superseded adapters,
  duplicate workflows, obsolete public exports and compatibility-only fixtures.
  Retain capability tests. Explain any remaining reference implementation and
  which measured need distinguishes it. No removal based on line count alone.
- [x] Verify a clean install and a documented existing-store scenario. Publish
  breaking API, ID, schema, dependency and artifact version decisions in
  `CHANGELOG.md`. Refuse incompatible stores safely; no destructive upgrades.
- [x] Replace default README paths with tested acquisition → query → contextual
  re-ingestion examples; preserve a distinct governed tutorial. Cross-check all
  tracker statuses and remove contradictory forward instructions in `AGENTS.md`.

### B. Demonstrate usefulness and close only with evidence

- [x] Re-run S0 on comparable hardware and inputs. Report user steps, required
  imports, throughput, latency, memory, rebuild work, citation quality, retrieval
  recall, extraction/linking accuracy and tokens. Resolve regressions against S0
  budgets or record an explicit scope decision. Separate fake, recorded and live
  results. No live calls without consent and cost limits.
- [x] Target ≤3 lines to open or load an ontology, ≤10 per basic ingestion or
  retrieval, ≤15 for configured extraction, ≤30 for a custom enricher, one option
  for context reuse and **zero required governance objects** in local examples.
  Count user code consistently, including required configuration.
- [x] Run focused and full quality gates (`uv run python scripts/check.py`),
  offline notebooks, hybrid-extra and Studio regressions, installed-wheel examples
  and repository CI matrix. Link evidence for each child to #154. Document
  limitations and remaining issues before requesting parent closure.
