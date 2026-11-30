# Stage 4 — Simplify graph initialization, history, and scoped access

**Parent epic:** [`EPIC_REFACTOR_ONTO.md`](../../../EPIC_REFACTOR_ONTO.md) (#48).
**Stage issue:** **#53**. GestaltDB mirror: **mylonasc/gestaltdb#547** (G4-01).
**Status:** in progress. Stage 4 adds trusted composition helpers over the
unchanged reader/writer mechanics; guarantees are preserved by construction,
not re-proven by rewrite.

## Execution status — update during delivery

Updated 2026-12-01.

**Completed**

- Reconnaissance of the composition seam: `GestaltGraphStore.create/writer`,
  `GestaltReadSessionFactory` pin/open, `PinnedReadSession`, per-mapper
  `context()`, manual `ScopeGrant` + `restrict` assembly in tests/examples.
- `S4-01`/`S4-02`/`S4-04` composition module (`storage/composition.py`):
  `open_graph_store` (indexes from profile), `publish_items` (context,
  bounded batches, reads barrier), `scoped_session` (pin + grant + restrict
  + open as one context manager). `publish_bundle_release` re-implemented
  over `publish_items`.
- `S4-03` confirmation: pin reproducibility and snapshot consistency are
  pinned by `test_empty_pin_is_explicit_stable_and_replayable_after_first_write`,
  `test_pinned_and_reopened_edges_survive_current_projection_deletion` and
  `test_pin_replays_after_database_close_and_reopen` — all green, no new
  machinery (the reader already borrows one native MVCC snapshot + temporal
  view).
- `S4-05` preserved: horizon/approval paths untouched; conformance + bundle
  suites green unmodified.
- `S4-06` spike verdict: no change (see below).
- Worked example `examples/onto_kg/simplified_lifecycle.py` + determinism
  test (offline, no models).

**In progress**

- Full gates; commit; PR; issue updates.

## S4-06 verdict: keep the in-context traversal

Measured on the curated retrieval graph (`retrieve("Ada", …)` traverses
`('ada', 'onto:works_for', 'acme')`, status complete). Native
`get_typed_adjacency` reads raw storage without scope, approval, horizon or
evidence filtering — adopting it would re-implement authorization per node
for no gain and clear weakening risk. Native hierarchy expansion answers
subclass questions; retrieval walks contextualizing *instance* predicates,
an application tag — a different question. The module is documented as a
small-corpus reference over `ReadLimits`-bounded contexts; native indexed
traversal only matters for a large-corpus engine, explicitly out of scope.
Revisit only if an authorized indexed retrieval engine is justified;
G4-01 stays no-op.

## Workflow step counts (S0-06 baseline → Stage 4)

Authoring/publishing a release still needs trust inputs (registry, policy
principal/authorization), but mechanics collapsed:

| Workflow | Before (explicit constructions) | After |
| --- | --- | --- |
| Open a store | settings + run_id + hand-threaded node/edge indexes | `open_graph_store(path, profile, run_id)` |
| Publish | mapper, policy, writer, context, batch loop, writes, prepare_reads (7) | `publish_items(store, items, mapper, policy, run_id, capture_id)` |
| Load at a pin | factory pin, grant, restrict, loader (4) | `scoped_session(...)` + loader (2) |

Trust boundaries are unchanged: principal, authorization, sources,
collections, approvals, limits, point and release pin remain explicit
arguments. The old paths keep working — every pre-existing test passes
unmodified.

## Design

```text
open_graph_store(path, profile=..., run_id=...)   # S4-01: indexes from profile
publish_items(store, items, mapper, policy, ...)   # S4-02: context/batches/reads barrier
scoped_session(store, profile, point, ...)         # S4-04: pin + grant + restrict + open
```

- **S4-01.** `open_graph_store` derives node/edge indexes from the profile's
  `IndexRequirement`s instead of hand-threading `node_indexes` at every call
  site. `create`/`writer` mechanics are unchanged underneath.
- **S4-02.** `publish_items` owns `WriteContext` assembly, bounded batch
  iteration (with the writer's encoded-size admission), and the
  `prepare_reads` barrier. `publish_bundle_release` is re-implemented over it
  (dogfooding the seam); per-mapper `context()` methods stay as the
  single place that binds mapping identity.
- **S4-03.** The reader already borrows one native MVCC snapshot plus a
  temporal read view (`readers.py`); no new machinery. Deliverable is
  confirmation: pin reproducibility + snapshot-consistency tests stay green,
  recorded here.
- **S4-04.** `scoped_session` is a context manager yielding an open
  `PinnedReadSession`. Principal, authorization, sources, collections,
  approvals, limits, point and optional release pin remain explicit caller
  arguments — the helper removes assembly boilerplate, not trust boundaries.
- **S4-05.** Horizons and approval filtering are untouched code paths; the
  conformance suite plus bundle tests pin them.
- **S4-06.** Time-boxed spike: can native indexed traversal replace the
  retrieval selection/traversal with equivalent authorized results? Verdict
  recorded below; default is no change without proof (S4-07).
- **S4-07.** No read-mechanic replacement without conformance + benchmark
  equivalence. The helpers are additive; every existing test keeps passing
  unmodified, which is the proof that nothing was silently weakened.
- **G4-01.** Conditional on a reproducible general-purpose limitation found
  in the spike; expectation is no-op with justification.

## Acceptance checklist

- [x] Historical queries return equivalent authorized information.
- [x] Later evidence cannot leak into earlier knowledge horizons.
- [x] Unapproved or out-of-scope ontology releases remain inaccessible.
- [x] Incomplete selections fail explicitly.
- [x] No silent weakening of read-work, memory, deadline, or completeness guarantees.
- [x] Common workflows require materially fewer manually constructed objects.
