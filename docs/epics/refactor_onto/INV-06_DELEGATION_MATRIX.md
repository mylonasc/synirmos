# INV-06 — Native temporal and epistemic delegation matrix

**Status:** complete. **Task:** S0-04 / INV-06.
**Backend:** GestaltDB **0.17.0** (`gestaltdb/history.py`, `readview.py`,
`epistemic.py`, `ontology/`).

This matrix says what Synirmos may delegate to GestaltDB, what it must retain,
and how each delegation is proven. "Delegate" never means "drop the guarantee";
it means use the native primitive behind the existing neutral port.

## Matrix

| Mechanism | GestaltDB capability | Synirmos today | Decision | Equivalence / gap |
| --- | --- | --- | --- | --- |
| Commit history | `TemporalHistory.iter_temporal_commits`, `get_temporal_commit` | `PinnedReadSession` / `through_commit` | **Delegate** | Pin replay tests already compare native commits. |
| Historical read view | `GraphReadView` / read provenance tokens | `GestaltScopedReader`, `SnapshotPin` | **Delegate primitives, retain scope** | Scope/approval filtering is Synirmos; native view has no application grants. |
| Valid time | node/edge/claim `valid_time` | `RevisionTiming.valid` | **Delegate storage, retain mapping** | Synirmos maps source validity into native timing. |
| System/commit time | native commit clock | `observed_at` | **Retain distinction** | Commit time ≠ source observation time (gap G1). |
| Corrections/retractions | claim polarity + supersession | `ApprovalStatus`, write intents | **Delegate mechanics** | Application approval and review are Synirmos. |
| 4-valued claims | `ClaimStatus` (`supported/refuted/both/unknown`) | not used for ontology policy | **Delegate selectively** | Does not encode Synirmos evidence/approval; see G4. |
| Hierarchy expansion | `TypeHierarchy`/`RelationHierarchy` | `registry.subclasses_of`, `compile_schema` | **Delegate persisted expansion; retain pure authoring helper** | Must agree on active-only and cycle behavior. |
| Ontology compilation | `compile_ontology`, positive Datalog, origins | `NativeOntologyCompiler` | **Delegate** | Alternatives must stay extraction-only (INV-03). |
| Batch writing | native transactions + Synirmos `iter_write_batches` | bounded neutral writer | **Delegate transaction; retain batching/completeness** | Activation is Synirmos (G5). |
| Snapshot isolation | native MVCC snapshot | `SnapshotPin` | **Delegate** | Pin tampering is detected by Synirmos (tested). |
| Record/version identity | native `version_id` | neutral `VersionIntent`/records | **Delegate storage identity** | Synirmos keeps content/occurrence identity separate. |

## Gaps that delegation does **not** cover

These are the guarantees the epic explicitly calls out. Each must stay in
Synirmos or be added to GestaltDB through a general-purpose capability.

### G1 — Source observation time vs commit time

GestaltDB's commit clock records when a write became durable. It does not record
when the source was observed or what information was available then. Synirmos
keeps `RevisionTiming.observed_at` and `info_horizon` and rejects a horizon
beyond observation (`core/temporal.py`). **Gap:** no native info-horizon index.

### G2 — Evidence availability before a historical query

A historical read can surface a record whose evidence was never available at
that horizon, or whose evidence was later retracted. Synirmos filters evidence
consistently and reports missing evidence as incomplete
(`test_missing_graph_evidence_is_incomplete_not_silently_dropped`). **Gap:** no
native "evidence available as of" index.

### G3 — Application authorization and approval

GestaltDB has no principal/collection/approval model. Synirmos enforces
`WritePolicy`, `ScopeGrant`, `Visibility.approval` and release approval. **Gap:**
must not be delegated.

### G4 — Exact citations and evidence spans

Native claims/edges carry values, not document byte spans. Synirmos
`EvidenceRecord.span` + `SourceSpan` and retrieval citations carry exact scoped
quotes/spans/native versions. **Gap:** evidence spans are application data.

### G5 — Trusted ontology selection

GestaltDB can store ontology artifacts but does not choose an approved release
for a scope, nor prevent an ambiguous active release. Synirmos
`ApprovedOntologyContext` + `load_active_release` enforce exact pin/approval/
horizon. **Gap:** no native scoped ontology-release selection.

### G6 — Observed vs inferred separation

Native Datalog produces entailments with `origins`, but an entailment is not an
approved observation or extraction proposal. Synirmos keeps extraction
admissibility, approval and assertion publication separate; the compiler records
`extraction_only_constraints` and never treats native inference as approval.
**Gap:** no single native flag that means "observed, not inferred, and approved".

## Delegation rules

1. Delegate only generic graph/history/reasoning mechanics behind a neutral
   port; never let a native type leak into core contracts.
2. Keep source horizons, evidence, approval and release selection in Synirmos.
3. Prove equivalence with tests before removing a Synirmos path; record the
   exact GestaltDB version.
4. If a gap needs a backend change, request a general-purpose API (G3 in the
   epic), not a Synirmos-specific database feature.
5. A native inference never becomes an approved assertion without the normal
   validation/publication path.

## Equivalence tests

| Delegation | Test evidence |
| --- | --- |
| Commit pin / replay | `test_read_sessions.py` pin replay, tamper, future-commit rejection |
| Historical horizons | `test_later_retractions_apply_only_at_justified_horizon_and_validity`, conformance horizon tests |
| Hierarchy/entailment | `test_native_compiler_executes_hierarchy_and_singleton_axioms_with_origins` |
| Corrections/retractions | `test_pinned_and_reopened_edges_survive_current_projection_deletion` |
| Evidence completeness | `test_missing_graph_evidence_is_incomplete_not_silently_dropped` |
| Observed vs inferred | `test_native_entailment_is_not_extraction_approval` (conformance) |

## Open questions

1. Should GestaltDB add a native info-horizon/observation-time field, or is the
   application mapping sufficient?
2. Can native claim status replace any Synirmos approval logic without losing
   review/authorization semantics? (Recommendation: no, for now.)
3. Which hierarchy expansion should retrieval use: native `TypeHierarchy` or the
   release projection? They must agree before one is removed.
