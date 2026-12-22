# Epic: Temporal and epistemic reasoning in Synirmos (v2)

**Integration:** [PR #91](https://github.com/mylonasc/synirmos/pull/91) squash-merged
to `main` at `a08b122`. Scope: Synirmos [#81][s81], [#83][s83]–[#88][s88]
and [#90](https://github.com/mylonasc/synirmos/issues/90).

## Execution status

The squash commit matches the tested PR tree. CI passed on Python 3.11–3.13.
The [documentation review](docs/epics/EPIC_DECOUPLING.md#documentation-and-api-review--pr-91)
covers the learning path and API follow-up (#92). All 23 notebooks executed,
including a custom parser writing sections to LMDB.

| Work | Evidence | Acceptance focus |
| --- | --- | --- |
| T0 / #83 | Ordered chains, validation plans, identity signals and named Horn mapping 5; ten v3/v4 baseline cases, interrupted recovery and reopen | Exact exchange and replay; diagnostics never authorize publication |
| T1 / #85, #86 | Typed and signed point/range parity, exclusive end and late flashback; opt-in horizon filtering | Legacy fallback, mismatched index rejection and independent clocks |
| T2 / #84, #86 | Cited point, finite range, RulePacks and one-step modal queries | First witness and bounded scope; no exhaustive proof claim |
| T3 / #81, #87 | `revise_support`, `resolve_identity`, `merge_entities` and `unmerge_entities`; `tests/test_reviewed_equality.py` | Independent support survival and opt-in reversible equality |
| T4 / #88 | Matching fixture below; [method and measurements](docs/READ_PATH_PERFORMANCE.md) | No warm exact-release reads, bounded session reuse, polarity before fanout |
| T5 / #84, #87 | Notebooks 11–13: single-step inferred retrieval, reviewed synthesis and bounded discourse | Observed-only default, per-span bytes, capture isolation and cache invalidation |
| #90 | Seven ontology and five discourse regressions fixed; shared projection and per-segment citations | Deterministic mapping/manifest validation, replay caps, delivered evidence and cumulative byte budget |

Migration: [release and mapping versions](docs/ONTOLOGY_COMPILATION.md), [read/index behavior](docs/CONTEXT_READERS.md), [JERE cache and queued windows](docs/EXTRACTION_BOUNDARY.md), [candidate port and sidecar](docs/RETRIEVAL.md). Optional skips: GLiNER checkpoint, OpenAI and Ollama adapters.

Integrated gate: `uv run --locked pytest -qs tests/test_temporal_story.py` holds
one story date fixed. Alice's belief remains supported as the objective answer
changes from unknown to refuted to both, then supported after reviewed withdrawal.
It verifies cited bytes, exact early/late replay after append and reopen, and
reversible reviewed equality. #88 matching fixture
(`uv run --locked python scripts/benchmark_reads.py`, Python 3.11.14, 0.18.1):
150 chunks, 1,208 records, 304 commits; full scan 0.754 s, cold pinned select
0.0096 s, median retrieval 0.7968 s and point evaluation 0.7757 s over ten runs,
zero warm exact-release reads, peak RSS 158,960 KiB, no threshold violations.
These numbers cover the default reader, not the optional horizon filter or #71
capacity matrix. Named Horn scope (#83) verified: mapping 5, directional execution,
scoped named individuals and exact v3/v4 replay. Full locked gate: 1,238 library
tests passed (2 skipped), 93.05% coverage, 33 examples passed (1 skipped),
build and installed-wheel smoke passed.

**Remaining acceptance:** [#87][s87] stays open for the `resolve_history` scope
decision. The merged implementation uses native `resolve(infer=False)` over
approved facts at each pin, rather than calling native `resolve_history`
directly. Reversible equality, synthesis, and bounded discourse are shipped.
[#89][s89] tracks upstream read optimizations; [#71](https://github.com/mylonasc/synirmos/issues/71)
tracks the broader workload matrix. Neither is covered by the #88 fixture.

## What upstream now covers

The Synirmos 0.4.0 release used GestaltDB 0.17.0. PR #91 pins
[GestaltDB 0.18.1][release] without bumping the Synirmos release:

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
audit decode and cross-check. See the matching fixture above. Default
hybridDefault
hybrid generation recipe v3 adds edge polarity to candidate metadata; rebuild
sidecars explicitly. Hydrated edges always get a same-pin polarity check,
including older custom recipes that do not have polarity in their metadata
(where denials can consume the candidate fanout until the sidecar is rebuilt).

#### Performance follow-ups outside the gate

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

### T5 — Inferred retrieval and cross-chunk synthesis ([#84][s84], [#87][s87])

Once T2 is stable, support opt-in inverse/bidirectional and subproperty
traversal, then opt-in labeled, cited inferred edges in reference and indexed
retrieval. Add a reviewed synthesis record for several spans from the same
authorized scope. Verify each against its own frozen bytes and bound the
rolling discourse context by capture and information horizon. Keep chunk-level
extraction single-subject and leave standard retrieval observed-only by default.

## Integration checks

- Offline executable LMDB demo: query one story date at early and late
  information horizons, with a belief, a later objective denial, and a
  later-known earlier-valid flashback. Replay the early pin after append/reopen,
  then demonstrate reviewed retraction and reversible equality. Every cited
  result either traces to exact bytes or is labeled incomplete.
- Run focused conformance, ontology baseline, install/wheel, migration and
  integrity checks and the full `uv run --locked python scripts/check.py` gate;
  record the matching #88 benchmark and optional-dependency coverage explicitly.
- Record implemented vs. remaining issue acceptance and document migration/index
  behavior. Upstream #616 was not a merge blocker.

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

[g621]: https://github.com/mylonasc/gestaltdb/issues/621
[g622]: https://github.com/mylonasc/gestaltdb/issues/622
