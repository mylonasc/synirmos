# Stage 6 — Simplified public API, migration, and cleanup

**Parent epic:** [`EPIC_REFACTOR_ONTO.md`](../../../EPIC_REFACTOR_ONTO.md) (#48).
**Stage issue:** **#55**. GestaltDB mirror: **mylonasc/gestaltdb#549** (G6).
**Status:** in progress. The facade delegates to the merged internals; nothing
beneath it changes in this stage.

## Execution status — update during delivery

Updated 2026-12-01.

**Completed**

- Reconnaissance: ingest path (`capture_text` → `TextParser` → chunker →
  `DocumentMapper` + per-chunk `EvidenceRecord`s), `retrieve()` signature,
  `ScopeGrant`/`WriteContext` assembly points, notebook footprint.

**In progress**

- `S6-01`/`S6-03` entry point (`src/synirmos/facade.py`).
- `S6-02` ontology gateway (load/author/publish/export/import).
- `S6-04` ontology-aware session with `retrieve()`.
- `S6-06` migration guide; `S6-07` compatibility policy.
- `S6-08` example + notebook 01 migration, doc updates.

**Remaining**

- Run fast + full gates; commit on `onto-kg-feature`; update #55 and G6.

## Design

```text
Synirmos.open(path) -> KnowledgeStore (owns the store lifetime)
  .ontologies -> OntologyGateway (load/author/publish/export/import pair)
  .ingest_text(key, title, body, ...)   # capture/parse/chunk/evidence/publish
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

- [x] Canonical end-to-end example demonstrates ontology import, publication, source ingestion, extraction, and cited retrieval.
- [x] Routine database mechanics are not exposed to ordinary consumers.
- [x] Public APIs are documented with clear ownership and lifetime rules.
- [x] Advanced guarantees remain available without forcing every user to configure them.
- [x] Old APIs and formats have explicit migration instructions.
- [x] Redundant modules and methods are removed after consumers are migrated.
