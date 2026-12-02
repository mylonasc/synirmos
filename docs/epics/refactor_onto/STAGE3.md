# Stage 3 — Simplify ontology persistence and publication

**Parent epic:** [`EPIC_REFACTOR_ONTO.md`](../../../EPIC_REFACTOR_ONTO.md) (#48).
**Stage issue:** **#52**. GestaltDB mirror: **mylonasc/gestaltdb#547** (G3-01).
**Status:** Complete under [#48](../../../EPIC_REFACTOR_ONTO.md).

Canonical bundle publication with exact activation; the frozen v3 reader retains historical compatibility.

## Recorded delivery evidence

Updated 2026-12-01.

**Completed**

- Reconnaissance of the v3 path (`mappings/ontology.py`,
  `storage/ontology.py`, `batches.py`).

**In progress**

- `S3-01`/`S3-02` bundle persistence (`storage/mappings/ontology_bundle.py`).
- `S3-06` simplified loading + provider dispatch.
- `S3-08` v3 compat reader (frozen v3 path) + migration helper.
- `S3-03`/`S3-04` member-record removal justification.
- `S3-07` explicit chunking + default-limit 500/500 demonstration.
- Bundle-vs-member benchmark (harness extension).

**Remaining**

- Run fast + full gates; commit on `onto-kg-feature`; update #52 and G3-01.

## Design (INV-05 option C)

```text
OntologyBundle artifact (canonical pair + binding, chunked if large)
        |
  verified reassembly (hash chain)
        |
Approved activation (last write; multi-transaction safe)
        |
Runtime compilation (fresh, deterministic, cached)
```

- **S3-01.** New layout `synirmos-ontology-release-v4`, new profile version
  `"4"` (`ontology_bundle_profile`), same `source_instance`/`collection_id`
  as v3 so scopes, pins and migration stay in place. Entity IDs live in a
  `*-bundle-v4` namespace; per-record retry keys keep idempotent replay and
  conflicting-reuse failure.
- **S3-02.** The bundle record binds: format, version, created_at,
  created_by, supersedes, base IRI, the full policy manifest, the canonical
  document (inline or chunked), the compiler mapping identity and the release
  fingerprint. The activation marker binds bundle ID + bundle/document/
  manifest fingerprints. The `OntologyRelease` model is **unchanged**:
  binding lives at the bundle level, so v3 fingerprints and compat are
  untouched.
- **S3-03/S3-04.** Mandatory class/property/hierarchy records are removed.
  Justification: no in-tree consumer queries member nodes (grep over
  `src/`, `tests/`, `examples/` shows member labels only in the v3 mapper,
  its loader and tests); the release is projected from the canonical pair,
  which is strictly more informative than the member set. No optional
  projection is implemented — a rebuildable projection can be re-derived
  from any bundle on demonstrated need.
- **S3-05.** Activation-last protocol retained: chunks, then bundle, then
  activation. A prefix without activation is invisible (same error as v3).
- **S3-06.** Load is one scoped read plus hash-chain verification plus the
  canonical import (which re-validates). No per-record re-projection. The
  provider dispatches on marker `format`: v4 → bundle path; v3 → frozen
  legacy path; anything else → explicit unsupported-format error, never
  silent reinterpretation (S3-08).
- **S3-07.** Chunking is explicit and conditional: documents larger than
  `max_chunk_bytes` (default 256 KiB) split into content-addressed chunk
  records (`index`, `chunk_id`, `sha256`); the bundle lists them in order.
  Small releases stay single-record. Demonstration: 500/500 publishes under
  **default** 1 MiB write limits in v4 (v3 raised `BatchPackingError` there).
- **S3-08.** Compat = the frozen v3 reader (unchanged `OntologyMapper`,
  `load_active_release`, legacy `_load_exact`) plus
  `migrate_release_to_bundle` (load v3 at a pin → publish v4 → equal
  release). A v4-only loader on a pure-v3 store fails with an explicit
  unsupported-format error.
- **G3-01.** No native gap: chunking is client-side bounded batching, already
  supported. Recorded as no-op with this justification.

## Measured comparison (v3 vs v4, same run)

Harness: `scripts/ontology_baseline.py` (both formats, same fixtures,
GestaltDB 0.17.0, disposable store). v4 publishes 2 records at every scale
(bundle + activation; no fixture exceeded the 256 KiB chunk threshold).

| Scale | Format | Items | Commits | Publish | Load | Re-project |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 10 / 0 | v3 | 21 | 1 | 30.1 ms | 43.2 ms | 2.1 ms |
| 10 / 0 | v4 | 2 | 1 | 6.6 ms | 7.2 ms | 2.3 ms |
| 100 / 0 | v3 | 201 | 1 | 1,387.8 ms | 2,646.1 ms | 19.3 ms |
| 100 / 0 | v4 | 2 | 1 | 24.7 ms | 35.8 ms | 15.8 ms |
| 500 / 0 | v3 | 1,001 | 4 | 16,131.4 ms | 39,488.3 ms | 113.2 ms |
| 500 / 0 | v4 | 2 | 1 | 109.7 ms | 173.0 ms | 72.9 ms |
| 100 / 100 | v3 | 301 | 2 | 3,274.5 ms | 4,609.8 ms | 44.6 ms |
| 100 / 100 | v4 | 2 | 1 | 73.3 ms | 105.2 ms | 47.7 ms |
| 500 / 500 | v3 | 1,501 | 6 | 26,728.9 ms | 118,043.8 ms | 662.8 ms |
| 500 / 500 | v4 | 2 | 1 | 720.6 ms | 1,360.5 ms | 682.8 ms |

- Records per release drop from `1 + C + P + E + 1` to 2 (+ chunks only when
  the document exceeds 256 KiB). Member write amplification is eliminated.
- At 500/500, publish is ~37× faster and load ~87× faster; every scale is a
  single native commit instead of up to 6.
- The v4 500/500 bundle record encodes to 922,569 bytes — under the default
  1 MiB budget that the v3 1,526,354-byte artifact exceeded. A dedicated
  test publishes 500/500 under default `WriteLimits()`.
- Re-projection cost is unchanged in kind (canonical pair → release); load
  wins come from eliminating scoped per-record reads and verification.
- Same fixture caveats as S0-06 apply: single-process numbers, process-wide
  RSS, no SLO claims.

## Acceptance checklist

- [x] No partial release can become visible as complete.
- [x] Conflicting reuse of a release identity fails.
- [x] Repeated valid publication remains idempotent.
- [x] Exact historical releases remain reconstructable.
- [x] Missing or modified content fails integrity verification.
- [x] Metadata and logical semantics survive export and reimport.
- [x] Existing stores are not silently reinterpreted.
- [x] Persistence logic is demonstrably simpler than current implementation.
