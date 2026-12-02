# INV-05 — Ontology persistence (ADR)

**Status:** Accepted; see [STAGE3 delivery](STAGE3.md). The discussion below records the original design alternatives.
**Task:** S0-04 / INV-05. **Related:** INV-04, INV-06, `docs/ONTOLOGY_PERSISTENCE.md`.

## Context

v3 publication stores four things per release:

1. an immutable `OntologyArtifact` holding the full release payload, a member
   manifest (ID/kind/fingerprint), and the compilation binding;
2. one immutable node per class/property;
3. `SUBCLASS_OF`/`SUBPROPERTY_OF` edges;
4. a final `OntologyRelease` activation marker with the artifact ID/fingerprint.

Publication streams bounded batches; activation is last. `load_active_release`
requires a complete scoped selection and re-projects the release to verify every
record fingerprint.

## Options compared

| Option | Exact reconstruction | Partial-write safety | Query support | Write amplification | Complexity |
| --- | --- | --- | --- | --- | --- |
| **A. Current member-based** | artifact + members + activation | activation last | members queryable as nodes | high (1 + N + E + 1) | high |
| **B. Artifact + activation** | artifact payload | activation last | release-level only | low (2 records) | low |
| **C. Artifact + optional projection** | artifact | activation last | opt-in derived nodes | medium/opt-in | medium |
| **D. Content-addressed chunks** | chunk manifest + chunks | chunk completion + activation | release-level | low per chunk, bounded records | high |

## Decision

**Adopt option C: canonical artifact + verified activation, with an optional
derived graph projection.**

- The artifact (canonical bundle, INV-04) is authoritative.
- Activation remains the completeness commit point across native transactions.
- Class/property/hierarchy graph records are retained **only** if a concrete
  query requirement proves they are needed; otherwise they become an optional,
  rebuildable projection keyed by the release identity.
- Chunking (option D) is introduced only if a real release exceeds the native
  record-size limit; `WriteLimits.max_payload_bytes` (1 MiB default) and
  `BatchPackingError` already make an oversized single record explicit.

## What native GestaltDB transactions guarantee

GestaltDB provides atomic per-transaction commits, MVCC snapshots, commit
history, versioned nodes/edges/claims and read views. It does **not** provide:

- a cross-transaction "release is complete" marker (Synirmos activation does);
- source observation time or an information horizon distinct from commit time;
- application approval/authorization;
- exact release selection for ontology policy;
- evidence spans/citations;
- a guarantee that a historical artifact's dependencies are still present
  (Synirmos re-verifies members).

Therefore activation must remain even if members are removed.

## Is activation still required across multiple transactions?

Yes. `iter_write_batches` may split a release over several native transactions
(`WriteLimits.max_records`/`max_payload_bytes`). Without a final activation,
a partial prefix would look like a valid release. Activation-last is the
protocol that makes incompleteness observable.

## What actually needs members as graph nodes?

Known consumers load releases through `load_active_release` /
`GraphOntologyContextProvider`; retrieval uses the returned `OntologyRelease`.
No in-tree consumer was found that queries `OntologyClass`/`OntologyProperty`
nodes directly. **Open question:** confirm no external consumer does. If none,
members can become an optional projection in Stage 3.

## Reconstructed validation vs artifact integrity

- Artifact hash alone detects payload mutation but not missing/mutated member
  records that a consumer might read.
- Current `_load_exact` re-projects and compares every record; this is strong
  but O(N) in release size.
- With option C, validation can be:
  1. verify artifact `bundle_sha256`/`semantic_sha256`;
  2. verify activation binds the exact artifact;
  3. verify any **enabled** projection records, if present.
  This preserves explicit failure on partial/corrupt publication while removing
  mandatory member cost.

## Failure semantics to retain

- No partial release visible as complete (activation last).
- Conflicting reuse of a source/version fails before members are written.
- Repeated valid publication is idempotent (no new commits).
- Missing/modified content fails integrity verification.
- Truncated scoped selection raises, never falls back to older/mixed data.
- Ambiguous active releases require an explicit release pin.

## Limits, amplification and cost

| Concern | Current | Target |
| --- | --- | --- |
| Records per release | `1 + C + P + E + 1` | `2` (+ optional projection) |
| Largest single record | artifact holds the whole release | bundle manifest + document; chunk only if over limit |
| Load | full scoped read + re-project every record | read artifact + activation; optional projection verification |
| History | per-release members never mutate | artifact immutable; projection rebuildable |
| Write amplification | high | low |

## Benchmark plan (S0-06)

Measure on a disposable LMDB store, with the same release size sweep:

1. **Publish**: records written, batches, wall time, peak RSS.
2. **Load**: time and bytes for `load_active_release` at a pin.
3. **Reconstruct**: full member re-projection cost vs artifact-only cost.
4. **Scale**: 10 / 100 / 500 classes, 0 / 100 / 500 edges.
5. **Interrupted publication**: prefix publication time and recovery.
6. **Artifact size**: serialized bundle bytes vs member record bytes.

Record numbers in [`S0-06_BASELINE.md`](S0-06_BASELINE.md); do not claim
production scale from a fixture. The harness is `scripts/ontology_baseline.py`.

## Compatibility and migration

- Keep a v3 compatibility reader or migration tool before changing the format
  (Stage 3 S3-08).
- Migration must not silently drop releases or rewrite history.
- Old v3 artifacts remain loadable with their recorded compilation binding.
- Version the profile/mapping; do not reuse `ontology-release-v3` for a new
  layout.

## Open questions

1. Do external consumers query ontology member nodes directly?
2. Should the projection be written eagerly for query performance or lazily on
   demand?
3. What is the real maximum release size, and does any release approach 1 MiB?
4. Is a chunked artifact worth the complexity before a demonstrated need?
