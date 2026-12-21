# Read-path performance: what was fixed, what remains

Written 2026-12-21, after slice T4/#88 (session read reuse), and updated the same
day after the one-pass winner-selection slice. This document explains, in
mechanism-level detail:

1. what made whole-corpus authenticated reads quadratic (> 10 s on a ~150-chunk
   store), and what removed that behavior;
2. what made every whole-scope read decode all history twice, and what removed
   the second pass;
3. what still costs ~1.15 s per whole-scope read and ~1.3 s per `retrieve()` on
   the same store, and which concrete options remain for sub-second behavior.

It is not the formal scale review — that is
[GestaltDB capabilities/measurements](GESTALTDB_SCALE_REVIEW.md) plus the
deferred workload/SLO matrix in [#71] — and no number here is a capacity claim.
Every number below is reproducible with `scripts/benchmark_reads.py`
(section "Reproducing"). Issues: [#88] (measured, kept open pending review),
[#89] (re-scoped to the upstream checksum/defensive-copy floor).

## Glossary

Readers are assumed to know performance-oriented data structures and the basic
shape of GestaltDB (a labeled property graph whose vertices/edges/history live
in keyed KV stores with secondary indexes), and that Synirmos is a library
wrapped around it. Terms specific to this read path:

| Term | Meaning here |
| --- | --- |
| logical ID vs version ID | A node/edge has one stable *logical ID* ("Ada7"). Every write creates a new immutable *temporal version* with its own *version ID*. A logical ID has a version history; queries pick the version(s) visible at a read point. |
| commit / commit horizon | Every write batch publishes a monotonically numbered commit. A *commit horizon* is a commit number: "see everything up to and including commit N, nothing after." |
| MVCC snapshot, pinned read session | LMDB gives each open read view a frozen view of the KV state. Synirmos opens one such snapshot per read session and *pins* it: all reads in that session observe exactly one immutable prefix of history. Nothing another thread writes later can change what the session sees. |
| bitemporal read point | Two independent clocks: *valid time* (when the fact holds in the world) and *information horizon* (when the source could know it). A `ReadPoint(valid_time, info_horizon)` selects versions whose valid interval covers the first and whose knowledge cutoff is at or before the second. |
| winner selection | Among all versions of one logical ID that are visible at the read point and admitted by scope, the highest-ranked one by `(valid start, info horizon, observed_at, commit_id, ordinal)` wins. Retractions are versions too: a retraction can win, which means "no record". |
| neutral audit envelope | For every published version, Synirmos also stores a canonical record of the *write intent* (the neutral model plus the native fields it implies) inside the commit's metadata, keyed by version ID. The reader cross-checks the materialized native version against this envelope on every read. |
| "authenticated" read | Not cryptographic signing — tamper *evidence*, not tamper *proof*. Pedagogical example: someone edits the stored payload of "Ada7 works at Acme7" directly in the KV store so the edge now says "Acme-Evil". The native version no longer matches the audit envelope's `entity()` projection, so `_verify_version` fails and the reader raises `ReadIntegrityError` instead of returning the edited record. A second example: a version claims `commit_id=7, ordinal=2` but the commit descriptor at that slot lists a different version ID, or a record envelope's SHA-256 no longer matches the digest recorded in its commit descriptor — both also fail closed. Authentication here = "every returned record is cross-checked against independently stored commitments for that exact version." |
| scope grant / `GraphScope` | The frozen admission set for a session: principal, collections, source instances, approval statuses, limits, and the pinned snapshot. Reads that ask for anything outside it are rejected, not filtered later. |
| dependency-closed group | An indivisible paging unit: an entity alone, a relationship plus both endpoint entities, or an evidence record. Output is truncated only between groups, so a delivered relationship never dangles an undelivered endpoint. |
| canonical JSON / fingerprint | `json.dumps` with sorted keys and tight separators, hashed (SHA-256) or byte-counted. Deterministic across runs, so fingerprints and byte totals are stable. |
| usage accounting | Every result carries exact `results` and `output_bytes` (the canonical-JSON size of the delivered payload) checked against `ReadLimits`. `output_bytes` is not an approximation: a limit breach must stop the read *before* over-delivery. |
| continuation token | The fingerprint of the whole dependency-closed selection plus an offset: `sha256(selection):k`. Page 2 re-verifies it is reading the same selection it started. |
| session-local memo | A per-pin cache that dies with the read session (audit-table cache, ontology-policy memo). Reuse never crosses a scope, a pin or a session, so it cannot serve data from a different snapshot. |

## Architecture at a glance

```
 facade (Session.retrieve / point reasoning)
   │  builds ContextRequest, consumes ContextResult
   ▼
 context providers (select / select_pinned / _fit_groups / page_records)
   │  usage accounting, dependency-closed groups, continuation
   ▼
 GestaltScopedReader (synirmos)                     ← "authenticated" layer
   │  winner selection inside one native scan pass (full scope)
   │  or per-id history lookup (targeted requests)
   │  audit envelope fetch + cross-check (_verify_version)
   │  audit-table cache (256 commits / 32 MiB, per session)
   │  ontology policy memo (per pinned activation)
   ▼
 GestaltDB temporal read view (one MVCC snapshot per session)
   │  logical-history index lookup, per-commit iteration,
   │  commit descriptor + record envelope decoding,
   │  index-freshness gate, defensive payload copies
   ▼
 KV store (LMDB): one MVCC snapshot for the whole session
```

On the KV side, each commit contributes roughly:

```
 commit descriptor        → version_ids[] + record_digests[] + metadata
                            (metadata carries Synirmos's "synirmos_graph"
                             audit-intent table for that commit)
 record envelope (per version) → the native NodeVersion/EdgeVersion bytes,
                            SHA-256-checked against the descriptor digest
 visibility marker (per commit) → present iff the commit is visible
 logical-history index    → (kind, logical_id) → commit/ordinal locators
```

A whole-scope read therefore does, in principle: one pass over visible
commits/versions to discover IDs, then for each logical ID a history lookup,
winner selection, audit cross-check, and record materialization; then evidence
lookups; then grouping, byte accounting and fingerprinting. The two performance
stories below are about how much *extra* work that pipeline used to do per
unit of output, and how much irreducible native work remains.

## The workload being discussed

`scripts/benchmark_reads.py` rebuilds the shape reported in #88 (deterministic
extraction fake, no network/model; publish phase included in wall time but not
counted as read cost):

| Quantity | Value |
| --- | --- |
| chunks / publications / evidence records | 150 / 150 / 450 |
| commits in store | 303 |
| delivered records in a whole-scope read (entities+relationships) | 1,208 |
| peak RSS of the harness | ~172 MiB |

Machine: Linux x86-64, Python 3.11, GestaltDB 0.18.1. Numbers vary ~3x with
machine noise; the pre/post differences are orders of magnitude larger.

## The resolved problem: quadratic whole-scope reads

Reported shape (#88): a ~150-chunk LMDB store, one pinned session, a whole
authorized `select` — **> 10 s**, growing superlinearly with corpus size. Two
independent compounding causes; both had to go.

### Cause 1 — the audit table was re-fetched per version

Every materialized version must be cross-checked against its audit envelope
(the "authenticated" property above). The envelope lives in the *commit's*
metadata, so reading it means fetching that commit's audit table. Before the
fix the reader called `get_temporal_commit(commit_id)` per version: decoding
the descriptor, every record envelope of that commit (each SHA-256-checked),
and the metadata — then throwing all of it away except one string. Versions of
the same commit paid that cost again and again: work ≈
`Σ_commits (versions_in_commit × commit_size)`, i.e. quadratic in commit size
even before any Python-level inefficiency.

Fix: a bounded LRU inside `GestaltScopedReader` (`readers.py`) keeps the
neutral audit-intent *table* per commit for the session's life
(256 commit tables / 32 MiB — raised from 64 / 8 MiB because a 303-commit
store thrashed the old bounds; measured ~10 KiB/table, ~3 MiB retained).
Counters are exposed as `audit_cache_stats`; the benchmark session measured
20,158 hits / 5,146 misses. The snapshot is immutable, so this cache can never
serve stale data; it dies with the session.

### Cause 2 — quadratic usage accounting in `_fit_groups`

The subtler one, and the one that dominated after Cause 1 was cached. Proof it
dominated: probing a 888-record store with the audit cache in place but before
any accounting fix gave **12.3 s** (cold or warm; cache hit rate ~60%) —
commit fetching was no longer the bottleneck, yet the scan was still ~12 s and
quadratic.

The mechanics: `page_records` must deliver exactly `output_bytes` worth of
canonical JSON. The original accumulator re-validated by *rebuilding and
re-canonicalizing the whole cumulative trial result after every added group*:

```
 group 1  → canonicalize(rec(1))
 group 2  → canonicalize(rec(1)+rec(2))
 group 3  → canonicalize(rec(1)+rec(2)+rec(3))          O(n²) record serializations
   ...
 group n  → canonicalize(rec(1..n))
```

Worse, each group re-serialized records *and* re-ran pydantic validation of
the rebuilt result. For 1,208 records that is ~730k record serializations
instead of 1,208.

Fix — an exact decomposition, not an approximation. `ContextResult` payload
bytes are the length of
`{"entities":[...],"evidence":[...],"relationships":[...]}` rendered with
sorted keys and tight separators. `json.dumps` renders a list as
`"[" + ",".join(items) + "]"`, so per-record canonical lengths are
**additive**: the total is computable from `(count, Σ item bytes)` per section
plus a constant of braces/keys/commas. `core/context.py` now exposes
`record_payload_bytes(item)` (one serialization per record) and
`payload_bytes_from(sections)` (O(1) reconstruction of the exact total), and
`_fit_groups` accumulates counters incrementally, checking the monotone
ceilings after each group: the first group whose addition breaches a limit is
exactly where full-result accounting would have raised, so truncation
positions are byte-identical.

```
 before:  per group g:  serialize all kept records            → O(n²)
 after :  per record r: serialize once, add to running sums   → O(n)
```

`ContextResult.payload_bytes` became a cached property (one canonicalization
per delivered record for the final result too), and a test pins the
decomposition identity against the legacy whole-result formula, including
Unicode and empty-section cases. Truncation and tamper tests pass unchanged.

### Session reuse wins measured in the same slice

These do not remove the scan floor but remove repeated full re-reads of
unchanged pinned data:

- `GraphOntologyContextProvider.select_pinned` memoizes the verified ontology
  policy on the borrowed reader (`ontology_policy_memo`, keyed by the pinned
  activation; a consumer with a different `expected_release` still fails
  closed on the warm path). Cold 9.9 ms, 20 warm loads ≈ 0.0 s with **0**
  graph re-reads.
- `GestaltPointReasoningSession._program_context` compiles the program/rule
  pack once per session instead of per `evaluate()`.
- A fresh pinned session still costs ~0.14 s (snapshot + pin verification),
  which is why the facade's session reuse matters for multi-query use.

### Measured, before → after

| Measurement (same store unless noted) | Before | After |
| --- | --- | --- |
| whole-scope read, 888-record store | 12.3 s (quadratic) | 0.88 s |
| whole-scope read, 1,208-record store | ~12 s → ~23 s extrapolated (quadratic) | **2.07 s** (linear) |
| `select_pinned` cold / ×20 warm | full policy re-read each call | 9.9 ms / ≈ 0.0 s, 0 re-reads |
| `retrieve()` ×10, one session | > 10 s per call + redundant policy auth | 20.2 s total, dominated by the corpus read |
| audit fetching | per version, whole commit decoded | 20,158 hits / 5,146 misses, ~2.6 MiB retained |

Caveats that survive the fix on purpose: the caches bound *retained neutral
tables*, not RSS or physical work; the benchmark thresholds are noise-tolerant
gates, not SLOs; and #88 stays open because the sub-second bar is met at 888
records but not at 1,208 (2.07 s > 1 s).

## Resolved (round two): every full-scope read decoded all history twice

With the quadratic accounting gone, the 1,208-record scan still cost 2.07 s.
A fresh profile (7.08 s under cProfile vs 2.07 s native — read the shape, not
the split) showed the scan paying the native decode pipeline twice:

```
  pass 1 (_discover_ids):  iter_node_versions()/iter_edge_versions()
                           → materialize + deep-copy every visible version,
                             keep only the logical IDs, throw the rest away
  pass 2 (winner selection): iter_node_versions(logical_id) per id
                           → re-materialize and re-copy the same versions,
                             and each per-id history lookup re-enters the
                             native index-freshness gate: 2,108 checksum
                             gates → 658,835 KV get_metadata calls per scan
```

Fix (reader artifact v5): full-scope reads select winners **inside the
discovery pass itself** (`GestaltScopedReader._winner_maps`). Per logical ID
the reader retains only the winner's validated audit envelope and version id
— the neutral record materializes from the envelope alone — so native payload
objects are never held, selection state is linear in logical IDs, and it dies
with the call. The evidence-cutoff lookups ride the same node pass under the
evidence inclusion policy. Targeted reads (explicit `entity_ids`/
`relationship_ids`, indexed retrieval, ontology policy reads) keep the per-id
history path. Every iterated version still pays the full audit decode and
`_verify_version` cross-check; nothing about authentication is skipped or
memoized.

Companion (same slice): `page_records` serialized each delivered record once
for byte accounting and again — once per group occurrence, twice for shared
endpoints — for the continuation selection fingerprint. The fingerprint is now
a length-prefixed SHA-256 over each group entry's kind, id and *already
computed* canonical record bytes, plus the canonical gaps list
(`synirmos:selection:v2`). Integrity binding is unchanged (any content,
order, grouping or gaps change alters the digest); continuation tokens from
the old whole-structure digest do not carry over.

| Measurement (same 1,208-record store) | v4 path | v5 one-pass |
| --- | --- | --- |
| whole-scope read | 2.07 s | **1.15 s** |
| `retrieve()` ×10, one session | 20.2 s | **13.1 s** (≈1.3 s/call) |
| point reason ×10 | 19.8 s | **13.6 s** (≈1.36 s/call) |
| per-id index-freshness gates per scan | 2,108 | 0 (full path checks per commit) |

Point reasoning is scan-bound too: each `evaluate()` performs a full-scope
read to hydrate cited supports, then verifies each cited claim subject through
targeted `_reasoning_version` lookups — so it picked up the same scan win,
with the cited-version verification as its remaining remainder.

## The remaining problem: the per-read decode floor

The scan is linear and single-pass, but each whole-scope read still pays
~0.95 ms per delivered record (1.15 s for 1,208 records), and reference
`retrieve()` still reads the *full authorized corpus* for ranking — every
call pays the scan again (13.1 s for 10 calls). The v4-scan profile shape
still explains the floor; what remains after removing the double decode and
the per-id freshness gates is the per-version pipeline:

| Cost | v4 scan (profiled) | v5 status |
| --- | --- | --- |
| defensive payload copies | 18,106 `copy_payload` calls → **1,570,850 recursive `deepcopy` calls** | roughly halved (one pass, not two); what's left is GestaltDB copying each payload it hands to a caller (`copy_payload` in `temporal_reads.py`) |
| index-freshness gate | **2,108 `visibility_checksum` calls → 658,835 KV `get_metadata`** | zero on the full-scope path (the full path checks visibility per commit); still per lookup on targeted per-id paths |
| version/audit decoding | 44,728 JSON decodes + 2,108 `StoredWrite.model_validate_json` + 28,725 model constructions | still once per version — envelope JSON decode → SHA-256 digest check → pydantic validation → audit cross-check → `_materialize` rebuild — this **is** the floor |
| Synirmos re-serialization | selection fingerprint + accounting | one canonical serialization per record; the selection digest reuses those exact bytes |

Put differently, the per-version pipeline of one read is now:

```
 KV bytes ──digest──▶ envelope JSON ──pydantic──▶ native version ──deepcopy──▶ caller
                                                        │
        commit audit table ──JSON+pydantic──▶ StoredWrite ──cross-check──▶ neutral record
                                                                          │
                                       (canonical bytes computed once and reused
                                        for accounting *and* the selection digest)
```

and **all of it repeats, identically, on every read of the same pinned
snapshot** — the decode *is* the integrity check, which is exactly why this
cannot simply be deleted.

### How close is the floor to what the hardware can do?

Measured on the same 150-chunk corpus (1,658 versions, ~10 MB LMDB, idle
machine) by `scripts/experiments/read_floor_breakdown.py`, each stage a real
call on one pinned session, median of five repeats after warm-up (pre-digest
baseline; after the digest slice below, C/E/F are 0.532 / 0.757 / 0.765 s):

| Stage | Time | What it measures |
| --- | --- | --- |
| A raw LMDB byte scan, no decoding | **0.001 s** | page-cache supply rate for all 10 MB |
| B native version discovery only (iterate, no audit) | 0.277 s | GestaltDB envelope decode + version objects + per-id grouping |
| C B + audit decode + cross-check for **every** version | 0.593 s | the neutral audit layer (#88's floor) |
| D one-pass winner maps, both kinds | 0.629 s | selection bookkeeping (~4% of scan) |
| E full `reader.read()` | 0.808 s | + `_materialize`, visibility filtering, paging, selection digest |
| F `GraphOntologyContextProvider().select()` | 0.815 s | the #88 scan path, warm |

Component costs inside C (from `scripts/experiments/read_floor_micro.py`, same
corpus): `json.loads` of one audit envelope 3.8 µs, `StoredWrite.model_validate_json`
31 µs, `_verify_version` **120 µs**, `_materialize` 27 µs per delivered record;
SHA-256 runs at ~2.5 GiB/s, so hashing 2.8 MB of audit bytes is noise.

Conclusion: the scan is nowhere near a *hardware* limit — the storage layer
supplies every byte in ~1 ms, 0.1% of the 0.8 s warm scan (the same path cold
adds first-touch pages plus the one-time per-commit audit-table fill, ≈0.05 s
on the current machine; the 1.15 s figure reported in #88 was that same path
on an earlier, loaded machine — always compare same-machine baselines). What
remains is Python CPU: native version construction (~170 µs/version) and the
audit layer (~190 µs/version), of which the single largest owned component was
`_verify_version`. The floor is the *integrity protocol*, not the disk.

### Shipped: digest cross-check instead of the entity rebuild

Every publication audit now carries `entity_digest`, the SHA-256 of the
canonical entity projection computed once at write time. With it present,
`_verify_version` hashes the stored projection and compares digests instead of
rebuilding the expected entity and canonicalizing both sides; retraction is
the digest of the null projection. Pre-digest audits (older stores) take the
old rebuild path, so existing history keeps identical evidence. The write-side
current-projection check (`_Admission.destination`) uses the same comparison,
with tombstoned nodes keeping the rebuild path.

Tamper evidence is unchanged: a forged native projection fails because its
hash no longer matches the authorized digest; a forged audit payload — even
one carrying a *correct digest for the forged content* — fails because the
digest no longer matches what the store actually recorded. Both cases are
covered in `tests/test_audit_digest.py`, and
`tests/test_one_pass_reads.py` now pins that a full-scope read canonicalizes
each stored projection exactly once.

The field is derived from the write and excluded from `semantic_json`, so it
can never split or merge a logical identity. **Version note:** stored audit
envelopes gained a field; `StoredWrite` forbids extra keys, so older Synirmos
readers fail closed on stores published by this version (they are not
silently mis-read), and this version reads older stores through the rebuild
fallback. No destructive conversion of existing stores.

Measured effect on the same machine, same corpus, minutes apart
(`752b1ad` vs this slice): cold whole-graph scan 0.811 → **0.755 s**, retrieve
×10 8.55 → **7.99 s**, point reason ×10 8.30 → **7.71 s**; warm attribution
moves from audit decode+verify 0.318 → **0.255 s** and warm scan 0.809 →
**0.765 s**. The owned gain is the ~40–50 ms per scan that the rebuild and its
second canonicalization cost — real, but only ~6%: constant-factor work of
this kind cannot cross the 0.27 s native-decode floor, and against a loaded
earlier machine's 1.15 s the same code reads 0.755 s today mostly because the
baseline moved. The lever that changes *per-query* cost at scale stays
candidate scoping (#84), and the largest remaining constant-factor slices are
upstream (#89).

### Why the decode memo was rejected (re-scoping #89)

The earlier #89 proposal was an in-memory session-local memo keyed by
`version_id`. It is explicitly dropped:

- A hit is only as trustworthy as a re-check of the stored envelope bytes (one
  KV read + SHA-256 digest) — which is already most of the per-version floor.
  The memo would remove only the JSON parse and pydantic validation while
  retaining unbounded per-session memory.
- Backing the same memo with an embedded KV store is circular: the backing
  store *is* the KV bytes being re-checked.
- The scalability policy is to remove recomputed constants, not cache them.
  The full-scope path now contains none: every decoded version is
  cross-checked against independently stored commitments exactly once.

#89 now tracks what actually remains, mostly upstream in GestaltDB: (a) a
visibility-checksum memo inside `ensure_temporal_indexes` — markers for
commits ≤ a pinned horizon are immutable, yet each targeted per-id lookup
re-digests 1..horizon (this dominates per-id paths such as
`_reasoning_version` used by reasoning and indexed retrieval); and (b) a
defensive-copy audit — GestaltDB deep-copies every payload into callers that
immediately re-project into immutable neutral models.

### Options, ranked by measured headroom

Warm scan = 0.815 s over 1,658 versions. Each option's slice of that is now
measured, so the ranking is by evidence, not guess:

1. **~~Digest cross-check instead of entity rebuild in `_verify_version`~~
   (shipped, see above).** Removed ~40 ms/scan (~6%); the projected larger
   win assumed `_verify_version`'s full 120 µs/version was rebuild-related,
   but only ~45 µs is — the rest is `native()` and property work that the
   comparison still needs, plus per-version decode overhead. A no-copy
   raw-bytes accessor upstream (#89) would remove the last canonicalization.
2. **Upstream: checksum memo + defensive-copy audit — filed as
   [gestaltdb#621][g621] and [gestaltdb#622][g622], tracked for integration
   by #89.** The native discovery slice (B = 0.277 s ≈ 170 µs/version, copy
   included) is GestaltDB's cost and is now the largest single slice of the
   scan; the checksum memo additionally dominates targeted per-id paths
   (reasoning's cited-version verification, indexed retrieval). Any change
   must keep "a caller can never corrupt store-owned objects" and the tamper
   tests true — both upstream issues carry that as explicit acceptance.
3. **Single-validation materialization** (ours; ~0.05 s). `StoredWrite` already
   validates the inner write; `_materialize` and paging re-validate parts of
   it. Passing the typed, already-validated object through is bounded and
   safe, but small.
4. **Stop full-corpus reads for ranking.** The reference retriever reads the
   entire authorized corpus to rank candidates — every call pays the scan
   again (13.1 s for 10 calls, ≈1.3 s each). Scoped query pushdown
   (`entity_ids`/`predicate_ids`/text filters already in the contract) and the
   polarity-aware hybrid sidecar (#84, LanceDB BM25/vectors) shrink the ranked
   candidate set *before* authentication, so only admitted candidates pay the
   per-version pipeline. This is the only option that changes asymptotics for
   large stores; options 1–3 lower the constant.
5. **Multiprocessing scan partitioning** — only if the #71 SLO matrix demands
   it; added complexity buys ~cores× on a CPU-bound pass with no I/O contention.

Sub-second at 1,208 records *cold* (currently 1.15 s) is within reach of
option 1 alone (~0.2 s) plus the cold-start fill; sub-second *per query* over
repeated calls needs option 4. The workload/SLO matrix that turns these into
certified numbers remains #71.

## Reproducing

```bash
uv run python scripts/benchmark_reads.py            # rebuild + measured reads, ~3 min
uv run python scripts/benchmark_reads.py | tee bench-reads.json   # JSON goes to stdout
uv run python scripts/experiments/read_floor_breakdown.py         # stage attribution vs the LMDB floor, ~2 min
uv run python scripts/experiments/read_floor_micro.py             # audit component costs (needs the corpus above)
uv run python scripts/experiments/verify_cost_split.py            # entity()/native()/canonicalization split
uv run python scripts/experiments/version_prop_cost.py            # native version property access cost
```

Exit code is non-zero if reuse breaks or a gate is violated (warm
`select_pinned` ×20 ≤ 0.1 s; zero warm exact-release re-reads; scan < 3 s;
`retrieve` ×10 < 30 s). Profiled scan for the table above: run one
`GraphOntologyContextProvider().select(reader=...)` under `cProfile` on the
same corpus. Test entry points: `tests/test_read_reuse.py` (memo locality,
wrong-release fail-closed, cache counters), `tests/test_one_pass_reads.py`
(full-scan≡targeted equality, one-pass native iteration guard,
retraction/correction winners, continuation round-trip),
`tests/test_context_paging.py` (byte-exact accounting decomposition),
`tests/test_read_sessions.py`.

[#71]: https://github.com/mylonasc/synirmos/issues/71
[#88]: https://github.com/mylonasc/synirmos/issues/88
[#89]: https://github.com/mylonasc/synirmos/issues/89
[g621]: https://github.com/mylonasc/gestaltdb/issues/621
[g622]: https://github.com/mylonasc/gestaltdb/issues/622
