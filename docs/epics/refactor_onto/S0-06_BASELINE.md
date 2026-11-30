# S0-06 — Measured ontology lifecycle baseline

**Status:** complete (fixture baseline). **Task:** S0-06.
**Code baseline:** `31941ed`; installed GestaltDB 0.17.0.
**Harness:** [`scripts/ontology_baseline.py`](../../../scripts/ontology_baseline.py).

This records measured cost and shape of the **current** v3 publication/load path
so later stages can show a real improvement instead of an assumed one. It is a
fixture baseline on a disposable store, not a production capacity claim.

## Method

- One in-process run on a temporary directory-backed `GestaltGraphStore`
  (`node_indexes=("prov_run_id",)`), no network, models or user data.
- Fixtures are chains: class `c0` is the root and each `c(i)` subclasses
  `c(i-1)`; properties `p(i)` use `domains=(c(i % C),)` and
  `ranges=(c((i+1) % C),)`.
- Each scale is published once, then `load_active_release` and
  `OntologyMapper.project` are timed. Small fixtures (≤100 members) are the
  median of 5 repeats; the 500-class fixtures are measured once because a full
  load dominates wall time.
- Publication uses `WriteLimits(max_payload_bytes=64 MiB)`; reads use
  `ReadLimits(max_output_bytes=64 MiB)` on both the `ScopeGrant` and
  `ScopeRequest`. The shipped defaults (1 MiB write / 64 KiB read) are smaller
  than the 500/500 fixture, so raising them is part of the fixture setup, not a
  recommended production limit.
- `peak_rss_kb` is process-wide Linux `ru_maxrss` in KiB. It includes the
  interpreter, imported libraries and all earlier fixtures, so it is only
  comparable within this run.
- Environment: Python 3.11.14, `Linux-7.0.0-44-generic-x86_64-with-glibc2.39`,
  GestaltDB 0.17.0.

Reproduce with:

```bash
uv run python scripts/ontology_baseline.py > results.json
```

## Shape

| Classes / properties | Mapping items | Hierarchy edges | Native commits | Publish batches |
| ---: | ---: | ---: | ---: | ---: |
| 10 / 0 | 21 | 9 | 1 | 1 |
| 100 / 0 | 201 | 99 | 1 | 1 |
| 500 / 0 | 1,001 | 499 | 4 | 4 |
| 100 / 100 | 301 | 99 | 2 | 2 |
| 500 / 500 | 1,501 | 499 | 6 | 6 |

`mapping_items = 1 artifact + C classes + P properties + (C-1) hierarchy edges
+ 1 activation`. A single native commit covers the small fixtures; from 500
classes upward the release spans several native transactions, which is exactly
why activation-last is required.

## Timing

| Classes / properties | Publish (ms) | Load (ms) | Re-project (ms) | Peak RSS (KiB) |
| ---: | ---: | ---: | ---: | ---: |
| 10 / 0 | 30.2 | 43.7 | 2.1 | 68,080 |
| 100 / 0 | 1,368.8 | 2,668.5 | 19.3 | 86,716 |
| 500 / 0 | 15,945.3 | 38,554.4 | 94.6 | 156,500 |
| 100 / 100 | 3,256.9 | 4,528.2 | 44.5 | 156,500 |
| 500 / 500 | 26,101.7 | 112,682.4 | 656.6 | 215,536 |

- Publish is a single measurement per scale; load and re-project are medians as
  described above.
- Load grows faster than the member count: 500/0 has ~5.0× the members of
  100/0 but ~14.4× the load time, and 500/500 has ~1.5× the members of 500/0 but
  ~2.9× the load time. Full scoped reads plus per-record re-verification are the
  suspected cause; this is a fixture observation, not a profiled attribution.
- Re-projecting the release into mapping items in memory stays small relative to
  the load (≤ ~0.7 s at 500/500), so the load cost is in scoped storage reads and
  integrity checks, not payload construction.

## Artifact size versus member records

All sizes are canonical JSON bytes (UTF-8) of the record payload, excluding
intent/version identity. `encoded` is the writer's actual encoded payload size
for the artifact record.

| Classes / properties | Release | Artifact | Artifact encoded | Member records | Members / artifact |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 10 / 0 | 1,524 | 6,700 | 23,685 | 17,546 | 2.62× |
| 100 / 0 | 13,763 | 54,939 | 177,582 | 184,405 | 3.36× |
| 500 / 0 | 69,362 | 270,538 | 865,179 | 927,204 | 3.43× |
| 100 / 100 | 33,822 | 95,398 | 308,757 | 281,065 | 2.95× |
| 500 / 500 | 171,421 | 474,597 | 1,526,354 | 1,412,264 | 2.98× |

- Member records are ~2.6–3.4× the artifact payload at every scale, before
  counting the per-record write/intent overhead. This is the write-amplification
  case for INV-05 option C.
- The 500/500 artifact's **encoded** record is 1,526,354 bytes, above the 1 MiB
  default `WriteLimits.max_payload_bytes`. With defaults, publication fails with
  `BatchPackingError` ("A complete mapping record exceeds the publication
  budget") rather than splitting the artifact. The harness therefore raises the
  write limit; a real release near this size would need chunking or a larger
  explicit limit. This is the first measured evidence for INV-05 open question 3.

## Code complexity baseline

Measured with `uv run python scripts/metrics.py` at the same commit (writes
`reports/metrics.json`; that report is generated, not committed).

| Metric | Value |
| --- | ---: |
| Modules (`src/synirmos`) | 88 |
| Source lines (SLOC) | 15,380 |
| Functions | 864 |
| Average cyclomatic complexity | 3.82 |
| Maximum cyclomatic complexity | 30 |
| Average maintainability index | 53.97 |
| Minimum maintainability index | 0.0 |

Highest-complexity functions:

| Function | Complexity |
| --- | ---: |
| `sources/git.py:GitHistory.select` | 30 |
| `processing/agentic/basic_jere_provider.py:BasicJereProvider._candidates_from_payload` | 29 |
| `extraction/gliner.py:GlinerExtractor._translate` | 27 |
| `processing/repository/content.py:ContentExtractor.extract` | 25 |
| `processing/repository/content.py:ContentExtractor._counters` | 25 |
| `runtime/publication.py:publish_approved` | 24 |
| `integrations/lancedb.py:LanceDBHybridIndex.search` | 22 |
| `processing/ontology/registry.py:OntologyRegistry.merge_classes` | 22 |
| `sources/github.py:GitHubClient.get` | 21 |
| `integrations/lancedb.py:LanceDBHybridIndex.open` | 19 |

The ontology path has 52 functions. Its highest complexities are
`OntologyRegistry.merge_classes` (22), `compile_schema` (15),
`OntologyRegistry.validate_triple` (14), `OntologyRegistry.register_property`
(13), `_select_activation` (13), `_check_references` (11),
`ApprovedOntologyContext.exact_scope_binding` (11),
`OntologyRegistry.allowed_classes_for` (11) and `_with_updated` (11). The
0.0 minimum maintainability is `sources/github.py`, outside the ontology path;
the lowest ontology module is `processing/ontology/registry.py` at 24.14.

This is the complexity baseline the refactor must not regress. A lower function
count alone is not an improvement: the conformance suite, not the metric, decides
whether semantics were preserved.

## API setup-step baseline

Current workflows require the caller to assemble several trusted values
(documented in [`S0-01_LIFECYCLE.md`](S0-01_LIFECYCLE.md)). Counting explicit
construction/verification steps in the baseline tests:

| Workflow | Explicit steps |
| --- | ---: |
| Author a release | 4 (`OntologyRegistry`, register classes, register properties, `release`) |
| Compile for extraction/native use | 1 (`NativeOntologyCompiler().compile` or `compile_schema`) |
| Publish | 7 (mapper, policy, writer, context, batch iteration, write loop, `prepare_reads`) |
| Load at a pin | 4 (factory pin, grant, restrict request, `load_active_release`) |
| Cited retrieval | 3 (open pinned session, `retrieve`, citation validation) |

These are counts of distinct public calls, not lines of code, and exclude
fixture setup. Reducing them is a Stage 3+ goal; this baseline exists so the
reduction is visible and does not quietly remove a trust boundary (policy,
scope, pin or approval).

## Correctness baseline

- Stage 0 conformance suite: `tests/test_ontology_conformance.py` — 16 tests
  covering the ten required invariant areas.
- Full fast-gate result at this baseline: recorded in the Stage 0 tracker once
  the gate run completes (see [`STAGE0.md`](STAGE0.md)).

## Interrupted publication

`measure_interrupted` publishes a 100-class release in two steps: first every
item except the final activation marker, then the full item list. It confirms
the prefix is not visible as a release and measures the recovery write.

| Step | Result |
| --- | --- |
| Prefix publish (200/201 items, no activation) | 1,309.5 ms |
| `load_active_release` on the prefix | `"no approved ontology release visible in scope"` |
| Recovery publish (full 201-item replay) | 2,399.4 ms |
| `load_active_release` after recovery | equals the intended release |

Recovery replays the full item list, but the writer's `_fresh` check skips
version keys that are already published with identical payloads, so only the
missing activation (and anything else absent) is actually written. The recovery
wall time still exceeds the prefix because all 201 items are re-submitted and
conflict-checked. This matches the conformance test
`test_interrupted_publication_is_inactive_until_a_complete_retry`, which uses a
fresh pin after recovery — reusing the pre-recovery pin would keep reading the
old snapshot and is a test/harness error, not a storage bug.

## What this does and does not establish

**Establishes (for these fixtures):**

- Publication is bounded-batch and multi-transaction at 500+ classes.
- Activation-last leaves a prefix inactive; a complete retry makes the release
  loadable and equal to the intended release.
- Member graph records dominate bytes and write items over the artifact.
- The current load path is O(release size) in scoped reads and re-verification.
- A 500/500 fixture crosses the default single-record budget.

**Does not establish:**

- Production latency, throughput, concurrency, RSS ceilings or SLOs. These are
  single-process fixture numbers with process-wide RSS.
- That artifact-only load is faster in this codebase: the artifact-only path does
  not exist yet, so its cost is unmeasured. INV-05 option C must be benchmarked
  again when implemented (Stage 3).
- A safe default payload limit. The 64 MiB limit here is fixture setup.
- That 500/500 is a realistic maximum release size. It is the largest fixture in
  the sweep, chosen to exercise multi-transaction publication and the 1 MiB
  boundary.

## Baseline for the refactor

Later stages should compare against these numbers on the same machine and
fixtures. The useful acceptance signals are directional:

1. fewer records and bytes written per release for the same release content;
2. lower load time at equal release size, with the same integrity and horizon
   guarantees;
3. unchanged behaviour for interrupted, repeated, conflicting and tampered
   publication (covered by [`tests/test_ontology_conformance.py`](../../../tests/test_ontology_conformance.py));
4. an explicit, documented policy for releases whose artifact record approaches
   `WriteLimits.max_payload_bytes`.

Do not tune a limit or drop verification merely to make a later benchmark look
better; the conformance suite is the guardrail.
