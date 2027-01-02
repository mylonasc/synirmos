# Parallel and batch ingestion

**Proposal · [Epic #270](https://github.com/mylonasc/synirmos/issues/270)**

Prepare each write once, overlap independent document work, and publish in input
order through one `KnowledgeBase` writer. Keep graph-dependent decisions at the
point where the required state is known. Use the same path for fresh and populated
stores. An empty projection cannot prove an empty history.

## Execution status and ownership

**Active: S2 (#254), stacked on #272.** Release source `0863398` includes #268. The package
index did not resolve 0.7.6, so use a locally built wheel from unmodified `bda7df8`.
Run `GESTALTDB_EXPERIMENTAL_TEMPORAL_CATALOG=0 python -m scripts.experiments.seed_probe`
in the locked rag environment; repeat with `--profile` for counts. The CI seed
probe is implemented; full seed, overlap and concurrency acceptance remain open.
S1 prepared publication implemented on `perf/270-prepare`, pending review. Four
interleaved runs per arm: median 2.209 → 1.731 s (ranges 2.183–2.236 and
1.697–1.770), peak RSS ~259 MB in both. Across 4,009 writes stamps fell from
8,018 to 4,009, entity builds from 24,054 to 8,018 and version ID derivations
from 42,094 to 8,018 (still twice per record across digest stamping and copy).
Full check passed: 1,184 tests, 90.38% coverage, examples and wheel smoke.
S2: multiple temporal commits now share one LMDB transaction. A late retry conflict
rolled back the preceding group's history and projection; replay succeeded (21
packing/resume tests). After success, historical commit IDs still denote individual
groups. Next: separate aggregate observation bounds from physical group limits.

| Tracker | Expected impact | Evidence to post there |
| --- | --- | --- |
| [#254](https://github.com/mylonasc/synirmos/issues/254) | S1 reduces repeated work per record; S2 bounds large inputs | Fresh 100k seed, peak memory, parity and time to query-ready |
| [#248](https://github.com/mylonasc/synirmos/issues/248) | S4 verifies remaining admission cost on overlapping writes | Decodes, audits, history visits and latency by width, depth and reuse |
| [#250](https://github.com/mylonasc/synirmos/issues/250) | S1/S4 may improve repository replay; S3 only helps independent stages | Same repository and history, stage timings and graph census |
| [#231](https://github.com/mylonasc/synirmos/issues/231) | Read-side regression check | Pinned results and warm search latency separately from indexing |
| #270 | S3 overlaps document work; S5 explores corpus-wide linking | Worker scaling, bounded queues, failures and quality versus sequential ingestion |

Keep existing issue ownership. Record each comparison once, link it from #270,
and distinguish measured improvements from predictions. S1 → S2 and S3 → S5
can proceed independently after S0. S4 is evidence-gated, independent of S3.

## Why start with the writer?

The [historical 100k run](https://github.com/mylonasc/synirmos/issues/254#issuecomment-8305999488)
fell from 1,509.2 to 157.32 seconds across stacks and catalog settings. The
[paired admission probe](https://github.com/mylonasc/synirmos/issues/248#issuecomment-8305999017)
on GestaltDB 0.18.6 → 0.18.7 cut wide-new latency from 22.79 to 3.67 ms.
Neither comparison measures the proposed work.

Short diagnostic: CPython 3.11, GestaltDB 0.18.7, fresh LMDB, catalog off,
`examples/plant_ontology/baselines.py::seed_botanical_abox` adapted to the CI
ontology, 500 specimens per observation, `max_records=4096`, 32 MiB payload cap.
One unprofiled observation took 1,104 ms: map 63, support merge 4, write 1,037.
A separate profiled observation with 2,004 neutral writes showed:

| Operation | Calls | Target for an ordinary fresh write |
| --- | ---: | --- |
| `StoredWrite.stamped` | 4,008 | Once per write |
| `StoredWrite.entity` | 12,024 | Once or twice, including digest construction |
| `native_version_id` | 22,044 | Once per write |
| Native `decode_version` | 4,008 | Attribute separately upstream |

Two runs per size, 1,000 specimens each, averaged 2.326 / 2.246 / 2.174 s at
50 / 125 / 500 specimens per observation. Changing observation boundaries also
changes passages and chain edges. This suggests limited gains from larger commits;
repeat with fixed logical observations before attributing savings to packing.

## Implementation sequence

### S0 — Build a repeatable comparison

Add an executable diagnostic under `scripts/experiments/`. Record wheel versions,
fixture revision, host, map size, caps, catalog, embedding and index configuration.
Use fresh directories and at least three unprofiled repeats per arm. Report median
and range. Collect call counts separately; nested profiler times are not additive.

- **Seed:** quick 2 × 500, then 100 × 500 with the full 1,659-class Plant Ontology,
  4 GiB LMDB, catalog off and 64-dimensional hash embeddings. Expect 50,100 entities,
  49,900 relationships and 100 passages. Separate first binding, steady-state seed,
  TBox/ABox sync, deferred rebuilds and first pinned query. Report domain and neutral
  records/s, disk, peak RSS including mmap, transaction sizes and replay time.
- **Overlap:** repeat the [#265 probe](https://github.com/mylonasc/synirmos/pull/265)
  and replay `mylonasc/langchain-ollie@aee744f99b1e51726f2ec045fd47dd77d06fbf24`
  with 20 Git commits and hybrid indexing per #250. Separate support reads, retry
  checks, admission, publication and indexing. Compare blobs, gaps and file counts.
- **Concurrency:** use deterministic parsers and a controlled latency extractor.
  Compare 1/2/4/8 workers on disjoint and overlapping documents. Include a slow
  first document. Report throughput, queue bytes, producer stalls, writer idle time,
  extraction requests and retries. Keep optional provider runs separate.

### S1 — Prepare once inside the adapter

Trace `workspace/ingest.py::ingest_enrichment` through `storage/batches.py` to
`storage/backends/gestaltdb_writes.py`. Today the whole-batch size probe stamps
and serializes before `write()` repeats preparation. Reuse #268's exact sizing.

1. Revalidate external batches, including constructed/copied models. Check run,
   profile, mapping, intent uniqueness, destinations, record policy and both caps.
2. After support resolution, create private, writer-owned prepared records. Retain
   only the stable ID, stamped audit/JSON, entity and size contributions needed
   for packing and publishing. Avoid storing multiple full payload copies. Release
   them at batch completion; never trust caller-supplied prepared objects.
3. Inside the transaction check indexes, retry identity, authenticated history,
   projection, reviews and endpoints. Build metadata for **fresh records only**;
   recalculate exact framing and separators for that subset. Check the stricter
   limits before publication. Preserve receipt ordering and replay semantics.
4. Compare byte-for-byte against existing sizing on Unicode, escaping, mixed
   retries, tombstones, exact caps and one-byte overflow. Verify no old projection
   can overwrite a newer one. Measure retained memory against CPU savings.

Provisional goal: below 120 s for the full seed on the historical reference host.
Revisit after S0; require a paired improvement with parity, not an absolute time
from a different machine. Defer Arrow or bulk projection work until profiling
shows that projection writes justify a new dependency or backend API.

### S2 — Separate observation, batch and transaction

`storage/mappings/enrichment.py::map_enrichment` constructs a bounded
`GraphWriteBatch` before the packer runs. At 500 specimens with the record cap
raised, the default 1 MiB neutral cap rejected the observation at mapping.
Conversely, native overflow can already produce several transactions despite
`ingest_many()` documenting atomic observations. Test both cases first.

- Represent one revision, capture, timing, ontology binding and operation identity
  as an observation plan. Yield dependency-ordered neutral intents. Bound physical
  batches by records, neutral bytes and native bytes. Preserve duplicate detection
  across boundaries; reject a single oversized record with a precise error.
- Keep ordinary observations atomic. Preflight before writing observation data;
  if bounded atomic publication is impossible, reject before any partial commit.
  Provide a migration path for currently split inputs before changing defaults.
  Treat ontology chunks and their manifest as a separate binding barrier.
- For explicitly resumable inputs reuse existing checkpoints. Define visibility of
  committed prefixes, persist progress only after success, bind resume to source
  and configuration, and test a crash between commit and checkpoint. Do not claim
  atomicity for visible prefixes. Never combine distinct observations merely to fill
  a transaction. No mandatory staging or second ingestion stack.

### S3 — Bounded parallel preparation, ordered writer

Keep `KnowledgeBase.ingest_many()` sequential by default. Proposed options:
`workers`, `max_in_flight` and a byte budget. Share the implementation with
single-document ingestion. Bound queued, running and completed-but-blocked work.

```text
captured inputs → numbered work → independent parse/extract workers
                → bounded reorder buffer → ordered workspace writer → reports
```

- Reserve capacity before advancing the iterator. Account for expanded results;
  reserve space for the next required item so later completions cannot deadlock it.
  Reject over-budget items explicitly. Keep skipped sources and observation limits
  consistent with sequential behavior. Document speculative reads and provider costs.
- Use worker-local or explicitly thread-safe parsers/providers. Serialize unsafe
  callbacks. Start with threads for I/O; measure process transfer costs before
  adding CPU workers. Keep LMDB handles and live readers out of worker payloads.
- In incremental mode, graph/hybrid prior selection **and extraction using it**
  wait for preceding observations. Parsing can still overlap. Resolve binding,
  evidence, corrections and conflicts in order. Preserve source information
  horizons independently of commit time. Keep read readiness barriers intact.
- Report diagnostics, exposure fingerprints, links and counts in input order.
  On failure at item N, publish only the successful prefix, cancel outstanding
  work, release reservations and report the failing item. Test cancellation,
  iterator errors, delayed completions, duplicate IDs and provider limits.

### S4 — Verify residual admission work before changing it

Compare `existing_current_ids`, `storage/local_supports.py::merge_supports` and
`_Admission.prefetch_destinations`. A scoped as-of support view and authenticated
destination history answer different questions. Share transaction-local data only
where pins, scope, temporal selection and validation are equivalent. Otherwise
record why reuse is unsafe in #248. Never infer absence from current rows.

Separately profile GestaltDB `temporal_writes.py::commit_direct`: decoding for
temporal indexes and reading back the published commit both materialize versions.
If material, propose upstream reuse with identical index, visibility, corruption
and rollback checks. Measure before changing native contracts.

### S5 — Optional corpus strategy, separate quality decision

Parallel extraction against no graph prior or a fixed, scoped initial snapshot
changes what documents can see. Require explicit opt-in and record the strategy,
snapshot and exposure. Publish in order, synchronize the ABox index, then generate
cross-document link suggestions from a pinned generation. Apply existing review
and resolution rules; refresh affected indexes after accepted changes. No automatic
merges based on names. Compare link precision/recall, missed evidence, order
sensitivity, provider cost and total query-ready time against incremental mode.

## Completion gate

For S1–S4 compare IDs, endpoints, provenance, support statistics, temporal history,
current projections, replay and representative pinned queries against sequential
ingestion. Cover backdated evidence, reviewed changes, retractions, corrupt history,
bad endpoints, interrupted publication and restart. Verify memory bounds and index
readiness. S5 needs separate quality acceptance. Each implementation slice should
ship focused tests, an executable example, migration notes and linked results.
