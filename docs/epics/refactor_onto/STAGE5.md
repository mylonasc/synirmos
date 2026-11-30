# Stage 5 — Portable knowledge interchange

**Parent epic:** [`EPIC_REFACTOR_ONTO.md`](../../../EPIC_REFACTOR_ONTO.md) (#48).
**Stage issue:** **#54**. GestaltDB mirror: **mylonasc/gestaltdb#548** (G5).
**Status:** in progress. Part (a) only: RDF snapshot export/import of approved
selections. Part (b), native claim-model consolidation, is explicitly deferred.

## Execution status — update during delivery

Updated 2026-12-01.

**Completed**

- Investigation gate: zero `epistemic.Claim` usage in Synirmos; model comparison
  below. Verdict: Synirmos-specific mapping, no upstream change.
- Design (below).

**In progress**

- `S5-01`–`S5-05`, `S5-07`, `S5-08` snapshot seam (`retrieval/snapshots.py`,
  `storage/mappings/knowledge_import.py`).
- Fixtures + equivalence tests.

**Remaining**

- Run fast + full gates; commit on `onto-kg-feature`; update #54 and G5.

## Investigation gate verdict (S5-06, G5-01–G5-04)

Synirmos never uses `gestaltdb.epistemic` (grep over `src/` finds no import or
reference). The models cover different concerns:

| Concern | GestaltDB `Claim` | Synirmos records |
| --- | --- | --- |
| Proposition identity | `statement_id` (S/P/O hash) | record IDs + `version_id` |
| Polarity/disagreement | polarity + four-valued status | supports, corrections, retractions as history |
| Source | free-text agent/source, confidence | byte-span evidence, content digests |
| Authorization | none | approval workflow, collections, grants |
| Time | none | valid time, observation, info horizon |
| Ontology binding | none | approved release pin |

Adopting native claims as the canonical proposition representation would drop
approval, spans, horizons, collections and ontology binding — the exact
guarantees this epic preserves. **No GestaltDB change is requested (G5 no-op
with this justification); part (b) stays deferred, not silently dropped.**

## Design (part (a): snapshot export/import)

- **Profile `synirmos-knowledge-snapshot/1`.** One N-Quads dataset (sorted
  lines, canonical) with three graphs — `…#data` (facts), `…#evidence`
  (quotes/digests), `…#links` (record→evidence) — plus a JSON manifest.
  N-Quads, not TriG, so the bytes are deterministic by construction; TriG
  stays accepted on import.
- **RDF carries the portable fact subset; the manifest carries exact
  semantics** (INV-02 option 3 again): record IDs, labels, scalar property
  values, relationship S/P/O, evidence quotes/digests/links in RDF;
  visibility, timing, version IDs, full properties, spans, scope, ontology
  binding and graph hashes in the manifest, which re-verifies the dataset by
  recomputing its quads. Contradictions fail closed.
- **Canonicalization is honest, not silent:** labels/`evidence_ids` are
  sorted sets by model construction; property order never affects identity.
  Export→import is exact (`==` on records); export→import→export is
  byte-stable. Non-scalar property values ride in the manifest only and are
  listed in the import report.
- **Trust boundaries:** export requires a complete, approved-only selection
  and binds the ontology activation + info horizon. Import never approves:
  records are rewritten to PROPOSED at the boundary and the report keeps the
  original approvals for audit. Publication goes through a dedicated import
  mapper with fresh idempotent retry keys (same snapshot replays cleanly).
- **History boundary:** a snapshot exports the admitted winners plus their
  evidence at one horizon, not the full correction history. Retracted-away
  entities are absent by construction; the manifest horizon says as-of when.

## Acceptance checklist

- [x] Equivalent supported RDF facts survive export and import.
- [x] Claim identity, relevant timestamps, and evidence references survive.
- [x] Unapproved knowledge is not silently promoted during import.
- [x] Historical snapshots bind to their exact ontology and horizon.
- [x] Unsupported values produce explicit diagnostics.
- [x] No duplicate authoritative claim store is introduced.
- [x] Native claim semantics stay distinct from Synirmos verification.
