# EPIC: Decouple sources, graph storage, and context for document-first ONTO-KG

Status: **correctness review failed; PR #23 requires changes and remains unmerged.**
D0/D1 are merged. D2 has substantial implemented capture/parser/chunker work;
later merge-assumed completion claims are superseded by the 2026-11-29 review
below. Closed issue states/review debts do not establish acceptance. #1/#10 remain
open; do not treat the complete decoupled ONTO-KG PoC as delivered.
Audit date: 2026-11-29. Implementation branch: `onto-kg-feature` for shared
ONTO-KG foundations; JERE-agent changes remain on `jere-feature` under #9.
Backend baseline: released GestaltDB **0.17.0**. See the
[capability/scale review](../GESTALTDB_SCALE_REVIEW.md) for tagged evidence,
reproducible probes, and the distinction between native features and planned
synirmos integration. Performance recommendations below are not measured SLOs.

## Execution status — update during delivery

Last updated: 2026-11-29. This section is the live progress record; historical
audit tables below retain their original date and are not current issue status.
Follow `AGENTS.md` for checkpoint, push and technical-debt tracking rules.

- **Correctness-review override (2026-11-29, user-requested):** reviewed the only
  open PR, #23, at `772eea4` against its expanded 94-file implementation and the
  acceptance in sections 7–9. **Changes required, not approval.** See
  [the full review](../reviews/PR23_CORRECTNESS_REVIEW.md) and the independently
  invoked [15 failing regression probes](../reviews/pr23_regressions.py).
  Existing full gates still pass (644 tests/94.40%, 15 notebook checks, build/
  wheel smoke); they miss snapshot/pinning and retraction failures, false physical
  budgets, broken dependency/pagination handling, mixed ontology releases, journal
  retry data loss and job-path escape. Broader local review found 30 failing
  adversarial probes. No production-code changes, issue-state changes or merges
  were made during review.
- **Completion correction:** prior entries below record historical implementation
  checkpoints, not verified current acceptance. The final-demo test never writes
  or retrieves a graph, and its notebook only prints a hardcoded dictionary.
  JERE adaptation, persistent validation/review/publication/support composition,
  exact release membership, cited evidence assembly and source-neutral runtime
  recovery remain unfinished. Review-debt issues are not permission to defer
  these requirements. Recommend reopening #14, #2–#8 and #15–#17 against existing
  acceptance rather than creating duplicate optional-debt issues.
- **Active repair checkpoint (#16, R9/R11/R20):** strict document-job v2 with
  hashed opaque IDs, descriptor-anchored symlink refusal, full envelope/read
  identity checks and atomic no-overwrite concurrent publication is implemented.
  Journal append now commits dedup state only after flush/fsync, durably rolls
  back failed calls (including iterable/cancellation failures), and poisons the
  handle on rollback failure. Device/inode/size/mtime/ctime continuity detects
  same-size intervening rewrites without per-append full-prefix reads. Trusted
  local single-writer assumptions and explicit v1 migration are documented in
  `RUNTIME_COMPOSITION.md`; existing v1 files are untouched. Focused checks:
  **91 passed**; persistent review probes now **2 passed / 13 failed** (I/O probe
  updated to the new append seam, path probe uses a valid current envelope).
  Full gates **pass: 702 library tests / 94.44% coverage**, three repository
  example checks, 15 notebook checks, lint/format, metrics/build/wheel smoke.
  Issues #2–#8 and #14–#17 are reopened against existing acceptance, not optional
  debt. Checkpoint **1298151 is committed/pushed**; PR #23 was retitled and its
  stale D2-only body replaced with repair status/remaining acceptance.
  This repairs local persistence boundaries only, not D5 execution/budget replay
  or full PoC acceptance; all other review blockers remain active.
- **Active scoped-read repair (#14, R1/R2/R3):** implemented native MVCC +
  authenticated temporal-view ownership, exact adapter-issued v2 pins, historical
  ID discovery and neutral-audit verification including payload-free retraction
  timing. Existing in-tree graph consumers/notebooks explicitly issue real pins;
  no invented-pin compatibility fallback or graph-data migration. Native physical
  limits are now honestly unsupported and rejected before session authentication;
  unknown work stays `None`. Retrieval aggregates all call usage. Focused checks
  pass; **24 new ordinary snapshot/restart/tamper/negotiation regressions** pass.
  Full gates **pass: 726 library tests / 94.52% coverage**, three repository
  checks, 15 notebook checks, lint/format, metrics/build/wheel smoke. Persistent
  review probes now **8 passed / 7 failed** (pins explicitly issued and unsupported
  physical guarantees accepted as a truthful failure). Checkpoint is validated,
  committed/pushed as **df33101**. At that checkpoint graph evidence loading
  explicitly refused unsupported use rather than silently dropping knowledge.
- **Active context repair (#14, R4/R5/R17/R25):** implemented dependency-closed
  paging with complete per-page evidence/endpoints, selection-bound bounded
  cursors and correct final-page selection; temporal in-memory winners precede
  querying and ambiguous equal-time versions fail explicitly. Graph receipts
  bind both selector and reader identities. Added neutral evidence profile/mapper
  using the existing temporal writer; scoped graph reads now load evidence under
  the same native pin/audit/horizon. Missing evidence removes dependency closure
  with explicit gaps; corrupt mappings fail integrity. Candidate admission occurs
  before memory selection; unknown bytes are not reported as zero. Focused tests
  pass and the persistent suite is **10 passed / 5 failed**. Full gates pass:
  **752 library tests / 94.56% coverage**, three repository checks, 15 notebook
  checks (D3 now executes native evidence loading/exposure), lint/format,
  metrics/build/wheel smoke. **Committed/pushed as 2b70722**.
  No D3/PoC completion:
  repository evidence publication, cumulative runtime recovery and the validated
  reviewed/cited vertical remain required.
- **Active exact-ontology repair (#3, R6):** replaced global current-member
  reconstruction with an immutable source/release-qualified artifact + exact
  member manifest, all nodes before hierarchy edges, and activation last. Fixed
  source/version keys reject divergent publication; interrupted unactivated
  releases cannot become active. Loader requires complete output, approved
  activation and exact artifact/member fingerprints, preserves creator and
  introduction metadata and honors explicit qualified activation pins. Removed
  superseded retired-member projection; profile/storage v2 migration is explicit,
  with no destructive data conversion. Twelve ordinary regressions cover exact
  membership, partial/replayed/tampered publication, bounded-batch endpoints,
  approval, truncation and pins. Focused checks pass; persistent suite is now
  **11 passed / 4 failed**. Full gates pass: **764 tests / 94.64% coverage**,
  three repository checks, 15 notebook checks, lint/format, metrics/build/wheel
  smoke. **Committed/pushed as e70affe**. Native compiler linkage and
  inherited/merge consistency remain required; #2/#3 are not complete.
- **Active ontology consistency/compiler repair (#2/#3, R15/R16/R24):** merged
  class references now rewrite dependent parents/domain/range alternatives,
  release creation validates consistency, inactive references and derived-ID
  collisions fail, and property self-aliases no longer collide with themselves.
  One immutable v2 extraction schema preserves subclass/property inheritance;
  unknown classes and explicit empty inherited intersections cannot pass as
  unconstrained. Removed the superseded raw registry compiler and migrated its
  notebook/test consumers. A bounded GestaltDB compiler now emits real selected
  logical plans plus exact application/schema/native bindings; multi-alternative
  domains/ranges are explicitly extraction-only, never conjunctive native axioms.
  Focused compilation/conformance tests and notebook checks pass. Full gates pass:
  **784 tests / 94.64% coverage**, three repository checks, 15 notebooks,
  lint/format, metrics/build/wheel smoke. Review suite remains **11 passed /
  4 failed**. **Committed/pushed as e887ebf**. Durable compilation-binding activation, same-pin
  retrieval policy and reviewed publication remain active required acceptance.
- **Active bounded-runtime/fake repair (#16/#15, R10/R12):** one bounded
  standalone page now exposes continuation, partial status and explicit gaps.
  Run-v2 cursors bind frozen source/selection/limits plus parsing/chunking
  configuration/library identity and reject changed resumes. Normal regressions
  exercise multi-page frozen restart/retry and config/data tampering. Relation
  quotes use saved matched coordinates, not substring lookup, including overlapping
  names/Unicode/BOM/CRLF. Renamed the proposer to explicit `CapitalizedMentionFake`
  under `extraction.fakes`, moved neutral subject composition to `extraction.subjects`
  and migrated in-tree consumers without compatibility aliases. Fake semantics
  are still unsuitable as validation or proof of #5/#15 delivery. Focused checks
  pass; persistent suite now **13 passed / 2 failed**. Full gates pass:
  **804 tests / 94.65% coverage**, three repository checks, 15 notebooks,
  lint/format, metrics/build/wheel smoke. **Committed/pushed as 8e6270d**.
  This does not complete cumulative run/budget recovery or the reviewed vertical.
- **Next policy seam decision (#3/#7):** persist verified compilation bindings
  in a new explicit ontology storage/profile v3 artifact; do not mutate/reinterpret
  existing v2 releases. Replace caller-authoritative release objects with a trusted
  application-injected ontology-context provider that reads/verifies through the
  borrowed reader's same grant/pin. The neutral retriever must not import storage
  adapters. A small-corpus retrieval reference will admit one complete bounded
  context and reuse it, rather than repeat whole-scope scans and ignore paging.
  Larger indexed retrieval stays unimplemented, not falsely bounded or scale-ready.
- **Active same-pin compiled-policy repair (#3/#7, R6/R7/R3):** implemented the
  explicit ontology storage/profile v3 format with persisted exact native binding
  under activation; v2 records are not overwritten/reinterpreted. A narrow neutral
  ontology-context port/value contains no storage/native imports. The concrete
  configured provider verifies complete approved activation/artifact/members and
  recomputes the native binding through the borrowed reader's exact scope/pin.
  Caller-authoritative `release=` is removed; approved-only retrieval scopes and
  optional expected qualified activation IDs are enforced. Reference retrieval
  reuses one complete bounded context rather than repeated whole-scope scans or
  partial-page ranking. Citation assembly emits actual scoped evidence quote/
  span/version references; uncited legacy fixtures are now PARTIAL, not fabricated
  cited answers. Notebook 05 now executes real native curated writes, citations,
  old-pin replay and a policy flip instead of inspecting source/hardcoded output.
  Focused tests pass; persistent probes **14 passed / 1 failed** (the old untrusted
  release entry now fails as an explicit breaking TypeError, with new ordinary
  provider/pin/approval/native-tamper tests covering the replacement boundary).
  Full gates pass: **825 tests / 94.60% coverage**, three repository checks, 15
  notebook checks, lint/format, metrics/build/wheel smoke. **Committed/pushed.**
  Curated retrieval is not a validated extraction/review or
  final demonstration; resolution/support/publication/runtime acceptance remains.
- **Active conservative-resolution repair (#6, R8/R18):** replaced name-derived
  global IDs with qualified-mention identity; distinct spellings stay distinct
  until an approved `ReviewDecision` merges them. Pointer-based merges keep home
  mentions/variants with their entity, reverse without survivor leaks, handle
  independent/nested/out-of-order cases explicitly, replay idempotently on
  decision ID and persist via state snapshots. Name overlap is a staged candidate
  signal, not an automatic merge. Ten ordinary regressions cover distinctness,
  replay, review enforcement, alias-during-merge reversal, nesting, restart and
  write idempotence. The persistent unmerge probe now passes with qualified IDs.
  Support-preserving publication with evidence/polarity/review remains required.
  Full gates pass: **833 tests / 94.61% coverage**, three repository checks, 15
  notebooks, lint/format, metrics/build/wheel smoke. **Committed/pushed as 83f7f0d.**
  The persistent suite is **15 passed / 0 failed**.
- **Active staging/validation repair (#5/#15, R19):** staging v2 derives identity
  from operation/payload, excluding incidental run IDs; retries merge run lineage
  into one row instead of duplicating. Bounded paging, record-integrity checks,
  symlink refusal and atomic run-lineage/review rewrites are enforced. Reviews are
  durable guarded transitions (proposed→approved/rejected, approved→retracted,
  rejected→approved) with duplicate/illegal-transition rejection.
  `validate_proposal` rechecks schema admissibility and exact evidence bytes at
  the trust boundary (violations become gaps, byte mismatches fail closed).
  Seven focused regressions cover idempotence, paging/bounds, lifecycle,
  corruption/symlink refusal and validation; notebook 03 stages, replays,
  lists and approves. Full gates pass: **839 tests / 94.33% coverage**, three
  repository checks, 15 notebook checks, probes **15/15**, lint/format,
  metrics/build/wheel smoke. Validated; commit/push follows this update.
- **Decoupling audit (user-requested, in dependency order):**
  - #14 (D3): acceptance maps to ordinary conformance tests — in-memory/backend
    parity, future-invisible/older-wins, collection/approval/endpoint filtering,
    staged-excluded, truncation-vs-empty, cache identity, pinned-view concurrent
    writes (`tests/test_context.py`, `test_read_sessions.py`,
    `test_context_paging.py`, `test_knowledge_contracts.py`: 79 passed; D3
    notebook executes). No new gap found; full-gate reconfirmation pending.
  - #15 (D4) CLOSED 2026-11-29 with evidence-mapped comment. Neutral boundary
    (identical standalone/repository APIs, interchangeable contexts, custom
    predicates, fake-model closed tests, rejected-never-written, legacy schema-v2
    rejection) was already covered here (`tests/test_extraction.py`, D4
    notebook). The remaining facade/agent side was re-implemented on
    `jere-feature` under #9 (sync `1862c40`, neutral re-implementation
    `66c53ce`, `create_agent`+`StructuredTool` rewrite `86b6255`, epic record
    `0a9c527`; 16 focused tests, full gates green): `ExposureParsingContext`
    validates host-delivered records against exposure receipts, the provider
    mints no canonical IDs and folds no predicates, and all eleven core
    contracts it touches are byte-identical between `origin/main` and
    `origin/onto-kg-feature` (verified by diff) — no code merged or
    duplicated across branches. #9 stays open for staged agent follow-ups.
  - #16 (D5): journal/job/standalone-page/budget-checkpoint evidence verified
    (107 focused tests). Added pure `sources/projections.py` document views for
    captured commit messages, work-item bodies and repository paths with
    `OriginReference` bindings and no fetching (D5 notebook demonstrates;
    ordinary projection regressions pass). Docstring projection stays explicitly
    deferred to #36 and is not a silent gap. Remaining: runtime shared recovery
    (shared budget ledger persistence across composed runs/failures).
  - #17 (D6): synthetic corpus passes ontology-guided indexing, resolution,
    replay and scoped retrieval (`tests/test_integration.py`, now with an
    explicit staged/proposed/future leakage test); repository example checks
    unchanged; installed-wheel and notebook execution in CI; characterization
    benchmarks report timings without SLO claims. D6 notebook now runs the
    composed path itself (index, resolve, idempotent replay, cited retrieval,
    policy flip via tag change is covered by notebook 05, future-decoy
    exclusion). Remaining: workload/SLO targets and broader backend coverage
    before any scale-readiness claim (per plan, characterization only).
    Full gates pass: **845 tests / 94.30% coverage**, three repository checks, 15
    notebook checks, probes **15/15**, lint/format, metrics/build/wheel smoke.
    Validated; commit/push follows this update.
  - Parent #10 stays open as the prerequisite track; no issues closed, PR #23
    unmerged.
- **Active embedding-honesty repair (#4, R21/R22/R23):** true cosine with
  zero-vector/dimension failures; explicit admitted/complete search outcomes
  instead of silent prefix top-k; caller-supplied stored model identity with
  anonymous vectors refused. Focused regressions and notebook 02 cover
  normalization, explicit truncation and model binding. Full gates pass:
  **845 tests / 94.31% coverage**, three repository checks, 15 notebook checks,
  probes **15/15**, lint/format, metrics/build/wheel smoke. Validated;
  commit/push follows this update. Measured ANN strategy, index/snapshot/
  deletion identity and workload/SLO targets remain required (#29 is not a
  waiver); #4 stays open.
- **Active support-preserving publication repair (#6, R13):** `ResolvedMapper`
  v2 persists evidence IDs, polarity, review provenance and assertion/statement
  identity (relationship IDs derive from assertions); `publish_approved`
  enforces APPROVED reviews, schema/byte re-validation, qualified resolution,
  evidence publication and idempotent replay. Five focused regressions cover the
  cited vertical, replay, rejection, tampering and review gating; in-tree
  scaffolding and the hand-built retrieval edge are migrated. Full gates
  pass: **850 tests / 94.16% coverage**, three repository checks, 15 notebook
  checks, probes **15/15**, lint/format, metrics/build/wheel smoke.
  **Committed/pushed as 9235ccb.** Published-fact retraction remains later #6 work.
- **Active final-demo vertical repair (#8, R14):** the CC0 test/notebook now
  execute capture through cited retrieval and a policy flip on a disposable
  store: per-chunk staging/approval, chunk-evidence linkage for cited chunks,
  support-preserving publication, byte-verified citations, old-pin replay and
  `contextualizing`-off traversal removal. Competency answers ("Ada" plus
  supporting works_for relations with byte-verified quotes) and retrieval
  timings are now recorded in the test and executed notebook; broader workload
  characterization/SLO targets remain explicitly out of scope (characterization
  only). #8 stays open pending final acceptance reconciliation. Full gates
  pass: **850 tests / 94.19% coverage**, three repository checks, 15 notebook
  checks, probes **15/15**, lint/format, metrics/build/wheel smoke. Validated;
  commit/push follows this update.
- **Slice reconciliation (#2, #3):** verified against original acceptance
  without code changes — registry collisions fail, merges supersede with
  reference rewriting, releases immutable, TOML/JSON round-trip, `validate_triple`
  and immutable v2 `compile_schema` with inheritance, native compiler bindings,
  exact v3 membership/activation with complete-output admission, and same-pin
  compiled policy (ontology suites: 45 passed; notebooks 00/01 execute).
  **#2 and #3 closed 2026-11-29** with bullet-mapped evidence comments after a
  no-skip verification; review debts #28/#34 stay open until PR #23 merges.
- **Slice reconciliation (#4, #5, #7):** verified without code changes —
  #4 lexical chunks/co-located vectors/true-cosine/explicit admission/model
  identity (honesty repairs done; ANN strategy, index/snapshot/deletion
  identity and workload/SLO targets remain under #29/characterization, not
  waivers); #5 closed vocabulary, byte-verified validation with explicit gaps,
  operation-identity staging, durable approve/reject/retract reviews, notebook
  03 executes validate/stage/replay/list/approve; #7 same-pin approved policy,
  one complete admitted context, actual cited evidence, explicit truncation
  refusal, tag-flip behavior (notebook 05 executes). Focused suites: 38 passed.
  #14 closed 2026-11-29 with bullet-mapped evidence (review debt #25 stays open
  until PR #23 merges); #4/#5/#7 stay open as recorded below.
- **Issue audit (user-requested, 2026-11-29):** closed #2, #3 and #14 after
  verifying every acceptance bullet against in-branch evidence (tests green, no
  skips, notebooks execute in CI, breaking changes documented). Closure comments
  map each bullet to its evidence. Deliberately left open:
  - #10/#1 parents (children remain), #9 separate tracker.
  - #15 CLOSED 2026-11-29: neutral D4 boundary done + legacy-schema rejection
    pinned here; agent-side facade/provider re-implemented on `jere-feature`
    (`1862c40`/`66c53ce`/`86b6255`/`0a9c527`, 16 focused tests, full gates
    green) with byte-identical core contracts verified across branches.
  - #5: own scope implemented (closed vocabulary, byte-verified validation,
    operation-identity staging, durable reviews, notebook 03); #15 edge now
    resolved. Integrated 2026-11-29: neutral seam `extraction/profiles.py`
    (`allowlist_for_schema` verbatim classes/predicates with domains downstream,
    `profile_for_schema` binding schema fingerprint + ontology release,
    `propose_and_validate` running any `Extractor` port implementer through the
    same boundary) with 9 focused tests (`tests/test_extraction_seam.py`:
    verbatim allow-list, release binding/mismatch, conforming acceptance,
    unknown-class gaps, JERE-shaped polarity preservation, lineage/port
    rejection, release-change invalidation, import boundary). The JERE-side
    `ProposerVocabulary` consumes exactly these two lists as sets (fingerprint
    over sorted sets, verified against `jere-feature` source); the `Extractor`
    port is byte-identical across branches and `BasicJereProvider.propose`
    matches the runner's expected signature. Full gates pass. #5 CLOSED
    2026-11-29 with bullet-mapped evidence; review debts stay open per terms.
  - #4: ANN strategy, index/snapshot/deletion identity, workload/SLO (#29).
  - #6: published-fact retraction.
  - #7: recall@k/context-precision metrics logging, indexed retrieval (#29).
  - #16: runtime shared budget recovery; docstrings deferred to #36.
  - #17: full workload matrix (characterization only so far).
  - #8: final acceptance reconciliation.
  - Review debts #24/#25/#27/#28/#30–#35/#37/#38 stay open until PR #23 merges
    per their terms; #29/#36 are genuine deferrals; #19/#20 untouched.
  PR #23 remains open and unmerged; no closing directives were added to any
  commit.
- **Next concrete action:** continue with remaining #6 published-fact retraction
  vs #8 workload/characterization write-up, or pause for user review.
  Repair is authorized by the user's “ok start fixing”; provider scope is unchanged.

- **PoC priority revision (2026-11-28):** the user needs the first decoupled
  ONTO-KG PoC by **2026-11-29**. Absolute priority is removal of Git/GitHub
  assumptions from the shared path, with existing capabilities, quality,
  maintainability and reuse preserved. Deliver the smallest complete vertical
  path: explicit text capture → shared pure parsing/chunking → scoped context →
  ontology-constrained grounded proposals → validation/staging/review → neutral
  atomic persistence/replay → cited scoped retrieval. Use a small synthetic
  offline corpus first; do not claim final #8 or real-model quality from fakes.
  Avoid speculative registries/backends/options. Optional provider transports,
  governance UI, richer reasoning/export and large-corpus acceleration are not
  PoC prerequisites; track concrete newly deferred work with evidence in techdebt
  issues, not untracked TODOs. Provenance, isolation, bounded inputs, grounding,
  review, corrections/replay and regression gates are never deferred for speed.
  Slice completion/DAG remain unchanged unless an explicit reviewed scope change
  is recorded; a first PoC is not full D0–D6 acceptance or scale certification.
- **Historical implementation stage (superseded by review above):** PR #23 grew
  from D2 to later D/ONTO-KG checkpoints under the merge-assumption instruction.
  That allowed continued work without manual merge; it did not waive correctness
  or prove the later slice acceptance.
- **D1 merge reconciliation:** the user merged PR #22 as `919d405` on
  2026-11-28. The feature branch fast-forwarded to that merge, preserving D2
  changes and user reference/swap files. D1 code is now merged with its recorded
  full-gate evidence; #12 is reconciled/closed, not parent #10, broader #20 or
  any later acceptance. D3 is unblocked.
- **D2 lexical PoC delivered as PR #23 (2026-11-28, PoC due 2026-11-29):**
  Shared `TextParser` plus `DocumentParser` port and minimal lexical
  `DocumentMapper` are implemented. Markdown structure is shared
  (`parsing/markdown.py` reused by `processing/repository/content.py`);
  repository snapshot/code coordination is now explicitly specialized without
  duplicating Markdown. Standalone capture→parse→chunk→neutral-write→read runs
  offline on a disposable store in the D2 notebook (five code cells). Full
  gates pass: **586 library tests/94.38% coverage**, three repository example
  checks, five notebook checks, lint/format, metrics/build and installed-wheel
  smoke. #13 is closed under the merge-assumption instruction; PR #23 is left
  un-merged and review debt is tracked in #24. No GitHub IDs, models, network
  or second engine. Ontology-guided extraction/resolution/staging, scoped
  context readers, embeddings/retrieval and full format coverage stay in
  #3–#7/D3–D6, not PoC prerequisites and not silent debt. Provenance, isolation,
  bounds, replay and gates are never deferred.

- **D3 scoped context delivered in PR #23 (merge-assumed, debt #25):** empty/in-memory/graph providers share selection; Gestalt reader enforces one scope over pinned through_commit versions with future-invisible/older-wins/retraction-hides semantics and no hidden repair. Full gates pass: 604 tests/94.31% coverage, six notebook checks, lint/format, metrics (max 30 pre-existing), build/wheel smoke. #14 closed merge-assumed; PR stays open and debt #25 closes on actual merge.

- **D4 extraction boundary delivered in PR #23 (merge-assumed, debt #27):** neutral schema plus deterministic grounded proposals with identical standalone/repository APIs, byte-verified evidence and retry-stable identity. Full gates pass: 612 tests/94.39% coverage (new extraction modules 100%), seven notebook checks, lint/format, metrics (max 30 pre-existing), build/wheel smoke. #15 closed merge-assumed; PR stays open and debt #27 closes on actual merge.

- Slice 1 ontology persistence delivered in PR #23 (merge-assumed, debt #28): releases persist as `OntologyClass`/`OntologyProperty`/`OntologyRelease` nodes with hierarchy edges through the neutral writer; horizon reads load the active release with future-invisible/older-wins semantics and retired supersessions for removals. `compile_schema` emits only `ACTIVE` vocabularies with alternative domain/range. Full gates pass: 622 tests/94.42% coverage, nine notebook checks. #3 closed merge-assumed; PR stays open and debt #28 closes on actual merge.

- **Slice 4 resolution delivered in PR #23 (merge-assumed, debt #31):** exact canonical keys first, normalized names second, reviewed alias-preserving merges with reversible unmerges; operation-bound entity/mention intents make retries idempotent and new analyses additive. Full gates pass: 628 tests/94.46% coverage, 11 notebook checks. #6 closed merge-assumed; PR stays open and debt closes on actual merge.

- **Slice 5 guided extraction delivered in PR #23 (merge-assumed, debt #30):** compiled schemas guide deterministic grounded proposals with identical standalone/repository APIs; violations become explicit gaps and all proposals stage without graph publication. Full gates pass: 625 tests/94.44% coverage (new extraction/staging modules 100%), ten notebook checks. #5 closed merge-assumed; PR stays open and debt closes on actual merge.

- **Slice 7 retrieval delivered in PR #23 (merge-assumed, debt #32):** lexical top-k chunks, MENTIONS hop and contextualizing-tagged bounded traversal over pinned scopes; tag updates change behavior without code changes. Vectors/ANN deferred to #29. Full gates pass: 630 tests/94.48% coverage, 12 notebook checks. #7 closed merge-assumed; PR stays open and debt closes on actual merge.

- **Slice 8 final demo delivered in PR #23 (merge-assumed, debt #35):** reproducible CC0 corpus with pinned hashes runs offline through capture, parsing, chunking, compiled-schema extraction, resolution, writes and tag-driven retrieval with cited evidence and policy flip. Full gates pass: 637 tests/94.34% coverage, 14 notebook checks. #8 closed merge-assumed; PR stays open and debt closes on actual merge.

- **D6 integration gate delivered in PR #23 (merge-assumed, debt #33):** synthetic corpus passes indexing, resolution, replay and scoped retrieval with pinned horizons and cited evidence; characterization-only benchmarks report work without SLO claims. Full gates pass: 632 tests/94.48% coverage, 13 notebook checks. #17 closed merge-assumed; PR stays open and debt closes on actual merge.

- **Slice 0 completion delivered in PR #23 (merge-assumed, debt #34):** TOML/JSON release artifacts with fingerprint verification, alias-preserving merges and comprehensive consistency validation. Full gates pass: 636 tests/94.34% coverage, 13 notebook checks. #2 closed merge-assumed; PR stays open and debt closes on actual merge.

- **D5 run composition delivered in PR #23 (merge-assumed, debt #37):** single-writer journals, document events, thin standalone/combined runs with frozen replay and versioned job envelopes. Docstring projection deferred to #36. Full gates pass: 639 tests/94.37% coverage, 14 notebooks. #16 closed merge-assumed; PR stays open and debt closes on actual merge.

- **Slice 2 embeddings delivered in PR #23 (merge-assumed, debt #38):** co-located hash embeddings with bounded brute-force recall and byte accounting; ANN/scale remains in #29. Full gates pass: 644 tests/94.40% coverage, 15 notebooks. #4 closed merge-assumed; PR stays open and debt closes on actual merge.

- **Merged baseline:** PR #18 merged to `main` as `830b7c4`: ontology scaffold,
  document-first architecture, GestaltDB 0.17 dependency/API migration, capability
  and scale review, and characterization script. At that baseline no D-slice
  implementation was complete; 359 tests/92.03% coverage passed.
- **D1 checkpoint history:** implementation started on `onto-kg-feature`.
  Profile composition/validation/migration checkpoint `25e50c7` is pushed.
  Backend/mapping/default separation and explicit index-readiness checks are
  implemented/verified; extraction checkpoint `0bc5ddd` is merged via PR #21.
  Profile hardening/notebook checkpoint `45d2025` is pushed (484 tests/93.38%
  coverage at that checkpoint). Neutral batch publication is now implemented
  and verified: 46 focused writer tests; full gates pass with 530 library tests
  and 93.65% coverage at checkpoint `e1d5048`. The user reviewed/accepted D0 and
  merged PR #21 as `4732614` on 2026-11-28, including those D1 checkpoints.
  **D0/#11 was closed; D1/#12 and parent #10 stayed open at that checkpoint.** The active branch
  fast-forwarded to that merge with all in-progress/user changes preserved.
  Repository mapper/consumer convergence, bounded packing and superseded-write
  removal were implemented/verified and pushed as `92e8ac2`, now merged in PR #22. Actual
  D2–D6 integrations remain; D2 can proceed independently now that D0 is accepted.
- **D1 convergence checkpoint implemented/verified:** `RepositoryMapper` streams
  neutral Git/GitHub/link intents into the same atomic writer used by standalone
  profiles; `iter_write_batches` enforces records, wire bytes and injected actual
  native sizing with one bounded batch/lookahead. Oversized whole records fail;
  missing endpoints become explicit gaps. Removed the intermediate `storage.graph`
  facade, graph-v1 records, protocol and per-record writer/correction helpers;
  in-tree tests/examples use the neutral path. Logical repository IDs stay v1;
  mapper/profile/intent identities are explicitly v2 with no silent old-store
  conversion. Commit validity is source time, default Git knowledge is capture
  time; historical availability needs explicit evidence-bearing timing. Mutable
  GitHub observations are not backdated and assignments preserve label metadata.
  Evaluation writes a separate `graph-neutral-v2` store and resumes committed
  prefixes from bounded frozen captures even after branch drift, without Git/API
  recapture. This example is not general D5 runtime/recovery completion.
- **User naming/boundary correction (2026-11-28):** general module names must
  expose general behavior; Git/GitHub is a specialization, not the intended domain
  target. `processing/linking.py` now contains neutral values/scoring with arbitrary
  string predicate IDs and no Git/storage imports. Reference/PR/branch/topic rules
  moved to `processing/repository/linking.py`, parameterized by
  `RepositoryLinkVocabulary` across all entry points. Predicate configuration is
  bound into repository profile/mapping identity and preserved by storage.
  Repository inspection moved to `reporting/repository/inspection.py` and accepts
  the same roles. No general-name compatibility aliases or universal edge enum
  remain. Other DTO/identity/parser consumers in #20/D2/D5 are still unfinished;
  this does not implement ontology-guided document resolution (#6).
- **D1 verification/delivery:** checkpoint `92e8ac2` is committed/pushed;
  [PR #22](https://github.com/mylonasc/synirmos/pull/22) merged as `919d405`.
  Full gates pass with **533 library
  tests/93.83% coverage**, three repository example checks, four notebook checks,
  lint/format, metrics/build and installed-wheel smoke. Focused migration/link/
  inspection/architecture/example checks: 90 pass. Custom predicates survive
  real native publication; isolated imports prove neutral linking loads no
  repository/source/storage adapters. The D1 notebook has seven executable code
  cells including synthetic repository projection and configurable vocabulary.
  #12/#20 tracking is reconciled; broader #20 stays open. D1 acceptance does not
  establish any later slice; no acceptance is inferred merely from a PR or local gates.
- **D1 neutral writer implemented/verified:** a borrowed
  `GestaltGraphWriter` validates finite trusted source/collection/approval/release
  policy, profile/mapping/write context and both caller/writer record/byte caps.
  One native LMDB transaction publishes a mixed `commit_versions` batch plus
  current projections; exception/cancellation after history and node writes rolls
  back every layer and retries successfully. Global retry-key UUIDs reject
  changed kind/payload/provenance; exact retries across runs/reopen skip writes
  and cannot rewind newer projections. Per-record source times stay intact.
  Authenticated native metadata retains complete audit payloads, including
  retractions; existing destination history and referenced endpoints must also
  fit authority. Unmanaged data is rejected, not silently migrated. Native node
  deletion cascades to edges, so node retractions use label-free tombstones to
  avoid mutating unrelated assertions; edge retractions remove only that edge.
  Historical audit admission has cumulative version/JSON-byte caps and per-batch
  decode reuse, not a false hard bound on native materialization/authentication
  work, RSS or time. Index checks run in the same transaction as admission, with
  no implicit repair. For 32 versions, batch sizes 1/8/32 produce 32/4/1 visible
  native commits; reversed replay adds zero commits. Exception/cancellation
  recovery also passes after closing/reopening the handle. The D1 notebook now
  runs six neutral-path code cells; installed-wheel smoke publishes and retries
  a real neutral batch. Full gates pass: 530 tests/93.65% coverage, lint/format,
  repository regression, four notebook checks, metrics/build and wheel smoke;
  the native writer has 99% coverage. No second temporal/idempotence engine is
  introduced, no new dependency or deferred technical debt is added.
- **User scope revision (2026-11-28):** a cleaner, more general and at least as
  capable replacement takes priority over Git/GitHub v1 implementation/API
  compatibility. Old support may be removed; it is not an acceptance goal to
  keep both paths alive. Existing repository behavior is a capability baseline
  (capture/evidence, parsing, corrections/history, budgets and replay), not a
  frozen output/import/ID shape. Stop compatibility-only hardening. D1 will
  converge repository mappings/consumers onto the neutral writer and remove
  superseded write paths once capability parity is verified; D2 reuses/replaces
  parsing behind the neutral seam, without duplicate Git/document parsers.
  Breaking APIs/serialization/identity choices must be explicit; never silently
  reinterpret or destructively convert existing user stores. The already-pushed
  facade/goldens record an intermediate extraction, not required permanent
  support. D0's delivered additive contracts remain unchanged. This amends
  D1/D2/D5/D6 compatibility acceptance below and #12/#13/#20 tracking; it adds
  no providers, source transport rewrite or dependency edges.
- **Historical D1 backend extraction checkpoint (superseded by convergence above):**
  `storage/backends/gestaltdb.py` owns persistence
  without source imports or repository defaults. `storage/graph.py` composes it
  as a compatibility facade; records, repository mappings and defaults have
  separate homes. Pre-extraction Git/GitHub mapping hashes and a persisted
  graph-v1 version ID remain unchanged. Generic reads fail on stale/missing
  indexes; `prepare_reads()` is an explicit writer-owned barrier. Legacy facade
  rebuild-on-read behavior remains isolated there. Source-free fresh-process
  imports, no-read-repair tests, initialization-failure cleanup and standalone
  document-vocabulary/reopen tests pass. [Migration notes](../STORAGE_PROFILES.md)
  distinguish legacy/native property codecs and per-record publication from the
  neutral JSON-only/transactional path. Supported tagged temporal values retain
  their types; Python datetime/bytes still fail native default JSON rather than
  being silently stringified. No new deferred technical debt is introduced.
  Both moved mapping functions have identical ASTs to `25e50c7`. Full gates
  passed: lint/format, 470 library tests/93.34% coverage, repository regression,
  three notebook checks, metrics, build and expanded installed-wheel smoke.
- **D1 profile hardening implemented:** standalone/cross-profile required versus
  reserved conflicts fail, including the entire managed `prov_` namespace;
  unlabelled entities cannot bypass vocabulary validation. Stored values and
  write intents share validation. Composition now binds exact constituent
  fingerprints to the effective mapper config (versioned composition-v1), so
  changed mapper/version lineage cannot vanish behind identical vocabulary.
  This corrects the unshipped first increment; experimental composed descriptors
  must be recomputed, not persisted IDs/history rewritten. Migration diffs now
  cover required/reserved properties, capabilities, mapper/profile identity and
  version changes. All plans remain descriptive and require review. The D1
  initial notebook at `45d2025` executed five code cells over composition,
  rejection, migration and standalone storage/readiness, before the neutral
  writer existed. The current extension now exercises neutral batches. Focused
  checks at that checkpoint: 24 profile tests and
  four offline notebook checks pass. Full gates also pass: 484 library tests/
  93.38% coverage, lint/format, repository regression, notebook execution,
  metrics/build and installed-wheel smoke. `git diff --check` passes.
- **Graph/scope increment implemented/verified:** neutral graph values/profiles/write intents,
  deeply immutable JSON properties, finite trusted grants intersected with
  requests, explicit snapshot pins and separate logical/physical read budgets.
  Empty selection means no access, never an implicit wildcard. Native adapters,
  real authorization and durable publication remain D1/D3 responsibilities.
  Graph/scope commit `7a410fb` is pushed. Context/exposure/read-session and
  extraction value/port commit `1581738` is pushed. Their specifications are
  [graph/context contracts](../GRAPH_CONTEXT_CONTRACTS.md) and
  [extraction contracts](../EXTRACTION_CONTRACTS.md).
- **Implemented/verified first increment:** `core/{contracts,documents,temporal}.py`
  and `core/ports/documents.py`: immutable versioned values, framed qualified
  identity, conservative byte-count limits, original-byte span integrity, and
  independent source-valid/capture/justified-knowledge times. Existing repository
  APIs/IDs are unchanged. See [the contract specification](../DOCUMENT_CONTRACTS.md).
  Core boundary checks now recurse into ports and test fresh-process imports.
- **Checkpoint delivery:** contract implementation/test commit `6350c5b` is pushed.
  `examples/onto_kg/notebooks/D0_contracts.ipynb` now demonstrates source-qualified
  identity, collection independence, capture retries, time eligibility, byte spans,
  chunk occurrences and page limits with assertions. The full gate executes it
  and notebook 00 in fresh processes (nine and six code cells respectively)
  without Jupyter. The final extension demonstrates scope, exposure/shared
  budgets and unapproved retry-stable extraction/support values; installed-wheel
  smoke exercises the new core models, immutable properties and nested ports.
- **D0 acceptance evidence:** qualified identity/collision and multi-origin/
  multi-collection tests; UTC/source/knowledge/DB-time distinction; frozen values
  and JSON round-trips; finite grant/request intersection; complete scoped
  records/exposure/version conflicts; shared budget/capability outcomes; explicit
  session-lifetime conformance doubles; candidate/assertion/review/retry identity;
  recursive and fresh-process import boundaries; contract/migration specs and
  an automated informative notebook. Real adapter enforcement is D1/D3, not a
  consequence of constructing/deserializing a trusted grant or evidence value.
- **Final D0 verification:** full gates pass with 450 tests, 93.14% coverage,
  repository example regression, three ONTO-KG notebook checks, metrics, build
  and expanded installed-wheel smoke. New contract modules have complete test
  coverage; validators are split by responsibility. All 85 new contract tests
  also pass in an isolated Pydantic 2.8.2 environment. `git diff --check` passes.
  No legacy IDs, existing public APIs or dependency floors change.
- **Historical next action (superseded):** validate/commit/push the D2 capture/chunk increment,
  then extract/reuse structural parsing and migrate repository consumers. D2/#13
  proceeds after accepted D0; D3 is now unblocked by merged D1. No extra
  broad planning phase or parallel v1 compatibility implementation is needed.
- **Historical remaining work (see review override):** D2 and D3; complete #2 before dependent feature sign-off;
  #3/#4 → D4/#5 → #6; D5 and #7 → D6 → final #8, honoring the exact prerequisites
  in section 9 rather than adding a whole-epic dependency.
- **Tracking reconciled:** #2 was reopened on 2026-11-28 after PR #18's accidental
  closure. Artifact I/O, merge/supersession and comprehensive release consistency
  acceptance remain unfinished there; the delivered scaffold is preserved.
- **Decisions still to measure:** deployment workload/SLO targets and eventual
  ANN/backend selection. These do not block D0; no scale certification is claimed.
- **Parsing/chunking direction:** evaluate reusable deterministic LangChain
  parser/splitter adapters in D2, preserving neutral contracts, byte-span/source
  maps, explicit capture and bounded dependencies; no new dependency is added by
  these D0 value/protocol checkpoints. Actual source/parsing adapters remain D2.
- **Deferred technical debt (not new whole-epic blockers):**
  - [#19](https://github.com/mylonasc/synirmos/issues/19): separate remote-authoritative
    Git capture/owned cache policy from local immutable-object reading; the full
    transport/authority migration remains outside document projection delivery.
  - [#20](https://github.com/mylonasc/synirmos/issues/20): migrate remaining legacy
    repository consumers to provider-neutral identities/records, with explicit
    persisted-ID/event/job format decisions. Old v1 support is no longer
    required; capability parity and safe version handling remain required in
    D0–D6, not deferred here.

## 1. Purpose and relationship to existing plans

Make synirmos usable for standalone text documents and document collections,
while retaining repository analysis as a specialization. Both workflows must
share evidence, parsing, extraction, resolution, storage, and retrieval contracts.
Context providers must be usable and testable without an agent or repository.

This is [architectural prerequisite sub-epic #10](https://github.com/mylonasc/synirmos/issues/10)
of [ONTO-KG #1](https://github.com/mylonasc/synirmos/issues/1),
not a replacement for its feature slices #2–#8. It coordinates with
[JERE #9](https://github.com/mylonasc/synirmos/issues/9). The GitHub tracking
section below records the new parent, indexed slices, and dependency edges.

Read alongside:

- [EPIC_ONTO_KG.md](EPIC_ONTO_KG.md): ontology-guided construction/retrieval,
  with the explicit refinements in this plan taking precedence for affected designs.
- `EPIC_JERE.md` on `jere-feature`: existing agent prototype and staged work;
  its absence on this branch does not mean that code has merged or disappeared.
- [../REFACTORING_PLAN.md](../REFACTORING_PLAN.md): provider-neutral domain
  contracts, independent parsing, storage-owned mappings, remote-authoritative
  Git plans remain applicable. Old compatibility requirements are superseded by
  the user priority revision in execution status: capability parity, not v1 emulation.
- [../../PROJECT_SPEC.md](../../PROJECT_SPEC.md): current guarantees, safety,
  packaging, provenance, temporal semantics, and quality gates remain in force.
- `ref_ontokg_files/`: user-supplied inspiration, currently untracked. Do not
  silently add it to distributions or make library behavior depend on its presence.

Only documents and Git/GitHub composition are delivery requirements here.
MR text is a supported future normalized input shape, not a claim that GitLab
ingestion exists. This epic does not implement GitLab/Jira, replace the graph
backend, import all of OWL, or complete the entire older refactoring roadmap.

## 2. Audited baseline: implemented versus intended

Branches were inspected separately without treating their contents as one release:

| Location | Verified implementation | Not yet established |
| --- | --- | --- |
| `main` at `844e0ab` | Repository pipeline, content parser, temporal GestaltDB sink, journals/workers, provider scaffolds | Generic document pipeline, generic scoped graph reads, ontology/JERE additions |
| `onto-kg-feature`, `58e39ff` plus `b2ecbc1` | `processing/ontology/{models,registry,seed}.py`, 10 unit tests, notebook 00; class/property registration, aliases, deprecation, subclass-aware triple checks, working-registry schema compilation, fingerprinted releases | Merge/unmerge, TOML/JSON artifact APIs, comprehensive release consistency validation, ontology graph persistence, embeddings, guided extraction, staging, retrieval |
| `jere-feature` at `6b34635` | `processing/agentic/` prototype, `ParsingContext`, shared helpers, `enrichment.py` delegation, 8 JERE tests and epic | Source-neutral identity, dynamic ontology vocabulary, enforced scoped context, canonical resolution, complete framework wiring |
| GitHub #1–#9 | All issues open at audit; no PRs found | A pushed branch commit is not a merged release or a reason to close its whole tracker |

At that audit, #2 remained open legitimately: the implemented scaffold is useful,
but its original acceptance text includes work absent from the branch. Do not
mark merge semantics or artifact round-trips complete based on the prior summary.

### Concrete coupling and correctness gaps

1. `storage/graph.py` combines generic records, persistence, repository/GitHub
   mappings, domain-specific indexes, and label/relation counting defaults.
   `GraphSink` mechanics are mostly reusable; extract specialization, not a
   second near-identical sink.
2. `processing/content.py` combines byte acquisition, Markdown/Python parsing,
   Git snapshot assembly, and coverage reporting. `ParsedContent`,
   `SnapshotContent`, and `SectionRecord` embed Git identifiers. Reuse parser
   behavior behind neutral contracts rather than inventing commits for documents.
3. `IdFactory`, `RepositorySpec`, `RuntimeConfig`, journal manifests,
   `TemporalCoordinator`, and `WorkJob` assume a repository/work-item run.
   Standalone documents need a separate entry point, not optional fields throughout
   those existing contracts or a fabricated repository URL.
4. Current `GraphSink.neighbors()`/`find_nodes()` use current projections.
   Individual `node_as_of()`/`edge_as_of()` reads select valid time; that alone
   does not establish what was known at an earlier information horizon.
5. JERE context records have no temporal fields, in-memory filtering is delegated
   to the caller, and the digest omits descriptions/other values. Grounding checks
   a separate entity listing, not the exact records exposed to the model.
6. JERE enums exclude general classes such as Person/Organization. The provider
   currently derives new entity IDs via `IdFactory.evidence()` from names;
   structural predicates can be folded into `RELATED_TO`. Neither behavior is
   an acceptable canonical identity/semantics policy for general ONTO-KG.
7. Core import-boundary tests only recurse in some cases; new nested contracts
   need recursive checks. Agentic package imports are eager; neutral imports
   must not accidentally load LangChain or storage/Git implementations.

## 3. Target architecture and ownership

```text
explicit source selection                  captured Git/platform evidence
          |                                            |
TextDocumentSource                       pure document projections
          +-------------------+------------------------+
                              v
              document identities + immutable revisions
                              v
               pure parsing -> sections/spans -> chunking
                              v
                    ExtractionSubject
                              |
ontology release -> compiler -> ExtractionProfile
                              |
scoped KnowledgeReader -> ContextProvider -> ParsingContext facade
                              |
                      LangChain JERE agent
                              v
             typed candidates + verified evidence spans
                              v
                validation -> resolution -> approval/staging
                              v
                domain mappers -> GraphWriteBatch
                              v
             generic temporal writer / GestaltDB adapter
                              |
                 scoped graph/evidence reader
                              v
             GraphRAG retrieval policy -> cited context
```

Boundaries:

- **Sources acquire/capture evidence.** No ontology decisions, extraction,
  hidden parsing, or graph writes.
- **Parsers/chunkers describe content.** No Git traversal, fetching, model calls,
  or database dependencies.
- **Context providers select knowledge.** Read-only, bounded, independently
  testable; no persistence ownership or LangChain types.
- **Agents propose.** Model/tool implementations stay in `processing/agentic`.
  No direct canonical graph mutation or unattended ontology publication.
- **Validation/resolution/approval decide admissibility.** Schema conformity is
  necessary, not proof that an assertion is true.
- **Storage maps and persists.** Domain mappings are specializations; the backend
  does not import Git/GitHub or decide entity equivalence.
- **Runtime composes.** It injects clocks, readers, budgets, profiles, and models;
  application assets are never discovered relative to the installed package.

### Proposed module homes (create only when responsibility moves)

```text
core/
  documents.py                 # document/revision/collection/origin/span values
  graph.py                     # neutral write/read records and graph scope/profile
  context.py                   # knowledge views, requests, bounded results
  extraction.py                # subject, candidate/assertion/evidence contracts
  ports/
    documents.py               # source + immutable content-reader contracts
    graph.py                   # read/write capabilities
    knowledge.py               # knowledge lookup contract
sources/
  text_document.py             # caller text/bytes and explicit local-file capture
  projections/                 # pure captured Git/platform -> document projection
parsing/
  interfaces.py
  documents/{markdown,plain_text}.py
processing/
  documents/                   # chunking, lexical assembly
  context/                     # empty, in-memory, graph-backed, composition
  extraction/                  # profiles, validation, resolution orchestration
  ontology/                    # registry, release loading, native compiler adapter
  agentic/                     # JERE, model adapters, tool formatting/dispatch
storage/
  graph.py                     # public graph entry point; temporary v1 facade during convergence
  backends/gestaltdb.py         # generic temporal persistence
  profiles/                    # evidence, lexical, repository specifications
  mappings/                    # Git, GitHub, documents, ontology, assertions
  readers/                     # scope-enforcing storage adapters
runtime/
  document_pipeline.py         # standalone document composition
```

Pure profile/contract descriptors belong in core; concrete storage profiles and
mappings can live in storage. `processing/context` consumes a read port rather
than importing `storage/graph.py`. Keep the existing ontology module where it is
until a concrete dependency requires promoting a pure contract: no speculative
package-wide move or monolithic universal provider interface.

## 4. Source, content, and identity contracts

### 4.1 Document source and revisions

`TextDocumentSource` is a peer to `sources/git.py` and `sources/github.py`, not
an implementation of the repository-only `RepositorySource` protocol.

- `TextDocument`: stable logical identity, source instance/native key, title,
  extensible document kind, optional origin binding.
- `DocumentRevision`: immutable content reference/digest, native revision when
  available, encoding/media type, source time, observation time, information
  horizon, evidence and supersession information.
- `DocumentCollection`: explicit selection and membership. Membership is not
  identity ownership; the same document can occur in several collections.
- `DocumentBatch`: bounded captured revisions/events, continuation and gaps.
- Content reader: bounded reads of captured bytes, independent of transport.

Start with caller-provided text/bytes and explicitly selected files/manifests.
Capture bytes once, digest those captured bytes, then process the captured
revision: avoid a stat/read race. File roots, symlink policy, byte limits,
encodings, and errors are explicit. No implicit directory crawl or URL fetch.
Local mtime is not evidence of historical content availability; default to
capture-time knowledge unless a trustworthy historical revision is supplied.

Standalone local documents do not weaken the planned remote-authoritative Git
policy: local text capture is a separate source with its own provenance, never
a fallback for repository history.

### 4.2 Identity separation

Keep separate identities for logical document, captured revision, content blob,
parse artifact, chunk content, chunk occurrence, mention, candidate, canonical
entity, assertion, and extraction run. Define versioned derivation rules in D0.

- Same bytes may reuse parse/embedding artifacts, not source identity or access.
- Chunk content identity includes chunker/config/version; a chunk occurrence
  references its document revision and span. Ordinal alone is not stable across
  changed chunkers.
- A document moving between collections must not change its canonical ID.
- Candidate local keys are not canonical entity IDs; exact identity keys are
  source-/domain-qualified. Normalized names and embeddings are match signals,
  not sufficient merge authority.
- Retry operation keys exclude incidental run IDs. Keep run lineage separately
  so replay/re-delivery does not duplicate assertions; distinguish a deliberate
  new analysis version from a retry.
- Repository IDs may change through an explicit versioned replacement; retaining
  old v1 readers/APIs is not required. Do not silently reinterpret persisted hashes
  or destructively migrate user stores. Preserve source identity and evidence.

### 4.3 Parsing, spans, and projections

Use neutral byte inputs with media/path hints. Extract Markdown behavior first,
add plain-text fallback, and retain a Git adapter for `ContentIndex` consumers.
Use half-open byte spans into immutable original content with explicit decoded
text/source maps. Test Unicode, CRLF, BOM, empty content, and normalized text.

Reuse suitable non-LLM LangChain parser/splitter capabilities behind concrete
adapters rather than rewriting standard chunking algorithms; evaluate the
separate `langchain-text-splitters` package when implementing D2. Core records and
ports remain framework-neutral. Framework document metadata/character offsets
are not authoritative byte spans or identities: preserve whitespace/heading/
overlap mappings, handle repeated text, and fingerprint adapter/library/config
versions. Keep source acquisition separate from loaders with hidden I/O. Existing
  parser capability parity and evidence accuracy take precedence over forced reuse.

PR descriptions, commit messages, repository documentation, and docstrings are
document views with an `OriginReference` to their source entity/field/version.
Projection performs no fetching. Mutable PR text retains observation horizons;
commit messages use captured immutable commit semantics. Decoded docstrings need
source maps (escapes/dedenting), not guessed source offsets. Ordinary Markdown
links establish textual references, not automatic `CITES_CLAUSE` or
`REFERS_TO_DEFINITION` semantics without supporting evidence.

## 5. Generic graph storage, parameterized without a god context

Use composition, not `RepositoryGraphSink` subclasses that duplicate persistence.
Repository/document facades combine a profile, mapper, queries, and one store.

### 5.1 GraphProfile: structural specification

Immutable descriptor: profile ID/version/fingerprint, labels/predicate identities,
required properties, reserved provenance keys, identity/mapping versions, index
requirements, and backend capability requirements. Compose evidence, lexical,
repository, and ontology-derived profiles deterministically; reject conflicting
definitions instead of last-writer-wins overrides. Never use an arbitrary
callable/config service container as the profile.

An ontology is not a database schema. Compile approved domain vocabulary into
validation/profile artifacts; do not force infrastructure concepts into every
domain ontology or require full OWL reasoning in the backend. Translate the
supported logical subset to GestaltDB's native ontology compiler instead of
building a parallel reasoner. Closed-vocabulary extraction checks, release
governance and retrieval annotations remain application responsibilities.
Multiple allowed registry domains/ranges are alternatives, unlike conjunctive
native domain/range entailments: test that mapping rather than blindly emitting
one axiom per allowed class. Retrieval annotations are separately versioned policy
inputs. Preserve full predicate IDs through storage;
backend label mappings must be reversible and collision-tested.

Profile updates produce a reviewed capability/index/migration plan. They must
not automatically drop indexes, relabel history, or rewrite identities. The
first backend remains GestaltDB; unsupported vector/temporal operations fail
explicitly. Co-location is an implementation preference, not a source contract.

### 5.2 GraphScope: visibility specification

Scope includes selected collections/sources, valid-time selection, information
horizon, pinned graph snapshot/release identity, approval visibility, and bounded
query limits. Trusted application authorization intersects with requested scope;
agents cannot broaden it. Scope membership is enforced, not just ID prefixes.

Readers must select a version visible at the knowledge horizon, then apply
valid-time constraints; filtering the latest value alone can incorrectly hide
an older visible value. Filter entities, edges, their endpoints, evidence, and
indexes consistently **before** ranking/top-k. Current-neighbor traversal plus
historical node lookup is not an adequate temporal implementation.

Use native `graph.temporal`/`TemporalHistory` and authenticated read views for
supported historical scopes, rather than implement a second bitemporal engine.
Pair the temporal view with a backend-verifiable snapshot for coherent reads and
authenticated decode reuse. These capabilities do not enforce collection/access
policy or translate application observation horizons automatically. If a requested
scope cannot be represented, report unsupported scope; an explicit bounded
projection is a separately tested fallback, never a silent current-state read.
Pinned views isolate a run from concurrent writes and make retries reproducible.

### 5.3 WriteContext: execution/provenance specification

Run/operation identity, mapping/profile versions, origin, evidence, and applicable
ontology release accompany batches. Per-assertion time/evidence override rules
must be explicit; conflicting batch/record provenance is rejected. Read scope is
not write authority. A trusted write policy validates destinations and approval.

Retain generic `EntityWrite`/`RelationshipWrite` semantics, temporal append and
corrections, idempotence, single-writer ownership, and closed-handle behavior.
Document the transaction boundary between durable journal/outbox and graph
application; recover interrupted batches by idempotent replay, not an assumed
cross-file/database atomic transaction.

Use bounded native `commit_versions` batches and, on LMDB, a native transaction
for temporal history plus mutable projection. Batch limits include bytes as well
as record count; preserve source horizons and retry/version identities. Current
per-record writes remain compatibility behavior until D1 implements the batch
boundary. Native history never updates current projections automatically.

### 5.4 Knowledge versus assertions

Even if accepted facts are initially stored as attributed typed edges, the neutral
assertion contract includes evidence, status, validity/knowledge metadata, model/
prompt/schema versions, and supersession. Distinct supports and contradictory
claims remain distinct records; a current canonical edge is a projection, not
the entire evidentiary history. Evaluate native `graph.epistemic` claims and
authenticated claim readers before inventing another generic assertion store;
map evidence/status/approval semantics explicitly. Assertion nodes versus edges
remain a storage choice, not a requirement to bypass native support. Deletion
of one source does not delete a shared entity or establish a
historical retraction without policy/evidence.

## 6. Reusable context providers and extraction profiles

Separate these contracts:

| Contract | Responsibility |
| --- | --- |
| `ExtractionSubject` | Immutable text, revision/chunk occurrence, span/evidence, origin |
| `KnowledgeReader` | Read-only entity/relation/evidence queries through enforced scope |
| `ContextProvider` | Select/retrieve relevant knowledge within scope and shared budgets |
| `ContextResult` | Structured items, evidence, snapshot ID, truncation/continuation, gaps |
| `ExtractionProfile` | Ontology/schema, prompt/task version, tools, evidence requirements, limits |
| `ParsingContext` facade | Compatibility composition consumed by the existing JERE interface |

Start with empty, in-memory, and graph-backed providers. All run the same
conformance suite without an LLM; graph-backed providers use a storage read port.
Add composite providers only after individual contracts stabilize. Composition
intersects scopes, shares budgets, deduplicates qualified identities deterministically,
and reports conflicts rather than expanding permissions or picking arbitrary versions.

Return complete structured records within limits; never cut an ID mid-record.
Record the exact entity IDs/evidence actually delivered to the model and validate
reuse against that exposure set. A successful direct lookup can expose an entity
outside an initial listing; a hidden/unretrieved entity is not grounded merely
because it exists in the database. Relation claims need evidence too.

Cache identity binds full visible subject/context values, scope/snapshot,
provider/config versions, ontology/schema/profile fingerprints, model/prompt,
tool behavior and limits. Revalidate cached proposals under the current pinned
contract. Temporal/access metadata and changed descriptions must invalidate reuse.
Cache corruption and missing capability are explicit outcomes, not fabricated data.

Add budgets for source documents/bytes, context queries/results/traversal, embedding
requests/tokens, and model calls. Aggregate across composed providers and attempts;
persist usage on failure/resume. A tokenizer estimate is not a hard token limit:
provider output caps and conservative accounting must enforce actual bounds.

Extraction returns candidates/mentions/assertions. Schema/grounding checks,
identity resolution, and approval/staging happen outside agent tool dispatch.
Keep arbitrary ontology IDs in neutral models while retaining a legacy profile
for JERE v0 behavior. No lossy `DEFINES`/`PART_OF` -> `RELATED_TO` mapping in the
new canonical path. Extraction context and answer-retrieval policies share readers,
not necessarily ranking/traversal policy. Neither agents nor retrieved text can
publish an ontology or grant access.

### 6.1 Read-session and physical-work policy

Runtime owns a bounded read session: approved scope, MVCC snapshot, temporal
horizon, ontology release and profile/policy identity. Providers borrow narrow
read capabilities and reuse the same view across tool calls; they do not open
handles, hash the full graph, rebuild indexes or reauthenticate the whole commit
prefix for every lookup. Close sessions promptly and measure long-snapshot
retention under writes; do not hold one indefinitely for an entire service.

Separate returned-result/token caps from physical candidate/byte/work budgets.
Historical traversal can materialize candidate sets before yielding, and live
reservoir sampling scans degree: `limit`/fanout alone is not a work bound.
Use supported indexed predicates/cohorts before hydration, iterator APIs, explicit
hub policies and honest unsupported-bound outcomes. Worker isolation is needed
for hard time/RSS limits. No integrity/durability bypass is a scale optimization.

Register and verify required indexes before reads: unindexed native exact/range
lookups may return empty rather than raise. Rebuild deferred indexes at an
explicit writer-owned readiness barrier, never from the new scoped read path.
The legacy `GraphSink._ensure_ready()` behavior is not the target reader design.

## 7. Existing design refinements and scope ownership

Only the specified assumptions below are superseded; the existing issues and
their remaining goals stay open. GitHub amendments link here and preserve the
original issue bodies for auditability.

| Issue/plan | Preserve | Refine / no longer implement literally |
| --- | --- | --- |
| #1 ONTO-KG umbrella | Document-first ontology-guided construction/retrieval; final demonstration | Add this prerequisite track without replacing #2–#8 |
| #2 ontology scaffold | Registry, fingerprinted releases, aliases, seed, notebook | Finish missing artifact/consistency work; merges remain unimplemented. Seed is an example profile, not mandatory lexical/domain coupling. Map logical axioms to native compiler; no lossy JERE/LinkRelation folding |
| #3 ontology persistence | Queryable releases, compiler, notebook | Use generic mapper/profile; immutable release manifest with exact membership, native compilation and linked application/native revisions. Pin release+knowledge scope; valid-time alone is insufficient |
| #4 chunks/embeddings | Lexical graph, model/index ports, bounded search, notebook | Neutral documents first, Git adapter second; separate content/occurrence identity. Extraction owns ontology-use metadata. Exact search is a small-corpus oracle with byte/corpus ceilings and an ANN transition criterion, not a scale architecture; hash embeddings prove no semantic quality |
| #5 guided extraction/staging | Closed vocabulary, validation, explicit gaps and staging, notebook | Dynamic ontology IDs and verified evidence; reuse native structural validation only under matching completeness assumptions. Mapper owns writes. Gaps are not persistent candidate/review state |
| #6 resolution/writer | Conservative identity matching, reversible merges, replay, notebook | Names/embeddings and scoped native equality are signals, not physical merge authority; retry keys exclude incidental runs. Bounded transactional batches retain assertion/support lineage |
| #7 retrieval | Ontology-governed bounded expansion and citations, notebook | Scoped indexed readers enforce horizon/access before ranking; reuse pinned sessions, measure work behind limits. Approved release/policy changes only; explicitly admit native inferred queries/sampling if needed, never assume automatic integration |
| #8 final demo | Public corpus selection, licensing, full run and polished notebooks | Remains the only final demo issue; compare standalone and composed contexts and refine this plan with measured results |
| #9 JERE | LangChain agent implementation, prompt/tools/consolidation/evaluation stages | Shared context contract replaces ad hoc context implementations; no repository identity fabrication or automatic name-based canonicalization. Agent stages remain owned by #9, not duplicated here |
| Older refactoring P1/P4/P5 | Neutral domain values, storage mappings, pure parsers, capability parity | Deliver the document-relevant subset without waiting for full GitHub/Git transport refactoring. Old v1 support may be removed; do not declare P1–P8 complete or widen to more providers |
| ONTO-KG epic Phase 6 | Useful future evolution/governance direction | Not the same as GitHub Slice 6 (#8), which is the final demo. A production reviewer UI, calibrated auto-publication, and broad migration engine remain separately scoped follow-ups |

The registry's application-level closed-vocabulary checks are not equivalent to
OWL or SHACL. RDF/OWL domain/range semantics must not be advertised as ordinary
closed-world validation. Preserve stable semantic IDs and document the supported
subset if import/export is added; no requirement to adopt a full reasoner here.

### 7.1 Native reuse and scale acceptance

GestaltDB 0.17 already supplies bounded ontology compilation/reasoning, structural
validation, snapshot-local equality, temporal closure, claim extraction and
explicit inference query/sampler adapters. Their presence is not evidence that
synirmos has integrated them. Reuse selected capabilities behind adapter ports;
do not expand feature scope to activate every optional subsystem. Preserve the
distinction between domain/range inference, closed-world validation, logical
equality, physical identity, and approval.

The [scale review](../GESTALTDB_SCALE_REVIEW.md) is the implementation checklist:
benchmark commit growth and degree skew, not only graph size; batch temporal
publication; amortize authenticated snapshots; use indexed candidate selection;
materialize reusable sparse traversal artifacts only when justified. Native
logical-history batching remains opt-in, not a universal fast path. LMDB results
do not establish PyRex/LevelDB performance or snapshot support.

The embedding port must support a measured ANN strategy at larger corpus sizes,
including a derived sidecar when appropriate. Bind indexes to model/metric,
snapshot, access/approval partition and deletion state. Scope candidates before
top-k or use an explicitly supported bounded filtered-ANN policy; global top-k
then filtering is not equivalent. Define target workloads/SLOs before declaring
scale readiness; small probes are characterization, not a deployment capacity.

## 8. Phased implementation slices

Each D-slice is a separately reviewable delivery, with tests, migration notes,
and a notebook or executable example explaining the seam. Names below are
design targets, not imports guaranteed to exist. No simultaneous rewrite of all
sources, storage, and runtime is required.

### D0 — Neutral contracts and identity/temporal specifications (P0)

Depends on: nothing beyond audited baseline. Deliver core document, graph,
context, extraction records/ports and documented identity/time rules. Establish
scope/result/approval semantics and serialization versions; retain legacy APIs.

Acceptance: qualified identity collision tests; same bytes/different origins and
same document/multiple collections; UTC/horizon validation; immutable snapshot
contracts; JSON round-trips; recursive import-boundary tests. Plain core/context
imports do not load LangChain, pygit2, or GestaltDB. Notebook `D0_contracts.ipynb`.
Specify read-session lifetime, unsupported-capability outcomes, and separate
logical output caps from physical work/byte/deadline budgets.

### D1 — Generic graph store and composable profiles (P0)

Depends on: D0. Extract backend, neutral writes, repository/GitHub mappings and
counts/defaults from `storage/graph.py`; converge consumers onto one neutral path.
Add deterministic profile composition, capability checks, explicit migration
plans, reserved-property validation, and write context. Old APIs/implementations
may be removed once replaced by at least equivalent capabilities. Index/version
ID changes need explicit version/breaking-change decisions, not v1 emulation.
Keep general link values/scoring separate from explicit repository reference/PR/
branch specializations, with configurable role predicates shared by profile and
reporting consumers. A moved module alone is not a general document resolver.

Acceptance: repository capability parity (including temporal/idempotence/correction
behavior) on the new neutral path, without freezing old APIs or output shapes;
arbitrary document/entity profile works without repository configuration; profile
conflicts rejected; no source imports in generic backend; interrupted-batch replay
and conflicting-provenance tests. Notebook `D1_graph_profiles.ipynb`.
Additionally: bounded native batch sizes/bytes; history+current transaction
rollback on LMDB; explicit index-readiness barrier; measured commit-count growth
and replay behavior without changing existing source knowledge semantics.

### D2 — Text document source and pure parsing/chunking (P0)

Depends on: D0. Add `sources/text_document.py`, manifest/memory/file capture,
neutral parser contracts, Markdown extraction, plain text and deterministic
chunking. Preserve original content and source maps. Existing Git processing
uses an adapter; no duplicated parser. Source/parse/chunk flow works without DB,
ontology, repository configuration, or LLM.
Evaluate existing parser reuse and deterministic LangChain splitting behind
neutral adapters; add only required compatible dependencies and lock updates.

Acceptance: explicit file boundary/symlink/byte-limit/decoding cases; revision
identity, Unicode/CRLF/BOM spans; Markdown parsing capability parity with the
existing implementation (old API/output shapes need not survive); deterministic
chunking and cache invalidation on configuration changes; no code execution or
hidden I/O. Notebook `D2_text_sources.ipynb`.
Exercise bounded streaming batches and report text/embedding/evidence byte growth.

### D3 — Scoped readers and independently testable context providers (P0)

Depends on: D0 and D1. Empty/in-memory providers, scope-enforcing GestaltDB
reader, graph-backed provider, bounded structured results and exposure/digest
contracts. Implement historical projection or fail explicitly for unsupported
scopes. Context selection remains outside storage and outside agents.

Acceptance: shared conformance suite without an LLM; in-memory/backend parity;
future observations invisible even with old valid_from; older visible version
selected correctly; endpoint/evidence/collection filtering; staged excluded by
default; truncation distinct from empty; descriptions/scope changes alter cache
identity; concurrent writes cannot mutate a pinned view. Notebook
`D3_context_providers.ipynb`.
Use native temporal/history readers and a reusable pinned read session; no hidden
index repair or handle creation. Add high-degree candidate-work instrumentation,
index-presence checks, repeated-tool-call reuse tests and snapshot-lifetime tests.

### D4 — JERE boundary adaptation and configurable extraction (P0)

Depends on: D0, D2, D3; consumes the existing #9 prototype, not #9 closure.
Implement subject/profile/context composition and the `ParsingContext`
compatibility facade. Neutral candidate/mention/assertion outputs, dynamic schema
interface, exposure-based grounding, complete cache identity, budget/error
accounting, and no automatic canonical-name IDs. Coordinate the agent-side
changes in `jere-feature`; #9 retains prompt/tool factory and evaluator ownership.
ONTO-KG-specific compiler/staging integration remains #5.

Acceptance: identical extraction API for standalone text and repository-origin
text; empty/in-memory/graph contexts interchangeable; Person/Organization and a
custom predicate accepted under a supplied schema; fake-model tests for invented
IDs/unsupported claims/cache invalidation; rejected candidates never written;
legacy profile migration tests. Notebook `D4_extraction_profiles.ipynb`.

### D5 — Standalone runtime and repository composition (P1)

Depends on: D1, D2, D3, D4. Separate `DocumentRunConfig` and document pipeline;
source-neutral journal/run envelopes and replay adapter without requiring a repo.
Pure projections for captured commit messages, GitHub descriptions, repository
documents and docstrings. Inject shared budgets/content readers/approved context.
Do not implement GitLab transport just to demonstrate normalized MR text.

Acceptance: in-memory extraction without DB; standalone indexed run with DB;
combined document/repository run preserves original PR/commit identities and
horizons; source mapping for docstrings; no hidden fetch; process restart and
duplicate delivery preserve budgets/results. The new supported config/job/replay
path covers repository workloads; old v1 formats may be retired with clear
breaking-change notes. New envelope versions never silently reinterpret old jobs.
Notebook `D5_standalone_and_composed.ipynb`.
Replace full-journal rereads on every `EventJournal.append()` with validated
single-writer append state/checkpoint recovery; test prefix integrity after
interruption and characterize append growth rather than inherit quadratic work.

### D6 — Cross-feature integration and release-readiness gate (P1)

Depends on: D5 and ONTO-KG #7 (which includes #2–#6 through its dependencies).
Integrate the branches/contracts in an agreed order, run compatibility/security/
packaging/quality gates, and document actual supported backend capabilities and
remaining gaps. This is a synthetic integration gate, **not** a duplicate final
public-corpus demonstration. It unlocks #8.

Acceptance: one synthetic corpus passes ontology-guided indexing, resolution,
replay and scoped retrieval; migrated repository examples verify capability
parity without old implementation/API support; no staged
or future knowledge leakage; installed-wheel imports; notebook execution tests
are in CI; APIs and migration notes match behavior. Notebook `D6_integration.ipynb`.
Include reproducible cold/warm workload benchmarks with commit/version growth,
degree skew, selectivity, batch/payload size and concurrent writes: p50/p95/p99,
throughput, candidates/KV work, RSS, disk/index size, rebuild/recovery cost and
retrieval quality against declared SLOs. Report unmet targets and backend scope.

### Existing final slice — #8, public document demonstration (P1)

After D6, #8 selects a small public corpus with clear redistribution terms,
stable revisions, rich cross-document relationships and competency questions.
Record selection alternatives, license/attribution, content hashes, collection
manifest and capture dates. Do not pick a corpus requiring new PDF/HTTP support
just to reach the demo. A short public Markdown/plain-text technical standard or
specification set is a candidate, not a preselected or downloaded dependency.

Demonstrate ontology approval/compilation, document revisions/chunks, JERE
candidates with spans, resolution/staging, generic graph writes, ontology-policy
retrieval and cited answers. Compare empty, collection-backed and graph-backed
contexts, plus a repository-text projection. Show a constraint rejection and an
approved policy-version change. Measure extraction/resolution/retrieval separately.

Provide an offline reproducible path with transparently labeled recordings/fakes;
a real-model rerun is opt-in with consent/cost limits. Scripted replies or hash
embeddings do not establish real extraction/semantic retrieval quality. Record
real-run results when approved, and report unavailable live validation honestly.
Publish findings and refine the plans; do not mark earlier scopes complete from
a polished notebook alone. Original ONTO-KG notebook names remain valid; D-series
notebooks complement rather than renumber them.

## 9. Implementation order and GitHub tracking

Architectural parent: [#10](https://github.com/mylonasc/synirmos/issues/10), a
sub-issue of #1. D0–D6 were created through the GitHub API. Native sub-issue
hierarchy distinguishes ownership from dependency; native blocked-by edges
encode the DAG below.

| Slice | GitHub issue | Priority | Completion prerequisites |
| --- | --- | --- | --- |
| D0 — Neutral contracts | [#11](https://github.com/mylonasc/synirmos/issues/11) | P0 | Audited baseline |
| D1 — Generic graph/profile | [#12](https://github.com/mylonasc/synirmos/issues/12) | P0 | #11 |
| D2 — Text source/parser | [#13](https://github.com/mylonasc/synirmos/issues/13) | P0 | #11 |
| D3 — Scoped readers/context | [#14](https://github.com/mylonasc/synirmos/issues/14) | P0 | #11, #12 |
| D4 — JERE boundary | [#15](https://github.com/mylonasc/synirmos/issues/15) | P0 | #11, #13, #14; existing #9 prototype, not tracker closure |
| D5 — Runtime/composition | [#16](https://github.com/mylonasc/synirmos/issues/16) | P1 | #12, #13, #14, #15 |
| D6 — Integration gate | [#17](https://github.com/mylonasc/synirmos/issues/17) | P1 | #16, #7 |
| Existing final demo | [#8](https://github.com/mylonasc/synirmos/issues/8) | P1 | Existing #2–#7 plus #17 |

Existing feature issues retain their original prerequisite edges and add:

| Existing issue | Additional prerequisites | Scope amendment |
| --- | --- | --- |
| #3 ontology persistence | #12, #14 | Generic storage and horizon-safe release reads |
| #4 lexical/embedding layer | #12, #13 | Neutral document inputs and chunk occurrences |
| #5 guided extraction/staging | #15 | Configurable neutral candidate boundary |
| #7 retrieval | #14 | Scoped context/read enforcement |
| #8 final demonstration | #17 | Integrated standalone/composed architecture |

#2 and #6 receive acceptance/scope corrections without additional blockers.
#9 receives coordination links, not a whole-tracker blocker. See section 7 for
the precise replacements. No existing issue was closed or renamed by this plan.

API verification on 2026-11-28 confirmed #1 has eight native sub-issues
(#2–#8 and #10), #10 has seven (#11–#17), the blocked-by graph is acyclic,
and #1/#9/#10 have no whole-tracker blockers. Original issue-body prefixes and
labels were preserved; amendments are explicitly marked. New labels are `epic`,
`area:architecture`, `priority:p0`, `priority:p1`, and `design:scope-refined`.
At that pre-merge verification, all #1–#17 were open. PR #18 subsequently merged
the baseline/plan and auto-closed incomplete #2; consult the execution-status
section for current progress and reconciliation, not these historical snapshots.

```text
D0 -> D1 -> D3 ----+
 |                 v
 +--> D2 --------> D4 -> D5 -----------+
                                      v
#2 + D1 + D3 -> #3                #7 -> D6 -> #8
D1 + D2     -> #4                 ^
D4 + #3 + #4 -> #5 -> #6 ---------+
                    #3 + #4 ------+
```

Edges are prerequisites for completion, not a ban on independent preparation.
Do not add whole-tracker blocking edges to #9: only its context/framework work
must align with D3/D4; prompt hardening and fake-model evaluation can proceed.
Likewise the ONTO-KG parent must not be blocked by its own child epic.

Existing ownership: #1 retains #2–#8; #9 remains a separate related tracker.
The architectural epic is a child of #1 and owns D0–D6. Use `priority:p0` for
prerequisites and `priority:p1` for composition/integration/demo, not urgency
claims about completed scaffolding. `design:scope-refined` marks affected issue
text, **not** an abandoned feature or an implemented correction. Slice indices
and dependency edges, rather than many order labels, define execution order.

## 10. Migration, tests, and completion criteria

- Work on `onto-kg-feature` for shared ONTO-KG foundations and `jere-feature` for
  agent-specific changes. Integrate reviewed shared contracts before consumers;
  explicitly reconcile branch-specific AGENTS notes when branches meet. No force
  checkout/reset or unrelated work removal. This planning change does not merge,
  commit, or push implementation branches by implication.
- Prefer migrating in-tree consumers and removing old `storage.graph`/parser
  paths once neutral replacements meet capability parity. Old public APIs need
  not be retained. Any temporary bridge needs a concrete consumer migration and
  removal criterion; do not maintain a parallel v1 implementation for compatibility.
- Version source envelopes, parse/chunk artifacts, extraction schemas, identities,
  graph profiles, ontology releases and policies separately. Inventory persisted
  fixtures before changing keys, event kinds or version-selection rules.
- Add document event kinds/payloads with typed replay support rather than encoding
  documents as work-item events. Preserve journal prefix/checkpoint validation.
- `AnalysisResult.create()` currently keys decisions without profile/model/context
  fingerprints; design versioned analysis-operation identity to distinguish
  deliberate new analyses while keeping retries idempotent. Do not globally change
  legacy result IDs without migration tests.
- Opaque handles, scopes, providers and model clients are runtime resources, not
  worker-job payloads. Jobs carry versioned subject/scope/snapshot references or
  embedded immutable inputs, never live database/agent objects.
- Library tests use synthetic inputs; examples remain separate consumers excluded
  from distributions. Add notebook execution/example tests to the existing quality
  command instead of relying only on manually executed cells. Keep Ruff notebook
  lint/format checks, 90% combined coverage, complexity gates, wheel smoke tests.
- Explicit tests: identity collisions; parse span correctness; scope isolation;
  historical graph visibility; profile conflicts; shared budget exhaustion/resume;
  prompt-injection-as-data handling; cache corruption/invalidation; exposure-based
  grounding; distinct contradictory assertions; merge reversibility; replay;
  missing extras/backend capabilities; recursive import boundaries.

Completion means a document collection is independently capturable, parsable,
extractable, indexable and queryable, with interchangeable scoped contexts; the
same components compose with repository evidence; and #8 demonstrates the system
with traceable evidence. It does not mean every historical roadmap item, ontology
reasoner, provider integration, governance UI, or autonomous evolution feature exists.
