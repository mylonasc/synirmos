# PR #23 correctness review — changes required

Reviewed on 2026-11-29 at **`772eea4297878386fda997b9e3269e89bfb12f40`**.
This is the only open PR returned by GitHub. Its title/body still describe D2,
but the diff against `main` contains 94 files covering D2–D6 and later ONTO-KG
slices. No JERE branch was merged or treated as reviewed here.

**Verdict: do not merge this implementation as complete.** Significant useful
capture/parser/storage work exists, but the scoped-reader, ontology, grounding,
recovery and end-to-end acceptance claims do not hold. The previous agent's
completion summary and merge-assumed issue closures are not correctness evidence.
Merge-assumption removed a review wait; it did not waive acceptance.

## Verification and reproducibility

**Repair update (2026-11-29):** R9/R11 and the intervening-rewrite case in R20
are repaired with normal CI regressions (`tests/test_document_jobs.py`,
`tests/test_journal_failures.py`). Jobs use a strict, explicitly breaking v2
format; journals roll back failed append calls before retry and refuse poisoned
handles. See `docs/RUNTIME_COMPOSITION.md` for trust/crash/migration boundaries.
Full gates pass (702 tests, 94.44% coverage); the persistent suite now has
**2 passing / 13 failing** probes. Its job envelope and I/O injection seam were
updated for the replacement implementation. All other findings/acceptance
blockers below remain active. Issues #2–#8/#14–#17 have now been reopened;
the original findings and original review evidence below are retained verbatim.

**Native-read repair update:** R1/R2 and the native-reader part of R3 now have
owned MVCC + authenticated temporal views, exact v2 pins, historical ID discovery,
neutral-audit retraction eligibility and pre-session physical-capability refusal.
All traversal-call usage is included in retrieval metrics/cumulative admission;
unknown native physical work remains `None`. 24 normal snapshot/restart/tamper/
negotiation regressions pass; full gates pass (726 tests, 94.52% coverage).
Persistent review suite: **8 pass / 7 fail**. Graph evidence loading now raises
explicitly instead of silently discarding knowledge; R4/R5/R17/R25 and actual
cited/bounded retrieval remain active. D3 is not complete. See
`docs/CONTEXT_READERS.md` for the breaking pin API and native-cost boundaries.

**Context/evidence repair update:** R4/R5/R17/R25 now have ordinary dependency-
closed page/cursor/temporal-winner/receipt regressions and a neutral evidence
mapping backed by the existing writer/native history. Graph reads load scoped
evidence with source spans; unavailable evidence yields explicit gaps and removes
dependent endpoints/edges. Conflicting memory versions without recorded order
fail explicitly. Full gates pass (752 tests, 94.56%); D3 notebook executes actual
native evidence loading/exposure. Persistent suite: **10 pass / 5 fail**. Existing
repository evidence publication, runtime shared recovery and validated/cited
vertical acceptance remain required; the context fixes do not close D3 or PoC.

**Exact-release repair update:** the mixed-release persistence/loader part of R6
is replaced by immutable source/release-qualified v2 artifacts/member manifests
and activation-last publication. Approval, complete-output admission, member
fingerprints, exact activation pins and creator/introduction metadata are checked.
Superseded global retirement projection is removed; v1 stores are not converted.
Twelve ordinary regressions and updated ontology notebook pass. Full gates pass
(764 tests, 94.64%); persistent suite **11 pass / 4 fail**. Native compilation,
registry merge/inheritance consistency and policy-to-retrieval linkage remain
required #2/#3/#7 acceptance, not optional debt.

**Ontology consistency/compiler update:** R15/R16/R24 have ordinary regressions:
merges rewrite dependent parents/domains/ranges; release creation validates
references; self-aliases do not collide with their own typed owner. Immutable
extraction-schema v2 preserves subclass/property inheritance and cannot treat an
empty intersection as unconstrained or admit unknown classes. The superseded
raw registry compiler is removed. A real bounded GestaltDB compiler/cache now
returns exact application/schema/native bindings, explicitly excluding alternative
domain/range constraints from conjunctive native inference. Tests execute actual
native rules/origins; notebooks exercise compilation and merged-release validation.
Full gates pass (784 tests, 94.64%). Durable binding activation and same-pin
retrieval policy remain active #3/#7 acceptance; the four persistent red probes
are unchanged and the real reviewed/cited vertical is still incomplete.

**Run/fake repair update:** R10 now exposes page continuation, PARTIAL/gaps and
configuration/frozen-source-bound resumable run tokens; ordinary tests cover
multi-page frozen restart/retry and changed configurations/captures. R12 uses
saved regex match coordinates for overlapping-name/Unicode/BOM/CRLF relation
spans. The proposer/module are replaced by explicit
`extraction.fakes.CapitalizedMentionFake`; neutral subject composition moves to
`extraction.subjects`, without compatibility aliases. This is not semantic
validation or full D5 budget recovery. Full gates pass (804 tests, 94.65%);
persistent probes **13 pass / 2 fail** (unmerge aliases and untrusted retrieval
policy). Other required vertical/runtime/embedding findings still apply even
where the small persistent suite has no probe.

**Compiled-policy retrieval update:** persisted v3 native bindings plus a neutral
trusted ontology-context provider are verified through the borrowed reader's same
approved-only scope/pin; caller-authoritative `release=` is removed. One complete
context is admitted/reused with explicit truncation refusal, single whole-scope
read, physical-negotiation-first behavior, scoped approved evidence citations
and exact activation/binding metadata. Curated native writes/citations/pin replay
and tag flips execute in notebook 05. Full gates pass (825 tests, 94.60%);
persistent probes **14 pass / 1 fail** (one breaking entry-type probe; remaining
is unmerge-alias handling). Validated extraction, canonical resolution, supports,
reviewed publication, shared recovery, embeddings and the final demo vertical
remain required and unmerged.

**Qualified-resolution update:** R8/R18 now use qualified-mention identity with
approved `ReviewDecision` merges, pointer-based reversible alias handling,
nested/out-of-order rules, idempotent replay and restart snapshots. Ten ordinary
regressions pass; the persistent unmerge probe passes with qualified IDs. Legacy
name-derived `canonical_key` and boolean-reviewed APIs are removed.
Support-preserving reviewed publication with evidence/polarity remains active #6
acceptance; the persistent suite is now **15 pass / 0 fail**.

**Support-preserving publication update:** R13 now has `ResolvedMapper` v2 with
evidence IDs, polarity, review provenance and assertion/statement identity, plus
a `publish_approved` composer enforcing APPROVED reviews, schema/byte
re-validation, qualified resolution, evidence publication and idempotent replay.
Five focused regressions cover the cited vertical, replay, rejection, tampering
and review gating. Full gates pass (850 tests, 94.16%). Published-fact
retraction remains later #6 work.

**Final-demo vertical update:** R14 now executes the CC0 corpus through capture,
chunk-evidence linkage, staged approval, support-preserving publication, cited
retrieval and a policy flip (test plus executed notebook 06). Byte-verified
citations, old-pin replay and `contextualizing`-off removal are asserted.
Competency answers ("Ada" with supporting cited relations) and retrieval
timings are now recorded; broader workload characterization remains
characterization-only. #8 stays open.
Full gates pass (850 tests, 94.19%).

**Staging/validation update:** R19 now has operation/payload-identity staging v2
with merged run lineage, bounded paging, integrity checks and durable guarded
reviews; `validate_proposal` enforces schema/byte trust boundaries (seven focused
regressions, notebook 03 exercises stage/replay/list/approve). Full-gate evidence
and checkpoint push follow; #5/#15 remain open.

- Re-ran `uv run python scripts/check.py`: **644 library tests, 94.40% coverage**,
  three repository-example tests, 15 notebook checks, lint/format, metrics,
  build and installed-wheel smoke all pass. GitHub's listed quality checks pass.
- Added an independently invoked, disposable review reproducer:
  [`pr23_regressions.py`](pr23_regressions.py). **All 15 probes fail** at the
  reviewed head, for the behavior described below, not setup/import errors.
  They intentionally assert the required behavior and are outside `tests/` and
  the default CI collection. They are not passing acceptance tests.
- Broader local exploration produced 30 failing adversarial probes, including
  the additional observations below. Local artifacts:
  `/tmp/opencode/test_pr23_review_regressions.py`,
  `/tmp/opencode/pr23-review-regressions.log`,
  `/tmp/opencode/pr23-committed-probes.log`, and
  `/tmp/opencode/synirmos-review-baseline-gates.log`.

Run the persistent reproducer from the repository root:

```bash
PYTHONPATH=.:src TMPDIR=/tmp/opencode uv run pytest docs/reviews/pr23_regressions.py -q --tb=short
```

P1 below means a merge-blocking correctness, safety or required-delivery issue;
P2 means a substantive correctness defect with a narrower impact. These are
not proposed optional extensions or permission to defer required acceptance.

## Merge-blocking findings

### R1 — P1: read sessions do not honor the advertised snapshot

Locations: `src/synirmos/storage/readers.py:232-238`, `:116-124`, `:213-218`.

`PinnedReadSession` ignores `scope.snapshot.commit_horizon`, database identity,
snapshot identity and provenance, and instead scans all commits and picks the
latest. An empty store sets `through_commit=None`, which means *unbounded latest*
to native history reads. Opening on an empty store and then publishing the first
record makes it visible inside the already-open session. An explicit commit
horizon of zero also reads a later record. Reopening an identical supplied pin
after writes can produce different data under the same snapshot identity.

Moreover, candidate IDs come from the **live current projection**. Retracting an
edge removes its current key; the same previously opened session then loses the
edge despite its earlier commit prefix. A new historical read also cannot
discover that removed edge. There is no owned native MVCC read view here.

Required correction: issue/validate real adapter pins and bind discovery and
history to the same native snapshot/prefix, including an explicit empty prefix.
Reuse that view and its authenticated decoding; do not silently substitute
current state for an unrepresentable pin.

Reproducers: `test_empty_session_*`, `test_explicit_commit_pin_*`,
`test_pinned_edge_*`.

### R2 — P1: later retractions change answers at earlier source horizons

Locations: `src/synirmos/storage/readers.py:174-189`, `:197-201`, `:221-225`.

Payload-free retractions are applied solely by commit order. Their retained
neutral audit timing/visibility is never loaded. An assertion known on Nov 28,
retracted with validity/observation/horizon Nov 29, disappears from a Nov 28
query. The edge path resets its winner unconditionally as well; current-key
discovery additionally prevents finding historically retracted edges (R1).

Required correction: authenticate and apply correction/retraction metadata under
the requested source-validity/information horizon, preserving the distinction
from database commit time. Treat malformed payloads as explicit integrity errors,
not implicit retractions or successful empty results.

Reproducer: `test_old_horizon_survives_later_node_retraction`.

### R3 — P1: physical budget capabilities are falsely advertised

Locations: `src/synirmos/storage/readers.py:79`, `:106-113`, `:170-172`,
`src/synirmos/context/providers.py:158-159`, `:179-188`.

The reader advertises enforceable candidate/read-byte ceilings, but fully
materializes IDs and histories before checking the candidate limit, and always
reports `read_bytes=0`. With `max_candidates=0`, all five fixture nodes are still
hydrated before the exception. With `max_read_bytes=0`, a nonempty graph payload
is successfully returned. Opening a session also materializes all temporal
commits before any request-budget check.

Required correction: enforce measurable limits before/incrementally during work,
with actual usage on errors. If native materialization cannot satisfy a requested
guarantee, advertise it as unsupported rather than reporting zero. Retrieval must
share cumulative work/output usage across calls; its fanout/hop caps do not bound
the repeated whole-scope scans in `retriever.py:41-63`, and its metrics at
`:83-88` omit those traversal reads.

Reproducers: `test_zero_read_budget_*`, `test_zero_candidate_budget_*`.

### R4 — P1: evidence-backed context cannot be delivered

Locations: `src/synirmos/context/providers.py:160-164`, `:203-220`,
`src/synirmos/storage/readers.py:110-111`.

Paging adds an entity before its required evidence, then validates that incomplete
trial as a complete `ContextResult`. Even one visible entity plus its visible
evidence raises `referenced evidence must be visible and delivered`. Relationship
pages have the same problem for endpoints delivered on earlier pages. The graph
reader does not load evidence at all; it silently drops every evidence-backed
entity/relationship, potentially returning COMPLETE/empty. It filters dependent
entities after collecting relationships without recomputing endpoint closure.

This blocks the evidence-first repository/document path, not an optional D4
enhancement. Pack dependency-closed groups and implement scoped evidence reads;
unavailable evidence must have an explicit outcome.

Reproducer: `test_visible_evidence_can_be_delivered_with_its_entity`.

### R5 — P1: the final continuation page returns the full selection

Location: `src/synirmos/context/providers.py:181-188`.

After calculating `offset` and `kept`, the COMPLETE branch returns the original
`entities/relationships/evidence`, not the remaining page. Two entities with
`max_results=1` produce a valid first page and a `ReadLimitError` on the second;
other cases repeat earlier records. Cursor validation also lacks a selection
upper bound and full data binding. Page by dependency-closed groups and return
only the chosen page with a snapshot/provider-bound cursor.

Reproducer: `test_context_continuation_delivers_only_next_page`.

### R6 — P1: ontology loading constructs a mixed, unverified release

Locations: `src/synirmos/storage/mappings/ontology.py:60-75`, `:231-289`.

The release marker stores no exact member/version manifest. The loader selects
the newest marker and combines **all** visible class/property winners, without
checking membership or their `release_version`/`release_fingerprint`. Persisting
v1 followed by v2 which omits `works_for` returns v2's fingerprint with v1's
still-active `works_for`. The existing test explicitly expects an independently
inserted `onto:future` class to become part of a release it never belonged to
(`tests/test_ontology_persistence.py:160-162`).

The loader also ignores TRUNCATED/continuation: with v1/v2 and `max_results=5`,
it returns an older marker with mixed elements instead of a complete v2 or an
explicit failure. It discards `created_by`, hardcodes `introduced_in="v1"`, and
does not honor an explicitly pinned release. A separately called retirement
projection is not a substitute for immutable exact release membership. Hierarchy
edges removed in a later release are not retired either.

Required correction: persist exact immutable membership/version references,
publish/activate complete releases safely, validate the reconstructed fingerprint
and metadata, and never compile an incomplete or mixed snapshot. The required
native-compiler linkage is also absent; current `compile_schema` only copies
Python fields.

Reproducer: `test_ontology_loader_returns_exact_release_membership`; additional
local probes confirm truncated-page and metadata failures.

### R7 — P1: retrieval accepts an arbitrary future/unapproved ontology policy

Locations: `src/synirmos/retrieval/retriever.py:10-11`, `:19-31`.

`release` is accepted without checking its approval, fingerprint, creation
horizon, pinned release or relationship to the borrowed reader. Even a release
with fingerprint `tampered`, a future creation date, and a PROPOSED contextualizing
property is accepted. `contextual_predicates` includes retired/proposed properties.
Filtering graph records does not make this policy input trusted. Obtain/validate
an approved release in the same pinned query context and exclude non-active
predicates. Do not allow caller-controlled policy to silently widen traversal.

Reproducer: `test_retrieval_rejects_future_unapproved_release`.

### R8 — P1: names are used as canonical identity, not conservative signals

Location: `src/synirmos/resolution/__init__.py:24-35`.

Both the alleged exact key and canonical entity ID are derived solely from
class plus normalized name. The API has no qualified external identity or
ambiguity/scope input. Two different people named Ada in unrelated sources
necessarily collapse to one entity, without review. This directly contradicts
the agreed identity rule; a name dedup fixture does not establish conservative
resolution. Introduce qualified identity/matching decisions and stage ambiguous
name matches instead of minting global name hashes.

### R9 — P1: a failed journal write can silently lose an event on retry

Location: `src/synirmos/runtime/orchestration.py:213-228`.

The event is added to `_known` **before** `handle.write`. If the write raises
before writing any bytes, the file size remains the expected size, so the next
append silently skips the never-persisted event as a duplicate. The reproducer
injects one `OSError`; retry returns without persisting the event. If an iterable
fails after one successful write, cached size remains stale and the same handle
instead refuses all further appends. Commit cached append state only after
successful persistence and define validated recovery/poisoning on partial I/O.

Reproducer: `test_journal_failed_write_does_not_lose_event_on_retry`.

### R10 — P1: standalone runtime silently discards later capture pages

Location: `src/synirmos/runtime/documents.py:36-49`.

`run_standalone` captures one page and drops its continuation. With two selected
documents and `max_revisions=1`, it returns one revision and no gaps/status or
continuation. Callers cannot distinguish this from complete ingestion or resume
the omitted selection. Either process pages under a cumulative budget or expose
explicit resumable truncation in `DocumentRun`.

Reproducer: `test_standalone_does_not_discard_capture_continuation`.

### R11 — P1: document job IDs escape the job directory

Locations: `src/synirmos/runtime/document_jobs.py:16-17`, `:30-40`, `:44-46`.

Job IDs are inserted directly into filesystem paths. `job_id="../escaped"`
successfully writes `<directory>/escaped.json`; absolute IDs can select an
arbitrary writable destination. Reads have the same escape and validate neither
payload identity nor required fields beyond version. Encode IDs into safe
filenames, enforce confinement/symlink policy, and validate full typed envelopes.
Fixed `.tmp` filenames plus check-then-replace also lack a concurrent-submit
conflict boundary.

Reproducer: `test_job_id_cannot_escape_job_directory` (disposable directory only).

### R12 — P1: relation evidence is recovered by an ambiguous substring search

Location: `src/synirmos/extraction/deterministic.py:95-105`.

For `Annabel met Ann`, the entity matches have correct distinct offsets, but
`subject.text.index(second.name)` finds `Ann` inside `Annabel`. The relation's
entire quote becomes `Ann` and its span ends at byte 3 instead of 15. It can pass
byte-equality verification while failing to support the relation/endpoints. Reuse
the already captured match coordinates, not a second substring lookup.

Reproducer: `test_relation_evidence_uses_matched_offsets_not_substring_search`.

### R13 — P1: the claimed validated, reviewed, cited vertical is not implemented

Locations: `src/synirmos/extraction/deterministic.py:76-105`,
`src/synirmos/staging/store.py:30-45`,
`src/synirmos/storage/mappings/resolved.py:64-127`,
`src/synirmos/retrieval/retriever.py:73-90`.

- The proposer assigns classes by mention index modulo class count and links the
  first two capitalized tokens with the first compatible predicate, independently
  of the sentence. `Ada never worked for Acme` produces a positive `worksFor`.
  This can be an explicitly labeled test fake, not evidence of grounded JERE
  adaptation or real extraction. There is no JERE facade/integration here.
- Staging is an append-only JSON log, with no validation-result/review lifecycle,
  persisted approve/reject transition or reviewed publication composition. The
  violation gap in `tests/test_guided_extraction.py:128-139` is hand-created by
  the test; production extraction silently omits the incompatible relation.
- The domain mapper cannot publish an extracted domain relation: its default
  profile admits only MENTIONS. Entity/mention records hardcode empty evidence
  IDs and omit distinct assertion supports, polarity and review provenance. The
  retrieval test manually invents a separate profile and `works_for` edge.
- Retrieval returns IDs/triples, not cited source text/quotes/spans or a cited
  answer. Its `citations` merely unions chunk and traversed entity IDs; a traversed
  entity ID is not supporting evidence for its edge.

The smallest real vertical still needs a source-verifying/schema-validation
service, durable review decisions, support-preserving publication of candidates,
and cited evidence assembly using scoped readers. Keep fakes explicitly separate
from those trust boundaries; do not relax grounding to make a demo pass.

### R14 — P1: the final demo and D6 tests do not establish their stated acceptance

Locations: `tests/test_final_demo.py:116-140`, `tests/test_integration.py:143-207`,
`tests/test_integration.py:210-224`, and notebooks `06_final_demo.ipynb`,
`05_dynamic_retrieval.ipynb`, `D6_integration.ipynb`.

The final-demo test never opens a graph, publishes a domain relation, calls
`retrieve`, or verifies a citation. It stages fake proposals and toggles an
in-memory property. Both compared context providers are empty. The final notebook
only prints a hardcoded success-shaped dictionary; notebook 05 inspects source
text rather than running retrieval. The D6 test manually creates Ada/MENTIONS
without extraction/staging/review; its notebook and benchmark time only schema
compilation, not the declared pipeline workloads. Thus notebook execution, these
tests and the CC0 metadata cannot justify closing #8/#17 or claiming a complete
public-document demonstration. Replace placeholders with an executed vertical,
competency answers and verifiable source citations; report missing workload
measurements honestly.

## Additional correctness findings

| ID | Priority | Location | Confirmed problem / required correction |
| --- | --- | --- | --- |
| R15 | P1 | `processing/ontology/registry.py:193-205`, `:302-306` | Merging Person/Organization in the seed retires them without rewriting property domain/range or dependent hierarchy references; release excludes retired elements and fails `validate_release` with unknown `onto:person`. Preserve resolvable supersession and update/validate dependent references before publishing. |
| R16 | P2 | `processing/ontology/compiler.py:13-19`, `extraction/schema.py:29-36` | Registry triple validation accepts an Employee subclass of Person, but the compiled extraction schema rejects the identical triple. Preserve inherited class/property constraints or fail unsupported compilation explicitly; there is no native compilation conformance here. |
| R17 | P2 | `context/providers.py:87-96` | Two visible versions of one entity are returned together; `ContextResult` then rejects duplicate IDs. In-memory context is not a temporal parity oracle for graph reads. Select one qualified historical winner before query/ranking/dependency closure. |
| R18 | P2 | `resolution/__init__.py:29-31`, `:43-60` | A new whitespace alias resolved while merged is added to `_by_key` but not the merge undo log. Unmerge restores the original spelling but leaves the new alias pointing at the survivor. Persistent/restart and nested/out-of-order merge behavior are also unestablished. |
| R19 | P2 | `staging/store.py:30-38` | Staged identity includes incidental `run_id`; the same operation redelivered under a retry run creates another staged ID/row. Even identical submissions append duplicate rows. Use operation/payload conflict identity with separate run lineage. No bounded paging or record-integrity validation exists on staging reads. |
| R20 | P2 | `runtime/orchestration.py:206-208` | File length is not prefix integrity. Replacing an existing event ID with another same-length ID is undetected and append succeeds with stale dedup state. Validate ownership and content/prefix continuity without restoring quadratic rereads. |
| R21 | P2 | `embeddings/index.py:32-37` | A work budget silently limits search to the insertion-order prefix and returns ordinary top-k results, hiding incomplete recall. A perfect match in the next position is missed with no gap/truncation/error. Negotiate bounded whole-corpus admission or return an explicit incomplete outcome. Model/index ports, scope/snapshot/deletion identity and cumulative byte budgets are absent. |
| R22 | P2 | `embeddings/hash.py:25-28`, `embeddings/index.py:17-23` | `cosine_similarity` is a dot product, while `add/search` neither normalize nor require unit vectors. `(100,100)` outranks the exact `(1,0)` match for query `(1,0)`. Normalize/reject invalid input or calculate actual cosine. Hash-fake self-recall does not demonstrate semantic retrieval. |
| R23 | P2 | `storage/mappings/document.py:140-142` | Arbitrary injected vectors are labeled `hash-v1` without an embedding artifact/model/dimension argument. Persist the actual model/config/dimension/metric identity rather than fabricating provenance. |
| R24 | P2 | `processing/ontology/artifacts.py:113-118` | A property whose name equals its own ID, or whose alias repeats its name, is rejected as an alias collision with itself. Class checking already distinguishes owners; property checking does not. |
| R25 | P2 | `context/providers.py:148-155` | `GraphContextProvider` returns the reader's artifact unchanged; changing its own description/config produces identical result/exposure fingerprints. Bind selection-provider identity into the receipt while retaining reader/pin identity. |

`storage/mappings/document.py:60` and `runtime/documents.py:52-58` also eagerly
materialize all mapped entities/edges for a run. Bounded writer batches do not
make these upstream steps streaming; the D2 streaming acceptance is not verified.

## Acceptance and tracking reconciliation

| Issue/slice | Review outcome |
| --- | --- |
| #13 / D2 | Capture, UTF-8 maps, shared CommonMark parsing and deterministic splitter reuse have substantial real implementation/tests; streaming/lifetime and downstream evidence limitations must remain explicit. No new D2 capture escape was reproduced. |
| #14 / D3 | Blocked by R1–R5/R17/R25. Current-key discovery and a commit integer are not a pinned native read session. |
| #2 / ontology artifact | Artifact round-trips exist; merge consistency fails (R15), self-alias handling fails (R24), native logical compilation/linkage remains missing. |
| #3 / ontology persistence | Blocked by R1/R2/R6; exact immutable membership and native compilation acceptance are not met. |
| #4 / lexical embeddings | Hash fake/co-location exist; port, bounded scope-aware model/index identity and honest search admission are incomplete (R21–R23). |
| #15 / D4; #5 / guided staging | Proposal contracts exist, but test fake is not JERE adaptation or validation/review composition (R12–R13/R19). |
| #6 / resolution/publication | Name identity, reversible merge behavior and support-preserving reviewed publication are not met (R8/R13/R18). |
| #7 / retrieval | Policy pinning, physical/cumulative budgets and cited evidence assembly are not met (R1–R7/R13). |
| #16 / D5 | Paging, job safety and journal recovery fail (R9–R11). `JournalManifest` still requires repository ID/URL/anchor; document job dictionaries have no execution/replay integration or persisted budget ledger. Pure commit/PR/document/docstring projections are not delivered merely by changing the event enum. |
| #17 / D6; #8 / final demo | Real vertical, provenance/isolation failure cases and declared workload characterization are not established (R14). |

Recommend reopening #14, #2–#8, #15–#17 against their existing acceptance, not
relabeling required correctness as optional technical debt. Existing review-debt
issues may track later manual review but cannot substitute for implementation.
No issue state is changed by this review; the execution-status override now
records the failed acceptance. #1/#10 must remain open.

## Suggested repair order

1. Constrain job paths and fix journal write-failure recovery without data loss.
2. Implement one native pinned scoped-reader/session path with honest unsupported
   physical guarantees, historical retractions and evidence/endpoint closure.
3. Fix dependency-closed paging and exact ontology membership/compilation.
4. Build validated proposal → persistent review → conservative resolution →
   support-preserving publication; do not derive identity from a name.
5. Bind retrieval policy to that snapshot and return actual cited source evidence.
6. Exercise this same path in runtime/restart tests and real executable notebooks;
   then reconcile acceptance/tracking and split or retitle the expanded PR.

This review adds documentation/reproducers only. No production implementation,
existing user data, reference inputs, PR merge state or issue state was changed.
