# Read-path performance: what was fixed, what remains

Written 2026-12-21, after slice T4/#88 (session read reuse) and while [#89]
remains open. This document explains, in mechanism-level detail:

1. what made whole-corpus authenticated reads quadratic (> 10 s on a ~150-chunk
   store), and what removed that behavior;
2. what still costs ~2 s per whole-scope read and ~2 s per `retrieve()` on the
   same store, and which concrete options remain for sub-second behavior.

It is not the formal scale review — that is
[GestaltDB capabilities/measurements](GESTALTDB_SCALE_REVIEW.md) plus the
deferred workload/SLO matrix in [#71] — and no number here is a capacity claim.
Every number below is reproducible with `scripts/benchmark_reads.py`
(section "Reproducing"). Issues: [#88] (measured, kept open pending review),
[#89] (remaining decode floor).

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
   │  winner selection per logical ID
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

## The remaining problem (#89): the per-read decode floor

The scan is linear now, but each whole-scope read still pays ~1.7 ms per
delivered record, and — because reference `retrieve()` deliberately reads the
*full authorized corpus* for ranking — every `retrieve()` call pays the whole
scan again (20.2 s for 10 calls). A fresh cProfile of one scan (7.08 s under
the profiler vs 2.07 s native; cProfile overstates Python-heavy frames, so
read the shape, not the split) shows where the time actually goes:

| Cost | Per scan (profiled) | Where |
| --- | --- | --- |
| defensive payload copies | 18,106 `copy_payload` calls → **1,570,850 recursive `deepcopy` calls**, 1.92 s cum | GestaltDB `TemporalReader.copy_payload` (`temporal_reads.py`) deep-copies every node/edge payload it hands to a caller so callers can never mutate the store's decoded objects |
| index-freshness gate | **2,108 `visibility_checksum` calls → 658,835 KV `get_metadata`** (≈ one per commit per lookup), 1.21 s cum | `_iter_versions_by_logical_id` calls `ensure_temporal_indexes` per logical-ID history lookup, which re-digests the visibility markers of commits 1..horizon on every call |
| version/audit decoding | 44,728 JSON decodes + 2,108 `StoredWrite.model_validate_json` + 28,725 model constructions | every iterated version: envelope JSON decode → SHA-256 digest check → pydantic validation → audit cross-check → `_materialize` rebuilds the neutral record (again validated) |
| Synirmos re-serialization | `_fit_groups` 0.135 s tot + selection fingerprint + `payload_bytes` | `page_records` fingerprints the whole selection (`model_dump` of every record) for the continuation token; payload accounting now costs exactly one serialization per record |

Put differently, the per-version pipeline of one read is:

```
 KV bytes ──digest──▶ envelope JSON ──pydantic──▶ native version ──deepcopy──▶ caller
                                                        │
        commit audit table ──JSON+pydantic──▶ StoredWrite ──cross-check──▶ neutral record
                                                                          │
                                               selection fingerprint ◀────┘ (model_dump, twice)
```

and **all of it repeats, identically, on every read of the same pinned
snapshot** — the decode *is* the integrity check, which is exactly why this
cannot simply be deleted.

### Why a fix is a trust problem, not just caching

Memoizing validated models keyed by `version_id` is safe only if a hit still
proves the stored bytes are unchanged since validation — otherwise the memo
would bypass the very check that makes the read "authenticated". The memo must
also be pin-local (never visible to another session/pin) and bounded, and the
existing tamper tests (mutate stored bytes mid-session → next read must fail
closed) must stay green. That analysis is why #89 is its own slice.

### Options, with expected effect

1. **Session-local decode memo in `GestaltScopedReader`** keyed by
   `version_id`, same lifecycle as the audit cache: on a hit, re-check the raw
   stored envelope bytes (one KV read + digest, both already performed) before
   returning the previously validated model. Kills the JSON+pydantic column on
   repeated reads — the fix for `retrieve()` ×N and reasoning ×N, not for the
   first scan. #89's bar: repeated `retrieve()` p50 ≥ 2x faster without
   weakening any integrity test.
2. **One-pass winner materialization for full-scope reads.** The scan already
   iterates all versions once in `_discover_ids`; the per-logical-ID history
   lookups that follow re-enter native code and re-trigger the
   `visibility_checksum` gate per ID. Bucketing versions by logical ID during
   the initial commit pass and selecting winners from that pass removes the
   658k KV gets and much of the 18k payload copies for the scan case.
   Target: the 2.07 s floor itself, plausibly into sub-second for this corpus.
3. **Upstream (GestaltDB) caching of the visibility checksum.** Markers for
   commits ≤ a pinned horizon are immutable; re-digesting 1..horizon per
   lookup is recomputing a constant. A `(store, indexed)`-keyed memo in
   `ensure_temporal_indexes` would be the small native fix; option 2 avoids
   needing it on the scan path.
4. **Cheaper continuation fingerprints.** The selection fingerprint currently
   serializes every delivered record. Per-group cached digests (or hashing the
   already-computed per-record canonical bytes) keep continuation integrity at
   a fraction of the cost.
5. **Defensive-copy audit.** The 1.57M deepcopy calls are GestaltDB protecting
   its decoded objects. Where Synirmos immediately re-projects into neutral
   immutable models, that copy is wasted; evaluating a documented no-copy
   native accessor (or copy-on-write payloads) is upstream-adjacent work. Any
   change here must keep "a caller can never corrupt store-owned objects" true.
6. **Stop full-corpus reads for ranking.** The reference retriever reads the
   entire authorized corpus to rank candidates. Scoped query pushdown
   (`entity_ids`/`predicate_ids`/text filters already in the contract) and the
   polarity-aware hybrid sidecar (#84, LanceDB BM25/vectors) shrink the ranked
   candidate set *before* authentication, so only admitted candidates pay the
   per-version pipeline. This is the lever that changes asymptotics for large
   stores; options 1–5 lower the constant.

Sub-second at 1,208 records needs the scan floor (option 2, plus 3/5 upstream
or 4 for constants); sub-second *per query* over repeated calls needs the
decode memo (1) and/or candidate scoping (6). The workload/SLO matrix that
turns these into certified numbers remains #71.

## Reproducing

```bash
uv run python scripts/benchmark_reads.py            # rebuild + measured reads, ~3 min
uv run python scripts/benchmark_reads.py | tee bench-reads.json   # JSON goes to stdout
```

Exit code is non-zero if reuse breaks or a gate is violated (warm
`select_pinned` ×20 ≤ 0.1 s; zero warm exact-release re-reads; scan < 3 s;
`retrieve` ×10 < 30 s). Profiled scan for the table above: run one
`GraphOntologyContextProvider().select(reader=...)` under `cProfile` on the
same corpus. Test entry points: `tests/test_read_reuse.py` (memo locality,
wrong-release fail-closed, cache counters),
`tests/test_context_paging.py` (byte-exact accounting decomposition),
`tests/test_read_sessions.py`.

[#71]: https://github.com/mylonasc/synirmos/issues/71
[#88]: https://github.com/mylonasc/synirmos/issues/88
[#89]: https://github.com/mylonasc/synirmos/issues/89
