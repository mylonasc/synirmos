# GestaltDB 0.17: reuse and scale review

Reviewed 2026-11-28 against released **0.17.0**, tag commit
`8199b1d1025ae64967f8fa300f9542a324a15bd3`, not upstream `main`.
This is a capability audit and small local characterization, **not** a
production-capacity certification. Native capabilities are distinguished from
synirmos integration below; current slice status lives in
[the decoupling epic](epics/EPIC_DECOUPLING.md).

The 0.17 results below are historical, not a prescription for the current
dependency. See the [temporal reasoning epic](../EPIC_TEMPORAL_REASONING-v2.md)
for the 0.18.1 upgrade, new native capabilities, and current read-path work.

## Decision

Depend on `gestaltdb[lmdb,arrow]>=0.17,<0.18` (lock: 0.17.0). Reuse its scoped
services, transactions, history, indexes, ontology compiler, and explicitly
selected reasoning/claim adapters. Keep synirmos responsible for document
identity, authorization, extraction admissibility, approval, provenance policy,
and retrieval policy. Do not build a second generic graph or reasoning engine.

## Native capabilities and ownership

| Released capability | Reuse in synirmos | Important boundary |
| --- | --- | --- |
| `graph.nodes/edges`, narrow readers, `indexes`, `lookup`, `traversal` | Backend adapters behind small neutral ports; indexed ID selection before hydration | These are store-scope capabilities, not collection/tenant authorization |
| `graph.temporal`, `TemporalHistory`, indexed bitemporal selection, corrections/retractions | Scoped historical readers and immutable provenance | Temporal versions do not automatically update mutable current records |
| `graph.transaction()`, LMDB MVCC, `current_read_view()` | Atomic graph/history projection batches; read-session snapshot lifetime | No atomic transaction with an external JSONL journal; backend capabilities differ |
| `commit_versions`, current bulk writes, Arrow ingestion, deferred-index lifecycle | Bounded ingestion batches and explicit index-readiness barrier | Batching changes commit/knowledge granularity; native ingest does not map application evidence for us |
| `ontology.compile_ontology`, `CompiledSchemaCache`, named `gestalt-core-v1` axioms | Compile an approved release's logical subset once; cache by exact revision | Domain/range **infer types**, not closed-world proposal validation; no full OWL/SHACL |
| `reasoning.structural` / `validation` | Evaluate reuse for required fields, cardinality bounds, datatypes, exclusivity, disjointness/conflicts | Structural checks require explicit closed-class completeness; they are not full SHACL or extraction-grounding policy |
| Typed rules, scoped stratified negation/aggregates, equality, temporal closure | Opt-in capabilities only if a concrete feature needs them | Snapshot-local equality never authorizes physical canonical-entity merges; bounded fragment and combination admission rules apply |
| Pinned graph/claim extraction, batched claims, generations/sessions, explicit inferred query/sampler adapters | Preserve exact evidence IDs, source authentication and scope when enabling inference | Not transparent query rewriting, automatic ordinary-sampler integration, or free incremental maintenance |
| Sparse CSR/memmap sampler snapshots and typed adjacency | Reuse materializations for repeated eligible traversal workloads | Build/hash/filter costs, candidate buffers and long-lived snapshot storage still count |
| Optional RDF and NetworkX interchange, offline visualization | Optional application/notebook adapters as needed | No implicit remote import resolution; import support is not universal ontology semantics |

The named ontology compiler supports subclass/subproperty, named equivalence,
domain/range, inverse/symmetric/transitive properties, binary property chains,
left-side conjunction/disjunction, and scoped reflexivity. Broader reasoning
modules also exist: **do not confuse the small compiler/default Datalog fragment
with the entire release**. In particular, equality and structural cardinality
validation are present even though they are outside that compiler fragment.
The packaged short ontology guide and older testing guide underdescribe some
later additions; use the tagged implementation and construct matrix for exact
admission. Unsupported constructs must fail explicitly, not silently disappear.

No native ANN/vector-index or full-text search API was found in the released
Python surface. Float-array property round-trips are storage, not search.
Keep an `EmbeddingIndex` port: exact search is a bounded small-corpus oracle;
larger deployments need a measured ANN adapter, potentially a derived sidecar.
Co-location is a preference, not a reason to force whole-graph vector scans.
The incoming [LanceDB integration](LLM_HYBRID_RAG.md) implements a separate
derived sidecar with BM25 and exact vectors on bounded, pre-scoped corpora.
It does not establish ANN performance or change the GestaltDB findings.

## Observed costs

`scripts/characterize_gestaltdb.py` reproduces the probe shapes:

```bash
TMPDIR=/tmp/opencode uv run python scripts/characterize_gestaltdb.py > /tmp/opencode/gestaltdb-probes.json
```

Recorded initial scratch-script run: Python 3.11.14, GestaltDB 0.17.0,
LMDB 3.0.0, Linux x86-64, Intel i7-13700F; default serializer (JSON),
128 MiB LMDB map, local disposable stores, default durability settings.
Read timings are medians of five calls on the same handle (warm-dominated,
not isolated cold-cache trials); metadata counts are a subsequent warm call.
Writes are **single trials**, include Python record construction and index
maintenance, and exclude store creation/close. The checked-in script preserves
these shapes; timings will vary. Metadata counts count `get_metadata` calls and
returned bytes, not disk I/O or total KV work. RSS, tail latency, contention,
disk growth and semantic recall were not measured.

| Probe | Shape | Recorded result |
| --- | --- | --- |
| One old node lookup with only one version of that node | 16 / 64 / 256 total commits | 27 / 75 / 267 metadata gets; 0.100 / 0.121 / 0.235 ms |
| Open temporal view, no result query | Same commit counts | 69 / 261 / 1,029 gets; 0.545 / 1.157 / 16.580 ms |
| Publish 256 node versions, maintained indexes | 256 × 1 / 8 × 32 / 2 × 128 | 621.945 / 39.871 / 24.788 ms |
| Open mutable snapshot and read one node | 2,001 nodes, 2,000 edges | 12.350 ms with full provenance hash; 0.328 ms without it |
| Current adjacency | 2,000 neighbors | 0.589 ms eager list vs 0.012 ms for first 20 iterator records (different output sizes) |
| First historical edge on live store | One commit, degree 32 / 128 | 1,202 / 17,042 gets; 2.034 / 21.195 ms |
| Same first edge, already-open MVCC + temporal view | Same hubs, warmed reads | 12 / 12 gets; 0.729 / 2.527 ms; excludes opening views |

The snapshot probe disables only unrelated **mutable-state** provenance hashing
via `current_read_view(capture_provenance=False)`, then opens an authenticated
temporal view on that scope. It does not disable temporal integrity checks.
That mode is not a replacement for mutable provenance when mutable records are
also evidence. Opening and retaining a view has costs of its own.

### Why these results matter

1. **Commit count is a scale dimension.** Temporal index freshness checks compute
   a visibility checksum across commit markers; opening a temporal view also
   authenticates a prefix. A selective logical lookup can still depend on unrelated
   history. Many tiny commits make writes and repeated reads more expensive.
2. **Amortize authentication, do not bypass it.** Live-store cached commits still
   revalidate mutable envelopes/records. A verifiable snapshot permits authenticated
   decode reuse. The 0.17 cache is scope/store/decoder-bound and limited to 256
   entries and 64 MiB of serialized-size accounting, **not decoded heap or RSS**.
3. **Result limits are not work limits.** Historical edge selection materializes
   candidates before yielding. The pinned hub cost still grows with degree.
   Live reservoir sampling also scans degree. `limit=1` or fanout alone cannot
   guarantee bounded physical work, latency, or memory.
4. **Native is not automatically faster.** The release explicitly leaves native
   logical-history batching opt-in: selective native latency/RSS missed adoption
   targets. Arrow transport and Polars experiments do not establish zero-copy
   end-to-end performance or justify bypassing ordinary authenticated reads.
5. **Materialize once, reuse when justified.** Sparse sampler directories avoid
   dense node × relation offsets, but cohort selection, snapshot build/hashing,
   temporal candidates, positive membership, and materialized outputs all cost
   memory/work. Measure the complete pipeline, not only the sampling kernel.

## Synirmos integration and remaining work

| Area | Current integration | Boundary / open work |
| --- | --- | --- |
| Writes | Bounded `commit_versions` plus current projection in one LMDB transaction; idempotent replay and rollback tests | Journal/graph are separate durability boundaries; serialization caps are not physical RSS/I/O bounds |
| Indexes | Explicit writer-owned `prepare_reads()` readiness barrier and freshness checks | Scoped readers never repair indexes; native unindexed lookup may otherwise look empty |
| Reads | Owned MVCC/authenticated temporal views, exact pins, scoped evidence and reusable borrowed readers | Hard candidate/read-byte/RSS/deadline limits unsupported and refused; unknown native work is `None` |
| Documents | Frozen bounded pages, deterministic chunk/source maps and content/occurrence separation | Split lists/maps and mapping tuples materialize within page/input caps; not streaming or hard RSS guarantees |
| Ontology | Real selected native compilation with persisted exact application/schema/native bindings | Alternative domain/range constraints remain extraction-only; native entailment/equality never approves facts/physical merges |
| Retrieval | Full-context lexical reference plus opt-in indexed ranking and selective same-pin graph reads | Native authentication and sidecar filtering still do work; #71 tracks measured workload behavior |
| Visualization | Native offline viewer fed from an approved, pinned context read (JERE walkthrough) | The viewer gets materialized nodes/edges, not a database session; exports contain displayed evidence and are a disclosure decision; no unbounded or unscoped graph rendering |
| Runtime | Validated single-writer journal append state, rollback/poisoning and explicit resumable pages | Shared execution/ledger recovery remains #16 |
| Workloads | Small LMDB probes above and fixture characterization | Scoped search and cited retrieval benchmark harness, workload matrix and thresholds are deferred to #71; #17 is the functional integration gate |

Scope before ranking; native indexes are not authorization. A global top-k
followed by access filtering is neither isolation nor recall parity. Define
exact-search corpus/byte admission and an ANN transition criterion. Reuse one
bounded session, close promptly, and measure long-snapshot retention under writes.
Worker isolation is needed for hard time/RSS guarantees.

Retain application source clocks and evidence when batching: DB commit time is
not an information horizon. Enable optional inference/structural validation only
for a concrete need and compatible completeness assumptions. No SLO is claimed.

LMDB is the backend exercised here. Transactional PyRex has different snapshot
and columnar tradeoffs; LevelDB lacks unified mutable snapshots. Re-run backend
conformance and complete workload benchmarks before selecting another backend.
Do not disable durability or authentication to produce a speed claim.

## Upgrade and compatibility scope

The adapter calls `database.temporal.*`; the removed GraphDB wrappers are
not emulated. Startup capability checks inspect `TemporalEngine`. Regression
tests cover LMDB reopen, batched temporal publication, historical edge correction
at a pinned commit, and native rollback of history plus mutable projection.
Neutral writes use bounded native batches, and ontology compilation uses the
selected native subset. See [storage migration](STORAGE_PROFILES.md) and
[ontology compilation](ONTOLOGY_COMPILATION.md) for their exact contracts.

A separate disposable **0.12.1 → 0.17.0 LMDB/JSON** check reopened two current
nodes, an edge, and node/edge temporal assertions with the same database identity.
History and node-as-of worked before rebuilding; both node/edge-as-of passed after
an explicit temporal-index rebuild. This is a small characterization, not a
committed legacy fixture or universal migration guarantee. Back up valuable stores,
test a copy with its actual serializer/history, and do not assume downgrade
compatibility after new writes. Never open one directory concurrently with two
GestaltDB versions.

## Tagged evidence

- [Release/changelog](https://github.com/mylonasc/gestaltdb/blob/v0.17.0/CHANGELOG.md)
  and [performance guide](https://github.com/mylonasc/gestaltdb/blob/v0.17.0/docs/performance.rst).
- [Ontology model/compiler](https://github.com/mylonasc/gestaltdb/tree/v0.17.0/src/gestaltdb/ontology)
  and [reasoning construct matrix](https://github.com/mylonasc/gestaltdb/blob/v0.17.0/src/gestaltdb/reasoning/profiles.py).
- [Scoped services](https://github.com/mylonasc/gestaltdb/blob/v0.17.0/src/gestaltdb/graphdb.py),
  [temporal reads/cache](https://github.com/mylonasc/gestaltdb/blob/v0.17.0/src/gestaltdb/_graph/temporal_reads.py),
  [freshness checksum](https://github.com/mylonasc/gestaltdb/blob/v0.17.0/src/gestaltdb/_graph/temporal_indexes.py),
  [candidate selection](https://github.com/mylonasc/gestaltdb/blob/v0.17.0/src/gestaltdb/_graph/temporal_selection.py).
- [Structural validation](https://github.com/mylonasc/gestaltdb/blob/v0.17.0/src/gestaltdb/reasoning/structural.py),
  [equality](https://github.com/mylonasc/gestaltdb/blob/v0.17.0/src/gestaltdb/reasoning/equality.py),
  [range closure](https://github.com/mylonasc/gestaltdb/blob/v0.17.0/src/gestaltdb/reasoning/temporal_closure.py),
  [explicit reasoning adapters](https://github.com/mylonasc/gestaltdb/tree/v0.17.0/src/gestaltdb/reasoning/adapters).
