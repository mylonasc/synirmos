# Epic: Temporal and epistemic reasoning in Synirmos (v2)

**Integration:** `feature/temporal-improvements` → `main` after review. Owns
Synirmos [#81][s81] and [#83][s83]–[#88][s88]. Ship small verified commits to
the integration branch. Remove the temporary `AGENTS.md` block only in the
merge-readiness commit. Do not close issues on partial acceptance.

## Execution status

**Review remediation — [#90](https://github.com/mylonasc/synirmos/issues/90), verified on branch, pending review.**
T0-A: seven failing regressions now pass. Mapping selection uses the highest
active capability; only JSON arrays are admitted for manifest chains. Verified
mixed declarations and old pins after append/reopen (164 focused checks including
notebook 11). All ten v3/v4 baseline cases and interrupted recovery completed.
T5-3: five failing regressions now pass; effective cutoff, uniqueness and caps
are enforced on snapshots and replay. Bulk eviction measures only the incoming
record (34 focused checks including notebook 13). Capture binding now requires
the frozen revision and exact delivered evidence for earlier spans; rebuild
windowed jobs per `docs/EXTRACTION_BOUNDARY.md`. Notebook 13 uses two spans
of one revision. Reasoning adapters now consume explicit inputs, shared
`reasoning_support` and `positive_projection` rather than importing the point
session. The range verifier replaces visible citations per segment while sharing
the query byte budget (`tests/test_range_reasoning.py`). No pin migration or
public session change. `uv run --locked python scripts/check.py`: 1,221 passed,
2 skipped; coverage 93.11%; examples 7 + 25 passed, 1 skipped; installed wheel
smoke passed. GLiNER model, OpenAI and Ollama integrations were skipped.
Draft [PR #91](https://github.com/mylonasc/synirmos/pull/91) is open. T0-B
validation-only plans verified: eight focused cases including v3/v4 LMDB reopen,
1,229 library tests passed (2 skipped), 93.10% coverage, 32 examples passed
(1 skipped), installed-wheel smoke passed. T1 projection verified: point/range
proof parity and exclusive end in `tests/test_range_reasoning.py`. T1 filter-only
pushdown verified in `tests/test_one_pass_reads.py`: opt-in per pin, checked
fallback for legacy versions, fail-closed index disagreement. Full locked gate:
1,233 library tests passed (2 skipped), 93.08% coverage, 32 example tests passed
(1 skipped), build and installed-wheel smoke passed.

Integrated gate: `uv run --locked pytest -qs tests/test_temporal_story.py` holds
one story date fixed. Alice's belief remains supported as the objective answer
changes from unknown to refuted to both, then supported after reviewed withdrawal.
It verifies cited bytes, exact early/late replay after append and reopen, and
reversible reviewed equality. Full locked gate: 1,234 passed, 2 skipped, 93.08%
coverage; 32 examples passed, 1 skipped; wheel smoke passed. #88 matching fixture
(`uv run --locked python scripts/benchmark_reads.py`, Python 3.11.14, 0.18.1):
150 chunks, 1,208 records, 304 commits; full scan 0.754 s, cold pinned select
0.0096 s, median retrieval 0.7968 s and point evaluation 0.7757 s over ten runs,
zero warm exact-release reads, peak RSS 158,960 KiB, no threshold violations.
These numbers cover the default reader, not the optional horizon filter or #71
capacity matrix. Named Horn scope (#83) verified: mapping 5, directional execution,
scoped named individuals and exact v3/v4 replay. Full locked gate: 1,238 library
tests passed (2 skipped), 93.05% coverage, 32 examples passed (1 skipped),
build and installed-wheel smoke passed. Pending independent review on PR #91.

| Slice | State | Evidence or next action |
| --- | --- | --- |
| T0 — Upgrade and ontology | Implemented, pending review | Locked GestaltDB 0.18.1; all ten v3/v4 baseline cases and interrupted recovery passed. Transitive, symmetric, inverse and ordered chains execute natively. Mapping 4 adds validation-only disjointness, irreflexivity, functional conflicts and closed-class structural checks. Identity signals landed with T3. Named equivalence, left-side class groups, scoped reflexivity and directional restrictions execute under mapping 5. |
| T1 — Publication clocks and typed/signed inputs | Implemented, pending merge gates | Earlier-valid flashbacks retain a later source and review cutoff. Reviewed typed attributes and signed claims project to native facts in `evaluate_signed_point` and `evaluate_range`. `prepare_horizon_filter()` verifies native knowledge filtering for repeated full-scope discovery. |
| T2 — Cited reasoning | Verified for the bounded first release | Cited point-Horn, exact RulePacks, one-step modal queries, and typed/signed finite-range evaluation work on scoped LMDB. Explicit denial and a typed integer guard produce a cited result only on their shared interval. A later retraction changes the next pin, not the old one. |
| T3 — Reviewed lifecycle and equality | In progress | Public `revise_support` preserves the exact assertion/evidence, writes a reviewed interval-scoped correction or tombstone, and rejects stale/conflicting decisions atomically. Pushed at `17d4111`: `merge_entities`/`unmerge_entities` publish/withdraw an audited `ReviewedSameAs` node at the decision clock (revisions are reviewed CORRECT versions that inherit availability clocks), review requires the current commit head, and opt-in `EqualityPolicy` returns separate cited reports in point reasoning and per-segment `RangeEqualityReport`s in finite-range evaluation; unmerge restores separation with observed supports byte-identical. Identity declarations (`PropertyIdentity` FP/IFP, `ClassKey` HasKey) now round-trip through Turtle typing triples plus manifest key groups, are recorded as extraction-only signals without changing the native program or undeclared release fingerprints, and feed a pinned report-only `resolve_identity` scan whose cited candidates never join anything; a merge still requires review. Demonstrated end to end in `examples/onto_kg/notebooks/10_reviewed_identity.ipynb`. Next: T5 inferred retrieval/cross-chunk synthesis. |
| T4 — Read performance and traversal | Implemented, measured | Bounded snapshot-local audit cache (raised to 256 commit tables / 32 MiB per session, `audit_cache_stats` exposed), session-local exact pinned-policy reuse (`GestaltScopedReader.ontology_policy_memo` keyed by the pinned activation; consumers with a different expected release still fail closed), per-reasoning-session program memo, exact incremental payload accounting that removed the quadratic cumulative trial in `_fit_groups`, and one-pass winner selection: full-scope reads now select per-logical-id winners inside the discovery pass itself (reader artifact v5; evidence-cutoff reads ride the same pass; no native payloads retained; targeted reads keep the per-id history path) while the continuation selection digest reuses each record's canonical bytes instead of re-serializing. Measured by `scripts/benchmark_reads.py` on a 150-chunk/1208-record/303-commit LMDB store: whole-graph scan 1.15 s (was ~12 s quadratic, 2.07 s before the one-pass slice), exact `select_pinned` 9.9–13.6 ms cold and 0.0 s for 20 warm loads with 0 warm exact-release re-reads, retrieve x10 13.1 s and point reason x10 13.6 s (both ~1.3 s/call, scan-bound), audit cache ~17k hits / ~3k misses per session. New tests cover reuse per pin/session, wrong `expected_release` on the warm path, concurrent writes, cache counters, scan≡targeted equality, one-pass native iteration guards and continuation round-trips. Remaining per-version decode cost is tracked as #89, re-scoped to upstream visibility-checksum memo + defensive-copy audit after rejecting an in-memory decode memo (a hit must re-read and re-digest the envelope anyway; scalability policy is to remove recomputed constants, not cache them). A floor attribution then showed I/O is 1 ms of the scan and the remainder is CPU integrity work, and shipped the owned slice: publication audits carry a write-time `entity_digest` and `_verify_version`/`_Admission.destination` compare digests instead of rebuilding and re-canonicalizing both sides (pre-digest stores keep the rebuild fallback; forged native and forged audit payloads both fail closed; `entity_digest` is excluded from `semantic_json`). Same-machine before/after: cold scan 0.811→0.755 s, retrieve x10 8.55→7.99 s, reason x10 8.30→7.71 s. Rebuild the default hybrid sidecar for polarity-aware ranking of edge candidates before indexed fanout. |
| T5 — Inferred retrieval and synthesis | Implemented, pending merge gates | T5-1 shipped (opt-in inference-aware traversal): `retrieval.rules.traversal_rules` builds single-step `SubPropertyOf`/`InverseOf`/`Symmetric` expansions from the pinned release only (no storage imports; the `retrieve`-never-imports-`gestaltdb` guard still passes), `retrieve`/`retrieve_indexed` accept `include_inferred=False` and report labeled `derived` edges plus an `inference` summary while `traversed` stays observed-only, and `CandidateSession` gained `incoming` fanout (implemented by `ScopedGraphCandidates` over the same positive world-state adjacency). Negative/belief/staged records never ground a derivation, observed pairs are never re-reported as derived, each derived edge cites its observed base IDs, and conformance is checked against native point entailment at the same pin with the same leaf evidence. Executed in `examples/onto_kg/notebooks/11_inferred_retrieval.ipynb` and `tests/test_inferred_retrieval.py`; documented in `docs/RETRIEVAL.md`. T5-2 implemented: reviewed cross-chunk synthesis (`core/synthesis.py`, `storage/mappings/synthesis.py`, `runtime/synthesis.py`, facade `record_synthesis`/`retract_synthesis`) — claims need >=2 distinct chunk anchors with distinct spans/evidence, every span re-verifies against its own revision's frozen bytes, cited chunk/evidence/endpoints are re-read at the current-head review pin, horizon/backdate/replay rules enforced, retraction restores absence without touching supports; `tests/test_reviewed_synthesis.py` (13 cases) and `12_reviewed_synthesis.ipynb` execute it; contract in `docs/CROSS_CHUNK_SYNTHESIS.md`. T5-3 implemented: bounded rolling discourse context for `JereExtractor` (`processing/agentic/discourse.py`: `DiscourseLimits`/`DiscourseWindow`/`RollingDiscourse`) — a window is fixed by capture ID + information horizon + explicit caps, refuses unapproved and post-horizon records, dedupes by record ID, rolls oldest-first and enforces a serialized-payload byte budget; the window joins the extractor's existing known state (window first, no duplicate IDs) and its `context_id` joins the cache identity, and `JereJobSpec.discourse` carries it through the worker queue. Extraction stays single-subject and the window mints no IDs/approves nothing. `tests/test_discourse_context.py` (10 cases) and `13_discourse_context.ipynb` execute it; contract and breaking note (cache namespace `v4`→`v5`, method version `2`→`3`, one-time JERE cache invalidation) in `docs/EXTRACTION_BOUNDARY.md`. T5 code scope is now complete; remaining T5 work is the merge-readiness gate set. |

**Checkpoint verification:** `uv run --locked --extra rag python scripts/check.py`
passed with 1,150 library tests, 29 example tests (including the new
`10_reviewed_identity.ipynb`), 93.25% reported coverage, build and
installed-wheel smoke. The live GLiNER checkpoint and uninstalled OpenAI
and Ollama adapters account for the skips; LanceDB retrieval ran. This is not
merge readiness. Since the identity-declarations slice: ruff, 1,150 library
tests (7 new `tests/test_ontology_identity.py` cases plus 4 new `signals_world`
resolve cases in `tests/test_reviewed_equality.py`: cited IFP/HasKey candidates,
no-effect-until-review, `max_matches`/`max_work` caps and undeclared-release
emptiness) and the executed notebook (declared signals, cited candidates that
apply nothing, reviewed join) pass. Since the #88 read-reuse slice: ruff, the
library suite (new `tests/test_read_reuse.py`: per-session/per-pin policy reuse
with zero warm graph reads, wrong `expected_release` fail-closed on the warm
path, concurrent writes never refreshing a warm pin, one program load per
reasoning session; audit hit/miss counter assertions; a decomposition-invariant
test for incremental payload accounting) and `uv run python
scripts/benchmark_reads.py` (exit 0; numbers above) pass; the remaining
per-version decode cost is published as #89. Since the one-pass read slice
(reader artifact v5): ruff, the full gate (`1,159` library tests, `7+22`
example tests, 93.30% coverage, build and wheel smoke) and a clean
`scripts/benchmark_reads.py` (exit 0; whole-scope scan 1.15 s, retrieve x10
13.1 s, point reason x10 13.6 s) pass; new `tests/test_one_pass_reads.py`
pins scan≡targeted equality (corrections/retractions/evidence), the
one-native-pass guard and continuation round-trips, and the
indexed-retrieval test now forbids full-scan winner selection. #89 is
re-scoped to the upstream checksum-memo/defensive-copy floor after rejecting
an in-memory decode memo. A follow-up floor measurement (`scripts/experiments/
read_floor_breakdown.py`, `read_floor_micro.py`; documented in
`docs/READ_PATH_PERFORMANCE.md`) attributes the warm 0.81 s scan as 1 ms raw
LMDB supply / 0.27 s native decode / 0.32 s audit decode+cross-check (of which
`_verify_version` alone is 120 µs/version) / 0.18 s materialise+paging: the
floor is the integrity protocol in Python CPU, not the hardware, and the
ranked next levers are a write-time entity-digest cross-check (ours), the #89
upstream items, and candidate scoping (#84) for per-query asymptotics. The
digest slice shipped on top of that (new `tests/test_audit_digest.py` plus an
exactly-one-canonicalization guard in `tests/test_one_pass_reads.py`):
audits carry a write-time projection digest, verification compares digests,
and same-machine before/after measures cold scan 0.811→0.755 s, retrieve x10
8.55→7.99 s, reason x10 8.30→7.71 s — a ~6% constant-factor cut, confirming
the remaining big slices are upstream #89 and candidate scoping, not more
owned per-version work. The two #89 items are now specified upstream with
code-level specs and acceptance: [gestaltdb#621][g621] (immutable-prefix
visibility-checksum memo in `ensure_temporal_indexes`, dominating targeted
per-id paths) and [gestaltdb#622][g622] (no per-read `copy_payload` deepcopy —
frozen or borrowed payloads, isolating the 0.277 s discovery slice). #89
remains open as the integration tracker until a GestaltDB release ships them
and the targeted-lookup paths are re-measured on the same harness.

Since the T5-1 inferred-traversal slice: `uv run --locked --extra rag python
scripts/check.py` passes with 1,175 library tests (2 skipped), 7 + 23 example
tests (1 skipped, including the new `11_inferred_retrieval.ipynb`), 93.26%
reported coverage, build and installed-wheel smoke. New
`tests/test_inferred_retrieval.py` adds 10 cases: opt-in inverse/subproperty/
symmetric steps with cited observed bases, negative/belief and staged records
never grounding a derivation, observed-pair deduplication, declaration counts,
byte-identical default-off output, native point-entailment conformance at the
same pin with identical leaf evidence, and indexed `incoming`-fanout parity. The
executed `examples/onto_kg/notebooks/11_inferred_retrieval.ipynb` demonstrates
the same slice end to end. Expansions live in the
storage-free `retrieval.rules` module, so the `retrieve`-never-imports-storage
guard still passes; `retrieve_indexed` was split (`_expand_one_hop`) to keep
cyclomatic complexity at 25 instead of 42. Breaking note recorded in
`docs/RETRIEVAL.md`: the `CandidateSession` port requires
`incoming(target_ids, predicates, *, fanout)`; retrieval output only gains the
`derived`/`inference` keys and the `derived_edges` metric.

Since the T5-2 cross-chunk synthesis slice: `uv run --locked --extra rag python
scripts/check.py` passes with 1,188 library tests (2 skipped), 7 + 24 example
tests (1 skipped, including the new `12_reviewed_synthesis.ipynb`), 93.08%
reported coverage, build and installed-wheel smoke. New
`tests/test_reviewed_synthesis.py` adds 13 cases: tampered/missing per-revision
bytes named in the failure, chunk-window containment, crossed and shifted
citations refused, single-chunk/repeated-span/shared-evidence claims rejected
at the contract, foreign predicates, past-horizon spans refused at the pin and
accepted at their own capture horizon, backdated reviews, replay idempotence,
and retraction restoring absence while supports stay byte-identical and the
claim is re-endorsable as a fresh audited decision. Scoped readers attach
evidence through citing records (`ContextResult.evidence`), so span validation
reads chunk anchors once and checks each span's evidence citation that way;
synthesis writes carry the pinned `ontology_release`, so their `WritePolicy`
must match it. Contract and version notes in `docs/CROSS_CHUNK_SYNTHESIS.md`;
no existing API changed (new facade methods `record_synthesis`/`retract_synthesis`).

Since the T5-3 rolling discourse slice: `uv run --locked --extra rag python
scripts/check.py` passes with 1,198 library tests (2 skipped), 7 + 25 example
tests (1 skipped, including the new `13_discourse_context.ipynb`), 93.06%
reported coverage, build and installed-wheel smoke. New
`tests/test_discourse_context.py` adds 10
cases: oldest-first eviction inside the entity cap, refusal of post-horizon and
non-approved records, the single shared byte budget across both slots (refusal
when a record cannot fit, older records rolling out when it can), window
identity binding capture ID/horizon/order, over-limit snapshot refusal,
`JereJobSpec` queue round-trip, a windowed proposal reusing a published
canonical entity while every evidence span still verifies inside its own
subject, replay hitting the cache, and windowed vs unwindowed attempts never
sharing a cache entry. `processing/agentic/discourse.py` holds the contracts;
`JereExtractor` merges the window into its existing known state and hashes
`context_id` into the cache identity, so the bump `jere-neutral-v4`→`v5` and
method version `2`→`3` invalidates existing JERE caches exactly once
(breaking note in `docs/EXTRACTION_BOUNDARY.md`). Extraction remains
single-subject and cross-chunk claims remain the reviewed-synthesis path.

## What upstream now covers

Synirmos 0.4.0 uses GestaltDB 0.17.0. The dependency target is
[GestaltDB 0.18.1][release], not a Synirmos release:

- [GestaltDB #613][g613] ships indexed version horizons (`knowledge_time`,
  `HorizonPolicy`, `GraphReadView`) including older-prefix intersection.
  Synirmos still owns capture/review policy and authorization. A legacy v5
  temporal index can serve unfiltered historical reads; prepare/rebuild it
  explicitly before using horizon queries. Rebuilding an index does not stamp
  legacy versions with knowledge coordinates.
- [GestaltDB #614][g614] ships `ComposedReasoningContext` for equality, signed
  temporal closure, and bounded modal queries over a shared view. It does not
  confer `ScopeGrant` authority, review identity, or feed inferred closure
  conclusions back into the modal evaluator.
- [GestaltDB #615][g615] ships `PinnedTemporalTypedSource` /
  `project_temporal_range`, bounded numeric/interval filters and facets, and
  signed/comparison/cross-world stored rule premises. Reuse the projection and
  filter contracts where the admitted input supports them. Keep read-only query
  evaluation separate from `graph.rules.run` / `maintain`, which can write.
- [GestaltDB #616][g616] remains open: fast authenticated batch commit metadata
  and bounded enumeration of all minimal supports. Neither blocks first-witness
  reasoning. Do not advertise a single witness or ranked supplied supports as an
  exhaustive enumeration.

## Non-negotiable contracts

- Keep **event validity**, **source availability** (`info_horizon` with
  `observed_at` retained as capture evidence), and **database commit horizon**
  independent. Half-open intervals use the neutral `ValidInterval`. Never infer
  source availability from chapter number, a model date, or the database commit
  clock. At the same story time, a later source horizon can reveal earlier facts.
- Gate domain claims at the query's event point/range. Resolve frozen evidence
  revisions, approved ontology/rules and review decisions at their applicable
  information/authority horizon, not by demanding that the text or rulebook
  existed at the story time. Use the same commit prefix and grant, and never
  backdate a review to make new policy visible in an old pin.
- Scope before evaluation: only approved admitted records, endpoints, world
  accessibility links, equality decisions, and evidence. A native database pin
  authenticates history but is not a Synirmos grant. Do not evaluate against the
  full store and redact inferred answers later. Keep model/caller suggestions
  untrusted; don't silently read latest, widen the scope, or repair indexes.
- Distinguish observed assertions, equality justifications, and derived facts.
  Keep approval separate from epistemic `supported`, `refuted`, `both`, or
  `unknown`. Explicit denial is not absence; belief-holder identity is not
  source/extractor identity. Use declared accessibility links for modal queries.
- Keep native classes in adapters. Bound admitted facts, interval endpoints,
  derivations/proofs, modal states, and cache entries/bytes; report limits and
  missing evidence explicitly. Do not treat caps as guarantees of time or RSS.

## Delivery order and acceptance

### T0 — Dependency, schema, and ontology foundation ([#83][s83])

1. Raise `pyproject.toml` to `gestaltdb[lmdb,arrow]>=0.18.1,<0.19`, lock 0.18.1,
   rerun `scripts/ontology_baseline.py`, and update the capability inventory.
2. Verify v3/v4 exact activation and compilation bindings on LMDB; if a compiler
   revision changes, use explicit verified reactivation/migration rather than
   bypassing integrity checks or rewriting old pins. Test before and after
   append/reopen. Document any required index preparation.
3. Extend canonical Turtle/policy manifest round-trips with transitive,
   symmetric, inverse and ordered property-chain declarations first, then the
   other admitted Horn constructs, validation-only constraints and identity
   signals. Retain closed-world multi-class extraction alternatives; do not
   compile them as simultaneous logical domain/range requirements. Reject
   unsupported declarations instead of discarding them.

The first Horn increment is usable through `OntologyProperty.entailment`.
For example, register `onto:follows` and then author:

```python
from synirmos.processing.ontology import OntologyProperty, PropertyEntailment

precedes = OntologyProperty(
    property_id="onto:precedes",
    name="Precedes",
    entailment=PropertyEntailment(transitive=True, inverse_of="onto:follows"),
)
```

`OntologyDocument` emits the corresponding OWL statements and verifies that
the manifest agrees with the document. Properties without declarations retain
their existing release and compilation identity. The offline executable check
is `tests/test_ontology_document.py::test_property_entailment_round_trips_and_executes`.

Ordered composition is usable through `OntologyProperty.chains`:
`PropertyChainDeclaration(steps=(p, q))` composes 2..8 ordered declared
properties whose result is the declaring property itself. Chains are
manifest-only — the Turtle document never carries `owl:propertyChainAxiom`
(RDF-list blank nodes are not an exchange form) and strict import rejects it —
and a declaring release compiles native `PropertyChainN` axioms under mapping
version `3` while entailment-only (`2`) and undeclared (`1`) releases are
untouched. Chains are native entailment only and never become a single-step
retrieval expansion. The offline executable check is
`tests/test_ontology_document.py::test_property_chain_round_trips_and_executes_natively`.

### T1 — Publish typed, temporal, and signed inputs ([#85][s85], [#86][s86])

1. Add datatype declarations, schema-admitted attributes separate from reserved
   graph/provenance keys, per-candidate event intervals, polarity, world and
   holder. Carry these through serialization, staging and reviewed publication;
   include semantic qualifiers in statement identity without collapsing
   distinct reviewed supports. Keep unqualified existing inputs in `world`.
2. Stamp admitted native versions with effective `knowledge_time` (later of
   source availability and the audited review, when present) and verify stamps
   against neutral audit metadata. Prefer filter-only pushdown
   until native ordering is proven equivalent to neutral replay. Specify a
   checked legacy fallback or explicit non-destructive migration for unstamped
   versions, with no silent record loss. Keep source/artifact and event reads
   distinct even when their times happen to agree.
3. Prove a flashback is invisible before it is known, and visible with an exact
   byte-verified citation at its earlier valid time after it is known. Cover
   out-of-order backfills, changed MVCC prefix, reserved-key collisions, and
   invalid literal types.

### T2 — Offline, cited `ReasoningSession` ([#84][s84], [#86][s86])

1. Pin an immutable, content-fingerprinted RulePack alongside the exact approved
   ontology, independently of extraction schema. Make the session borrow the
   authorized reader; it must not outlive that reader. Start with compiled Horn
   inference and first-witness citations on a small approved LMDB fixture.
2. Integrate typed range, signed claims and modal accessibility via native
   adapters. The adapter must present scope-admitted inputs before evaluation;
   if a native adapter cannot honor that boundary directly, use a scoped
   projection rather than pass it the live database. Don't conflate positive
   typed projection with signed range, or globally canonicalize an opaque
   belief world without an explicit equality policy.
3. Return dated conclusions separately from observations, with exact leaf
   versions, independently verified frozen byte spans, and distinct proof and
   coverage gaps. Verify all four truth statuses, absent accessibility, and no
   leakage across approval, collection/source grant, or information horizons.

The Horn adapter evaluates positive facts at one point. An exact ontology
activation and membership are read at the information cutoff; that lookup
does not admit event data at a different time. Domain facts still come from
the approved event-time view on the same pin. The evaluator omits previously
reviewed rows without an authenticated decision clock, with a coverage gap,
and never treats negative or agent-world edges as positive facts. The offline
LMDB example is `tests/test_point_reasoning.py`.

`evaluate_epistemic` separately evaluates a ground atom or one modal operator
over that atom. Worlds and approved temporal accessibility links are projected
from the scoped event context; a holder qualifier alone does not create a
link. Modal status does not include RulePack-derived conclusions. Input gaps
prevent evaluation, as distinct from the open-world `unknown` status. Verify
belief vs. a refuted objective claim, conflicting signs and replay in
`tests/test_epistemic_reasoning.py`.

`evaluate_range` bounds the requested window to the host-issued pin. It selects
exact approved winners and evidence on elementary half-open intervals before
giving typed positive facts and explicit denials to GestaltDB's signed engine.
`RuleAtom(denied=True)` never matches absence. A comparison tests same-kind
literal values without changing observations. Proof leaves are mapped back to
the version that held on that segment. The adapter does not give native range
sources access to the live graph; their storage membership rules do not encode
Synirmos grants. See `tests/test_range_reasoning.py` for interval boundaries,
typed proof leaves, retraction and replay.

### T3 — Correction, retraction, and identity ([#81][s81], [#87][s87])

Publish reviewed, idempotent correction/retraction of a **specific support**,
carrying actor, reason, timing, target version and retained audit/evidence.
Persist reversible approved aliases without rewriting observed endpoints. Run
native `resolve` (`infer=False`) over scope-admitted pinned facts so declared
functional/inverse-functional properties and class keys yield cited candidates
for review only; candidates apply nothing. Confirm one support can be
withdrawn without erasing corroboration; a merge can change a deduction only
in eligible pins, and unmerge restores separation after reopen.

### T4 — Measured reads and polarity ([#88][s88], part of [#84][s84])

Avoid refetching/decoding authenticated commit audit sections for each record.
Cache inside the borrowed session only, with bounded retention and per-version
verification intact. Separate exact ontology activation loading (`select_pinned`)
from selection of corpus hits; same-session reuse never crosses scope or pin.
Compare the same ~150-chunk LMDB workload against the reported ~12 s scan and
sub-second target, including cache/miss counts and integrity/concurrent-write
tests. The bounded reference retriever can still scan its authorized corpus to
rank hits; do not describe that as an indexed search. Both retrieval paths must
exclude explicitly negative edges from ordinary positive traversal.

The reader retains at most 256 commit audit tables and 32 MiB of estimated
table/string size per borrowed session; oversized tables are read without
retaining them. A cache hit still verifies the selected neutral audit row
against the exact native version. Full-scope reads (reader artifact v5)
select winners inside the single native discovery pass — winner state is the
validated audit envelope plus version id, never a native payload object —
and the evidence-cutoff lookups reuse that same pass; targeted requests keep
the per-id history path, and every iterated version still pays the full
audit decode and cross-check. Measured on the #88 harness
(`scripts/benchmark_reads.py`, 150 chunks/1208 records/303 commits, LMDB):
the whole-graph `select` scan takes 1.15 s (reported ~12 s quadratic, 12.3 s
at 888 records after the audit fix, 2.07 s after incremental accounting),
exact pinned policy load is 9.9–13.6 ms cold, 0.0 s across 20 warm loads with
zero warm exact-release re-reads, `retrieve()` x10 takes 13.1 s and point
reasoning x10 13.6 s — both scan-bound at ~1.3 s/call, with the residual
per-version decode/verification floor re-scoped to #89 (upstream
visibility-checksum memo and defensive-copy audit; an in-memory decode memo
was rejected as both weakly effective and against the scalability direction).
`docs/READ_PATH_PERFORMANCE.md` explains the mechanism end to end. Default
hybrid generation recipe v3 adds edge polarity to candidate metadata; rebuild
sidecars explicitly. Hydrated edges always get a same-pin polarity check,
including older custom recipes that do not have polarity in their metadata
(where denials can consume the candidate fanout until the sidecar is rebuilt).

### T5 — Inferred retrieval and cross-chunk synthesis ([#84][s84], [#87][s87])

Once T2 is stable, support opt-in inverse/bidirectional and subproperty
traversal, then opt-in labeled, cited inferred edges in reference and indexed
retrieval. Add a reviewed synthesis record for several spans from the same
authorized scope. Verify each against its own frozen bytes and bound the
rolling discourse context by capture and information horizon. Keep chunk-level
extraction single-subject and leave standard retrieval observed-only by default.

## Merge gates

- Offline executable LMDB demo: query one story date at early and late
  information horizons, with a belief, a later objective denial, and a
  later-known earlier-valid flashback. Replay the early pin after append/reopen,
  then demonstrate reviewed retraction and reversible equality. Every cited
  result either traces to exact bytes or is labeled incomplete.
- Run focused conformance, ontology baseline, install/wheel, migration and
  integrity checks and the full `uv run --locked python scripts/check.py` gate;
  record the matching #88 benchmark and optional-dependency coverage explicitly.
- Record implemented vs. remaining issue acceptance in this epic, document
  migration/index behavior, then remove the temporary branch block and present
  the integration branch for review. Upstream #616 is not a merge blocker.

[s81]: https://github.com/mylonasc/synirmos/issues/81
[s83]: https://github.com/mylonasc/synirmos/issues/83
[s84]: https://github.com/mylonasc/synirmos/issues/84
[s85]: https://github.com/mylonasc/synirmos/issues/85
[s86]: https://github.com/mylonasc/synirmos/issues/86
[s87]: https://github.com/mylonasc/synirmos/issues/87
[s88]: https://github.com/mylonasc/synirmos/issues/88
[s89]: https://github.com/mylonasc/synirmos/issues/89
[release]: https://github.com/mylonasc/gestaltdb/releases/tag/v0.18.1
[g613]: https://github.com/mylonasc/gestaltdb/issues/613
[g614]: https://github.com/mylonasc/gestaltdb/issues/614
[g615]: https://github.com/mylonasc/gestaltdb/issues/615
[g616]: https://github.com/mylonasc/gestaltdb/issues/616
[g621]: https://github.com/mylonasc/gestaltdb/issues/621
[g622]: https://github.com/mylonasc/gestaltdb/issues/622
