# Read costs: choosing a query path

For an occasional question on a small graph use `retrieve`. It scans the permitted corpus even with a warm ontology. For repeated queries, [build a scoped generation](SEARCH_PATHS.md) and use `retrieve_indexed` to load selected records. Reuse a session only within its pin and grant. `prepare_horizon_filter()` trades a verification scan for less work on repeated historical reads.

**Reference path, GestaltDB 0.18.1, Python 3.11.14, LMDB.** At 150 chunks, 1,208 records and 304 commits: 0.754 s full scan, 9.6 ms cold pinned policy, zero warm exact-release reads. Median of ten: 0.7968 s retrieval, 0.7757 s point reasoning. Peak RSS 158,960 KiB. These are fixture observations without the optional horizon filter, not service targets. [Reproduce the measurements](#reproducing).

The experiments below explain the costs. Earlier runs used different commit counts and machine loads; compare within each experiment.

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
| `ReadView` | The frozen bounded view for a session: pinned snapshot (`SnapshotPin`) and `ReadLimits`. Reads that ask for a different view or exceed bounds fail explicitly rather than falling back. |
| dependency-closed group | An indivisible paging unit: an entity alone, a relationship plus both endpoint entities, or an evidence record. Output is truncated only between groups, so a delivered relationship never dangles an undelivered endpoint. |
| canonical JSON / fingerprint | `json.dumps` with sorted keys and tight separators, hashed (SHA-256) or byte-counted. Deterministic across runs, so fingerprints and byte totals are stable. |
| usage accounting | Every result carries exact `results` and `output_bytes` (the canonical-JSON size of the delivered payload) checked against `ReadLimits`. `output_bytes` is not an approximation: a limit breach must stop the read *before* over-delivery. |
| continuation token | The fingerprint of the whole dependency-closed selection plus an offset: `sha256(selection):k`. Page 2 re-verifies it is reading the same selection it started. |
| session-local memo | A per-pin cache that dies with the read session (audit-table cache, ontology-policy memo). Reuse never crosses a scope, a pin or a session, so it cannot serve data from a different snapshot. |

## Architecture at a glance

```
 KnowledgeBase (`read_view` / `retrieve` / `reasoning`)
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

`scripts/benchmark_reads.py` rebuilds the shape in the original benchmark (deterministic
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

Reported shape: a ~150-chunk LMDB store, one pinned session, a whole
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
gates, not SLOs.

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
| C B + audit decode + cross-check for **every** version | 0.593 s | the neutral audit layer |
| D one-pass winner maps, both kinds | 0.629 s | selection bookkeeping (~4% of scan) |
| E full `reader.read()` | 0.808 s | + `_materialize`, visibility filtering, paging, selection digest |
| F `GraphOntologyContextProvider().select()` | 0.815 s | the reference scan path, warm |

Component costs inside C (from `scripts/experiments/read_floor_micro.py`, same
corpus): `json.loads` of one audit envelope 3.8 µs, `StoredWrite.model_validate_json`
31 µs, `_verify_version` **120 µs**, `_materialize` 27 µs per delivered record;
SHA-256 runs at ~2.5 GiB/s, so hashing 2.8 MB of audit bytes is noise.

Conclusion: the scan is nowhere near a *hardware* limit — the storage layer
supplies every byte in ~1 ms, 0.1% of the 0.8 s warm scan (the same path cold
adds first-touch pages plus the one-time per-commit audit-table fill, ≈0.05 s
on the current machine; the 1.15 s figure in the original benchmark was that same path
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
candidate scoping, and the largest remaining constant-factor slices are
upstream.

### Why the decode memo was rejected

The alternative was an in-memory session-local memo keyed by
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

## Ingestion history probe (#250)

`scripts/experiments/ingest_history_probe.py` times one File observation against
a temporary LMDB workspace. The cases vary whether the File already exists and
whether history contains one wide commit or many unrelated commits. Seed time is
excluded. Each case reports unprofiled wall-clock samples and work counts from a
separate profiled run. `_get_commit_cached` counts validation/lookup entries,
including cache hits; it is not a count of distinct commits or disk reads.

### Measured comparison

Median milliseconds across seven fresh stores per case, on the same CPython
3.11.14 / LMDB environment. Synirmos baseline is `bfe23891`; the PR #251
implementation is `7ba1df6`. GestaltDB 0.18.2 is the latest published release
at measurement time; 0.18.3 below is **unreleased** `main` (`3f93950`).

| Synirmos | GestaltDB | Narrow update | Wide new | Wide update | Deep new | Deep update |
|---|---|---:|---:|---:|---:|---:|
| Baseline | 0.18.1 | 14.17 | 32.29 | 151.78 | 14.17 | 44.08 |
| Baseline | 0.18.2 | 13.03 | 19.21 | 98.32 | 13.97 | 36.07 |
| Baseline | `3f93950` | 12.86 | 19.14 | 96.68 | 14.11 | 35.56 |
| PR #251 | 0.18.1 | 11.64 | 31.78 | 95.20 | 14.27 | 30.25 |
| PR #251 | 0.18.2 | 10.81 | 18.98 | 65.38 | 14.03 | 26.23 |
| PR #251 | `3f93950` | 10.65 | 18.98 | 64.90 | 13.84 | 26.19 |

- **Wide update** (128-File seed): the GestaltDB release alone saves 35%; PR
  #251 on 0.18.2 saves another 34%, relative to the baseline on 0.18.2. Together
  they cut latency by 57%. Payload copies go from 2,850 to 528 to 12, and
  decodes go from 1,815 to 1,815 to 1,299.
- **Deep update** (32 unrelated two-File commits between fixed one-File seed
  commits): on 0.18.2, PR #251 brings native view opens from 2 to 1 and commit
  checks from 119 to 84. The remaining history cost is visible: 26.23 ms versus
  10.81 ms with no intervening commits. `3f93950` does not materially change these
  cases. The deep new-ID control still decodes 176 versions without opening a
  view; retry-ID admission is a separate bottleneck.

These are single-observation measurements, not repository throughput or ABox
hydration SLO results. No dependency pin was changed.

### Run the probe

Run the probe with the locked dependencies using
`uv run --locked python scripts/experiments/ingest_history_probe.py --repeats 7`.
To change only GestaltDB, install its wheel into a temporary overlay, keeping
all other dependencies and the project lock unchanged:

```bash
uv sync --locked
overlay=$(mktemp -d)
uv pip install --no-deps --target "$overlay" 'gestaltdb==0.18.2'
PYTHONPATH="$overlay:$PWD/src" .venv/bin/python scripts/experiments/ingest_history_probe.py --repeats 7
```

Repeat with a new overlay for each GestaltDB version. To compare Synirmos
revisions, replace `$PWD/src` in `PYTHONPATH` with the `src` directory of the
revision under test; keep the interpreter, overlay and benchmark script fixed.
For the unpublished GestaltDB build, install
`gestaltdb @ git+https://github.com/mylonasc/gestaltdb.git@3f9395033d2fbd1b6bbb3ecb737dbf5977bcbe43`
instead of the PyPI wheel spec.

### Installed GestaltDB 0.18.3 rebaseline (#250)

The previous comparison predates the final 0.18.3 release. The new lockfile
installs the published PyPI wheel. Write admission uses its validated
metadata-only accessor. The experimental LMDB writer catalog stays off by
default; set `GESTALTDB_EXPERIMENTAL_TEMPORAL_CATALOG=1` before opening the
workspace to compare it.

Five unprofiled samples per one-File case (CPython 3.11.14, LMDB); work counts
come from separate profiled runs. The 0.18.1 column uses Synirmos `97c2b30`
with #251 already merged; the two 0.18.3 columns also include the write-admission
accessor change. Parentheses show envelope decodes.

| Case | 0.18.1 ms (decodes) | 0.18.3 default ms (decodes) | 0.18.3 opt-in ms (decodes) | 0.18.3 view / strict-miss slots |
|---|---:|---:|---:|---:|
| Narrow update | 12.10 (38) | 11.01 (27) | 9.81 (26) | 2 / 2 |
| Wide new | 32.90 (267) | 21.15 (267) | 20.03 (267) | 0 / 1 |
| Wide update | 97.64 (1,299) | 48.29 (783) | 45.16 (783) | 1 / 1 |
| Deep new | 14.73 (176) | 14.85 (176) | 6.47 (12) | 0 / 34 |
| Deep update | 30.86 (358) | 26.35 (347) | 18.09 (186) | 34 / 34 |

New Files open no support view; overlapping Files open one. On the wide update,
payload copies fell from 1,818 to 12. The optional catalog removes many repeated
decodes in the deep case, not the canonical slot visits. Full-commit path calls
are not a proxy for those visits on 0.18.3.

```bash
GESTALTDB_EXPERIMENTAL_TEMPORAL_CATALOG=0 uv run --locked python scripts/experiments/ingest_history_probe.py --repeats 5
GESTALTDB_EXPERIMENTAL_TEMPORAL_CATALOG=1 uv run --locked python scripts/experiments/ingest_history_probe.py --repeats 5
```

The paired 120-file repository replay used the same published wheel in both
arms, a fresh LMDB workspace per arm, and matching explorer source (`223db0d`
with Synirmos `97c2b30` and the metadata-only admission accessor). The fixture
was the Synirmos checkout at `bfe23891`, with Git history ingestion disabled.

| Instrumented stage | Catalog off | Catalog on |
|---|---:|---:|
| Total build | 107.76 s | 70.56 s |
| Temporal view setup | 17.25 s | 17.50 s |
| Retry-ID checks | 42.81 s | 3.00 s |
| Destination histories | 9.27 s | 13.41 s |
| Commit metadata | 20.02 s | 23.64 s |
| Native envelope decodes | 1,411,104 | 717,678 |

Stages overlap; do not add them. Graph counts and summary, index readiness,
gaps, and captured blobs matched. This is one instrumented pair, not a release
throughput guarantee. The catalog reduces decode work, but retry misses still
verify the history prefix. Metadata validation and view setup remain material
costs; this replay does not establish an ABox hydration improvement.

### GestaltDB 0.18.4 batch history and snapshot reads (#250, #248, #231)

Synirmos `0.7.3` requires `gestaltdb>=0.18.4,<0.19` and adopts its transaction-
and snapshot-scoped batch logical-history APIs (`iter_node_versions_batch`,
`iter_edge_versions_batch`) across write admission (`_Admission.prefetch_destinations`
in `gestaltdb_writes.py`), targeted reads (`GestaltScopedReader._node_winners_batch`
and `_edge_winners_batch` in `readers.py`), and range-read evidence loading
(`range_reads.py`). Pinned LMDB snapshots also pick up GestaltDB `0.18.4`'s
targeted single-version decoding (`SnapshotDescriptorCache`), MVCC sequence-verified
view-prefix reuse, and faster detached payload cloning.

Ingestion history probe (`scripts/experiments/ingest_history_probe.py --repeats 5`,
CPython 3.11.14, LMDB; parentheses show native version decodes):

| Case | 0.18.3 default ms (decodes) | 0.18.4 default ms (decodes) | 0.18.3 opt-in ms (decodes) | 0.18.4 opt-in ms (decodes) |
|---|---:|---:|---:|---:|
| Narrow update | 11.01 (27) | 9.83 (22) | 9.81 (26) | 10.01 (21) |
| Wide new | 21.15 (267) | 19.20 (267) | 20.03 (267) | 18.21 (267) |
| Wide update | 48.29 (783) | 36.70 (526) | 45.16 (783) | 36.58 (526) |
| Deep new | 14.85 (176) | 14.52 (176) | 6.47 (12) | 6.37 (12) |
| Deep update | 26.35 (347) | 18.52 (182) | 18.09 (186) | 10.15 (21) |

Botanical ABox hydration probe (`abox_hydration_probe.py --repeats 7`, same environment):

| Specimens | Search | 0.18.3 → 0.18.4 (ms) | Native payload copies | Version decodes |
|---:|---|---:|---:|---:|
| 100 | ABox only | 87.13 → 84.25 | 110 → 34 | 613 → 280 |
| 100 | Unified | 102.90 → 97.95 | 110 → 34 | 817 → 280 |
| 1,000 | ABox only | 176.19 → 105.67 (-40.0%) | 118 → 4 | 2,026 → 318 |
| 1,000 | Unified | 186.97 → 120.96 (-35.3%) | 118 → 4 | 2,230 → 318 |

### GestaltDB 0.18.5 assertion-only horizon view opens (#250, #231, #248)

Synirmos `0.7.4` requires `gestaltdb>=0.18.5,<0.19`, which skips full-commit
decoding of verified assertion-only horizon commits in `open_temporal_view()`
on unchanged verifiable MVCC snapshots (`mylonasc/gestaltdb#630`).

- **Botanical ABox hydration (`abox_hydration_probe.py --repeats 7`, CPython 3.11.14, LMDB):**
  - `100 specimens`: `open_temporal_view` `19.10 → 0.16 ms`; decodes `280 → 110` (exact 1:1 with hydrated audits); `copy_payload` `34 → 0`.
  - `1,000 specimens`: `open_temporal_view` `18.97 → 0.23 ms` (82× faster); decodes `318 → 118` (exact 1:1 with hydrated audits); `copy_payload` `4 → 0`; `search_graph` `105.69 ms`, `search_context` `120.96 → 114.35 ms`.
- **Ingestion history probe (`ingest_history_probe.py --repeats 5`, same environment):**
  - `wide-update`: default `36.70 ms` (`526` decodes) → **`29.83 ms` (`270` decodes, -18.7%)**; opt-in catalog `36.58 ms` (`526` decodes) → **`30.92 ms` (`270` decodes)**.
  - `narrow-update` / `deep-update` (opt-in catalog): `21 → 18` decodes (`9.58 ms` / `10.37 ms`).

### GestaltDB 0.18.6 LMDB retry admission (#250)

[GestaltDB 0.18.6](https://github.com/mylonasc/gestaltdb/releases/tag/v0.18.6)
skips repeated history scans for new version IDs when it can verify that the
LMDB version index covers the requested history. No store migration or catalog
opt-in is needed. This write optimization does not apply to PyRex writes.

Same Synirmos source, CPython 3.11.14, fresh LMDB seeds, five unprofiled trials
per case from `ingest_history_probe.py`; counters from separate profiled runs:

| One-File case | Median ms, 0.18.5 → 0.18.6 | Strict miss commit visits | Version decodes |
|---|---:|---:|---:|
| Narrow update | 9.50 → 10.05 | 2 → 0 | 19 → 19 |
| Wide new | 17.64 → 17.39 | 1 → 0 | 267 → 267 |
| Wide update | 27.93 → 28.77 | 1 → 0 | 270 → 270 |
| Deep new | 14.11 → 5.85 | 34 → 0 | 176 → 12 |
| Deep update | 17.10 → 10.03 | 34 → 0 | 179 → 19 |

The fix removes the repeated retry miss visits, not every history read. Wide
seeds still incur other decoding costs, and their timings barely changed.

The [paired Explorer replay](https://github.com/mylonasc/synirmos/blob/d663dee03ccfe5c5a551a792df0a8cd7eec73be8/apps/repo_graph_explorer/README.md#compare-gestaltdb-releases-on-the-same-checkout)
held Synirmos and the `langchain-ollie` commit fixed. On three fresh LMDB builds
per wheel, median total time moved from 99.71 s to 87.70 s (−12.0%), with 20 Git
commits, the hybrid index, and matching counts, parser gaps, and captured bytes.
In separate profiles, retry-ID lookup fell from 82.58 s to 0.14 s (6,903 → 0
strict history visits). Destination-history loading and audits rose from 13.10 s
to 69.59 s; support merging still took 37.59 s. These are cumulative profile
times, not additional wall times. The remaining admission work is tracked in
[#248](https://github.com/mylonasc/synirmos/issues/248).

### Destination-history floor on GestaltDB 0.18.6 (#248)

```bash
GESTALTDB_EXPERIMENTAL_TEMPORAL_CATALOG=0 uv run --locked python \
  -m scripts.experiments.write_admission_probe --repeats 7
```

The probe times one real Synirmos writer batch on a fresh LMDB fixture per
trial. It excludes source parsing, provenance support merging, and indexing.
Unprofiled medians (CPython 3.11.14); native version decodes and audit calls
are from separate profiles:

| Batch under test | Prior commits × records | Median ms | Native version decodes | Audits / commit metadata reads |
|---|---:|---:|---:|---:|
| One existing destination | 1 × 1 | 3.43 | 3 | 1 / 1 |
| One new destination | 1 × 32 | 4.34 | 34 | 0 / 0 |
| One new destination | 1 × 512 | 22.70 | 514 | 0 / 0 |
| One existing destination | 1 × 512 | 25.04 | 514 | 1 / 1 |
| One destination with 16 retained versions | 16 × 1 | 6.60 | 18 | 16 / 16 |
| Four new edges, two shared endpoints | 1 × 512 | 27.70 | 520 | 2 / 1 |
| Four new edges, eight distinct endpoints | 1 × 512 | 29.11 | 520 | 8 / 1 |

All cases had zero strict retry-miss visits. For the wide new destination,
the native writer's horizon resolution accounted for 52.64 of 52.79 profiled
ms in destination prefetch. The endpoint cases loaded one commit's audit
metadata in both shapes; more distinct endpoints increased audit calls, not
the decode count. A separate catalog-on trial preserved the decode and audit
counts, so it did not remove this floor. The writer-transaction cost is tracked
in [GestaltDB #641](https://github.com/mylonasc/gestaltdb/issues/641); the probe
does not justify dropping Synirmos audit or current-projection checks. Deep
histories have a separate per-version audit cost even when the latest commit is
narrow.

## Botanical ABox hydration (#231)

```bash
uv run --locked --extra rag python -m scripts.experiments.abox_hydration_probe --specimens 1000 --repeats 7
```

The probe reuses the offline L0 botanical fixture (50 specimens per commit,
with a `DEVELOPS_FROM` chain inside each commit). It builds the TBox and ABox
indexes once, warms each search, then reports unprofiled medians and separate
profiled work counts. `search_graph` exercises the ABox path alone;
`search_context` adds index status and TBox search. Use `--specimens 100` for a
quicker iteration. These are fixture measurements, not the full Plant Ontology
and 100k-record SLO workload.

`search_context` checks visibility of the latest commit before searching. That
check now uses GestaltDB's validated metadata accessor, rather than copying
every version from the commit and discarding it. This changes neither the
status check's validation nor pinned hydration. It does not avoid cold commit
decoding or the copies of versions actually delivered by native history reads
([GestaltDB #622](https://github.com/mylonasc/gestaltdb/issues/622)).

Paired results against `4230d14` with the published GestaltDB 0.18.3 wheel,
LMDB, and seven warm samples per search (unprofiled median milliseconds):

| Specimens | Search | Before → after (ms) | Native payload copies | Version decodes |
|---:|---|---:|---:|---:|
| 100 | ABox only | 93.44 → 87.13 | 314 → 110 | 613 → 613 |
| 100 | Unified | 114.44 → 102.90 | 518 → 110 | 817 → 817 |
| 1,000 | ABox only | 172.23 → 176.19 | 322 → 118 | 2,026 → 2,026 |
| 1,000 | Unified | 192.30 → 186.97 | 526 → 118 | 2,230 → 2,230 |

Returned entity and relationship counts were unchanged. The copy reduction is
repeatable work removed, not evidence of a consistent latency improvement at
1,000 specimens. The remaining decode and targeted winner selection work still
merits profiling; this slice does not meet the 100k-record SLO.

## Bounded same-pin ABox indexing (#255)

`GraphHybridIndexer` previously demanded a single `COMPLETE` `ContextResult`,
causing `kb.sync_index()` to fail closed once entities + relationships +
evidence exceeded `LOCAL_RETRIEVAL_READ_LIMITS.max_results` (100,000).
`GestaltScopedReader.read()` now retains the prepared dependency-closed paging
state (`PreparedPages`) across continuations of an active paginated read on the
same immutable MVCC snapshot (cleared on the final page, on a new read, or on
close), so bounded multi-page reads perform one pinned discovery pass rather
than rediscovering per page. `GraphHybridIndexer` follows standard
`KnowledgeReader.read()` continuations, deduplicates repeated endpoints and
evidence with version-parity checks, computes a streaming SHA-256 projection
fingerprint, and keeps fail-closed guards on gaps, loops, or over-limit
dependency groups. `run_incremental_sync()` uses `prepare_items()` so raw graph
and evidence records are released before LanceDB build. Removing a quadratic
`set(by_id)` rebuild inside `with_visible_evidence()` also removed the dominant
Python overhead on large graphs.

Verification against the saved 100k-domain-record botanical graph (50,100
entities, 49,900 relationships, 100 passages + evidence, full Plant Ontology,
published GestaltDB `0.18.3`, default `LOCAL_RETRIEVAL_READ_LIMITS`,
`HashEmbeddings(dimension=64)`, exact vector search):

| Metric | Value |
| --- | ---: |
| Total `sync_local_index` wall time | 106.28 s |
| `run_incremental_sync` prepare / diff / build | 90.97 s / 0.64 s / 3.85 s |
| LanceDB build (write + FTS + verify) | 1.81 s |
| Indexed rows / embed calls | 100,000 / 391 |
| Sealed index size on disk | 122,962,348 bytes (117.3 MiB) |
| Process peak RSS (includes 2.9 GiB LMDB mmap) | 3,893.1 MiB |
| Post-build hybrid query (`top_k=5`, `hops=1`) | `complete` (31 entities, 18 relations, 5 passages, 54 citations) |

Small-cap parity, single-pass discovery, fail-closed guards, crash recovery, and
incremental delta sync are covered by `tests/test_graph_hybrid.py`,
`tests/test_one_pass_reads.py`, and `tests/test_incremental_index_sync.py`.
Warm 100k query latency remains tracked separately under #231.

## Targeted hydration locality at 100k records (#231)

First 100k-domain-record botanical warm-search measurements (50,100 entities,
49,900 relationships, 100 passages + evidence across 101 ~2,004-version commits,
full Plant Ontology, published GestaltDB `0.18.3`, `HashEmbeddings(dimension=64)`,
1-hop hybrid query `"floral meristem specimen 10 develops from inflorescence meristem"`):

- Warm TBox `search_ontology`: **11.62 ms** median; warm LanceDB 100k ANN
  hybrid entity search: **23.65 ms** median.
- Unprofiled 100k ABox hydration was previously dominated by commit-cache
  thrashing inside `GestaltScopedReader.read()`: entities, relationships, and
  evidence were resolved in three separate passes over sorted IDs, cycling
  through > 8 commits per pass against GestaltDB's 64 MiB `commit_cache` (~8
  commits of 2,004 versions each) and re-decoding the same commits up to 3×.
- Grouping targeted (`direction="any"`) lookups so each relationship resolves
  its evidence and endpoints (and each entity resolves its evidence) while its
  commit is MRU in GestaltDB's bounded cache — and routing `_audit_intents()`
  through `get_temporal_commit_metadata()` — reduces 100k exact-index hydration
  on the same saved workspace (5 warm samples, uninstrumented median):

| Metric (100k saved graph, exact index) | Baseline (`4230d14`) | Commit-local hydration |
| --- | ---: | ---: |
| Total warm pinned search median | 3,942.06 ms | 2,827.79 ms (-28.3%) |
| Hydration median | 3,299.93 ms | 2,151.70 ms (-34.8%) |
| Cold commit decodes during hydration (14 unique commits) | 29 (58,116 version decodes) | 19 (38,076 version decodes) |

The remaining ~2.1–2.8 s gap to the `< 50 ms` p50 target lives upstream in
GestaltDB: (1) `open_temporal_view()` re-hashes all ~202k prefix envelopes per
query (`mylonasc/gestaltdb#630`, ~0.7–1.0 s), and (2) `get_version_at()` on read
snapshots decodes all 2,004 versions of every touched commit instead of only
the targeted version (`mylonasc/gestaltdb#622` / targeted read decode).

## GestaltDB 0.18.7 MVCC descriptor reuse and write-propagated verification (#250)

Published `gestaltdb 0.18.7` (`mylonasc/gestaltdb#642`, `#636`, `#641`, `#630`)
combined with Synirmos-side read-path reductions (direct `_verify_version`
checks without `audit.native()`/`entity()` rebuilds on digest-stamped records,
strict-JSON fast path in `canonical_json`, O(1) borrowed `MappingProxyType`
audit tables, and batched seed-channel hydration in `retrieve_local()`):

### Full 100k-domain-record botanical benchmark (#231, #254)

50,000 specimens (100,000 domain entities/relationships + 100 passages across
101 ~2,004-version commits), full 1,659-class Plant Ontology, fresh 4 GiB LMDB,
`HashEmbeddings(dimension=64)`, CPython 3.11.14, `GESTALTDB_EXPERIMENTAL_TEMPORAL_CATALOG=0`:

| Metric | `0.18.3` baseline | `0.18.5` + `0.7.4` | **`0.18.7` + this PR** |
| --- | ---: | ---: | ---: |
| 100k fresh seeding wall time (`#254`) | `1,509.2 s` (`66` rec/s) | — | **`157.32 s`** (`635.6` rec/s, **9.6×**) |
| LMDB `data.mdb` size / peak RSS | `3,091 MiB` / `3,893 MiB` | — | `2,762 MiB` / `5,768 MiB` (incl. mmap) |
| TBox / ABox `sync_index` wall time | `— / 106.28 s` | — | **`0.61 s` / `83.16 s`** |
| Warm `search_graph` p50 (`hops=1`, `30` ent / `15` rel) | `4,327 ms` exact / `2,304 ms` ANN | `1,172.92 ms` / `1,123.41 ms` | **`86.55 ms`** (**50×** vs `0.18.3`) |
| Warm `search_context` p50 (`hops=1`) | `4,455 ms` exact / `2,617 ms` ANN | `1,209.33 ms` / `1,166.90 ms` | **`107.20 ms`** (**41.6×** vs `0.18.3`) |

### Ingestion and ABox micro-probes (paired `0.18.6` vs `0.18.7` + this PR)

- `ingest_history_probe` (5 unprofiled samples, catalog off): `wide-new`
  `16.87 → 6.27 ms` (`267 → 6` decodes), `wide-update` `27.08 → 8.51 ms`
  (`270 → 15` decodes), `deep-update` `9.27 → 7.74 ms` (`19 → 15` decodes),
  `narrow-update` `9.03 → 7.68 ms` (`19 → 15` decodes).
- `write_admission_probe` (7 repeats, catalog off, `0.18.6 → 0.18.7`):
  `wide-new` `22.79 → 3.67 ms` (`514 → 2` decodes, horizon `43.74 → 0.05 ms`),
  `wide-existing` `25.07 → 3.94 ms` (`514 → 3` decodes, metadata `1.64 → 0.02 ms`),
  `shared-endpoints` `27.58 → 5.51 ms`, `distinct-endpoints` `28.93 → 6.62 ms`.
- `abox_hydration_probe` (1,000 specimens, 7 repeats): `search_graph`
  `76.33 → 49.29 ms` (`hydrate` `5 → 3` calls), `search_context` `81.92 → 56.73 ms`.

## Warm search `< 50 ms` p50 at 100k records (#231)

Following `0.7.5` (where GestaltDB accounted for only ~10–15 ms of the
`86–107 ms` 100k warm query), profiling showed the remaining latency was
dominated by LanceDB reopen/sequential query RPCs, unindexed `col_source_id`/
`col_target_id` endpoint scans, redundant GestaltDB snapshot opens, uncached
`ExtractionSchema.fingerprint` recomputation inside `expand_to_slice()`,
and repeated `Properties`/canonical-JSON serialization.

Changes:
- Bounded fail-closed sealed `LanceDBHybridIndex` handle cache (validated
  against `generation.json`, `synirmos-ready.json`, `_versions`, and `_indices`;
  evicted on `retire()` / `build()` / tamper) + ABox BTREE scalar indexes on
  `col_source_id` and `col_target_id`.
- Deadlock-free 3-level parallel LanceDB execution (`TBox || ABox` in
  `search_context`, `chunk || entity || relation` seed channels + `out || in`
  hop expansion, and `lexical || vector` legs in hybrid search).
- Single-snapshot atomic `expected_commit` verification in
  `open_candidates_pinned()`, skipping redundant `index_status()` opens in
  `search_context()`.
- Cache-safe `@cached_property` on frozen `ContractModel` fingerprints and
  `canonical_bytes` (invalidated on `model_copy(update=...)`), lazy
  `PreparedPages.base`, direct `_materialize()` from validated `StoredWrite`
  fields, loop-based `_is_strict_json()`, and O(B) incremental
  `iter_write_batches()` packing (#254).

Paired 100k botanical benchmark (50,000 specimens, 100×500-specimen commits,
full 1,659-class Plant Ontology, 4 GiB LMDB, `HashEmbeddings(dimension=64)`,
CPython 3.11.14, GestaltDB `0.18.7`, catalog off, 15 warm repeats):

| Metric | `0.18.3` baseline | `0.7.5` (`0.18.7`) | **This PR (`0.18.7`)** |
| --- | ---: | ---: | ---: |
| ABox `sync_index` (exact / ANN) | `106.28 s` / — | `83.16 s` / — | **`65.87 s` / `66.53 s`** |
| Warm `search_graph` p50 (ANN) | `2,304 ms` | — | **`47.47 ms`** (`p95 53.38 ms`) |
| Warm `search_context` p50 (ANN) | `2,617 ms` | — | **`48.84 ms`** (`p95 53.69 ms`) |
| Warm `search_graph` p50 (exact) | `4,327 ms` | `86.55 ms` | **`49.87 ms`** (`p95 56.62 ms`) |
| Warm `search_context` p50 (exact) | `4,455 ms` | `107.20 ms` | **`51.37 ms`** (`p95 52.96 ms`) |
| 1k `abox_hydration_probe` (`graph` / `context`) | `176 / 187 ms` | `49.29 / 56.73 ms` | **`33.20 / 33.20 ms`** |

## Reproducing the read benchmarks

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
