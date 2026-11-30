# Stage 6 — Simplified public API, migration, and cleanup

**Parent epic:** [`EPIC_REFACTOR_ONTO.md`](../../../EPIC_REFACTOR_ONTO.md) (#48, complete).
**Stage issue:** **#55** (closed). GestaltDB mirror: **mylonasc/gestaltdb#549** (G6, docs-only no-op recorded).
**Status:** merged in PR #63 (merge `4cd0986`, 2026-11-30), including the #61/#64 review fixes.

## Execution status — update during delivery

Updated 2026-12-01.

**Completed**

- Store facade, ontology gateway, pinned cited retrieval, migration guide,
  offline example and notebook 01 bundle migration.
- Review fixes (#61, #64): durable reopen and release reacquisition, exact
  release verification, source-qualified revision evidence, explicit write
  timing, canonical pair validation, and historical v4 loading.

**Remaining**

- None. Merged in PR #63; full release gate green (1,023 passed, 2 skipped,
  93.38% coverage). The facade example covers lexical retrieval; model
  extraction remains opt-in.

## Design

```text
Synirmos.open(path) -> KnowledgeStore (owns the store lifetime)
  .ontologies -> OntologyGateway (load/author/publish/export/import pair)
  .select_release(access=..., known_at=..., activation_id=...)
  .ingest_text(key, title, body, timing=..., ...)   # timed capture and publication
  .session(ontology=..., access=..., known_at=...) -> Session
      .retrieve(text, ...)               # cited retrieval, same-pin policy
```

- **Host authority stays host-side.** The facade never invents principals,
  policies, or approvals. Publication takes the host's `WritePolicy`;
  sessions take a `TrustedAccess` grant bundle; ingested text defaults to
  PROPOSED (unreviewed content must opt into APPROVED explicitly).
- **Advanced APIs are untouched** (`S6-05`): every mapper, reader, pin, and
  policy remains importable; the facade only composes them.
- **Ingestion reuses the deterministic pipeline**, not a new one: the same
  capture/parse/chunk/document-mapping code the tests pin, plus per-chunk
  evidence records so retrieval stays cited.
- **S6-07 policy:** v3 reader stays frozen for compat; the registry stays the
  builder; the programmatic seed is already gone (S2). No further removals
  qualify — removal needs migrated consumers plus a passing suite, and the
  notebook review below keeps the remaining old-path uses intentional.
- **G6-01:** no new native APIs were adopted and none of our code integrates
  experimental GestaltDB surfaces; expectation is docs-only/no-op with this
  justification.

Demo scope note: the canonical example covers import, publication, source
ingestion (deterministic capture/parse/chunk/evidence), and cited retrieval.
Model-based extraction proposals stay opt-in (#9/JERE, GLiNER backends) and
are unchanged by this stage; the demo retrieves lexically over ingested
chunks with full evidence linkage instead of proposing new entities.

## Acceptance checklist

- [x] Offline example demonstrates ontology import, publication, source ingestion, store reopen, and cited lexical retrieval.
- [ ] Model-based extraction in the facade example is not demonstrated; see the scope note above.
- [x] Routine database mechanics are not exposed to ordinary consumers.
- [x] Public APIs are documented with clear ownership and lifetime rules.
- [x] Advanced guarantees remain available without forcing every user to configure them.
- [x] Old APIs and formats have explicit migration instructions.
- [x] No further removals qualify under the compatibility policy above.
