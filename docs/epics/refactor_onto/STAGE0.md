# Stage 0 — Architecture baseline and conformance suite

Parent epic: [`EPIC_REFACTOR_ONTO.md`](../../../EPIC_REFACTOR_ONTO.md) (#48).
Stage issue: **#49**. This directory is the execution record for Stage 0; the
epic remains the source of scope and acceptance.

**Status:** Complete under [#48](../../../EPIC_REFACTOR_ONTO.md).

Architecture inventory, baseline measurements, and conformance fixtures. No runtime change belongs to this stage.

## Recorded delivery evidence

Updated 2026-11-30. The work and measurements below describe this stage.

**Completed**

- Stage trackers and GitHub labels exist in Synirmos and GestaltDB; see the
  cross-links on #49.
- Repository reconnaissance of the Synirmos ontology/knowledge stack and the
  installed GestaltDB **0.17.0** capability surface.
- `INV-01` responsibility/duplication matrix.
- `INV-02` canonical-representation ADR (proposed recommendation).
- `INV-03` semantic mapping and unsupported-feature policy.
- `INV-04` artifact/versioning specification.
- `INV-05` persistence ADR with a benchmark plan.
- `INV-06` delegation matrix and documented substrate gaps.
- `S0-01` public lifecycle workflows.
- `S0-03` GestaltDB capability baseline.
- `S0-06` complexity/performance baseline, API-step and correctness baseline
  (`S0-06_BASELINE.md` + `scripts/ontology_baseline.py`), including interrupted
  publication and the 1 MiB single-record boundary.
- `S0-05` baseline conformance suite (`tests/test_ontology_conformance.py`):
  17 tests mapping the ten required invariant areas; passing.
- Fast gates green: `ruff check`, `ruff format --check`, `pytest tests/ -q`
  (954 passed, 2 pre-existing env-dependent skips).
- Full gate green: `uv run python scripts/check.py` — 93.56% coverage
  (floor 90%), example regressions, metrics, build and installed-wheel smoke.

**Remaining**

- Reconcile the epic's INV/Stage 0 text and issue #49 with the decisions below.
- Do not close #49 until that reconciliation is posted.

## Deliverable map

| Task | Deliverable | Status |
| --- | --- | --- |
| S0-01 | [`S0-01_LIFECYCLE.md`](S0-01_LIFECYCLE.md) | written |
| S0-02 | folded into [`INV-01_RESPONSIBILITY_MATRIX.md`](INV-01_RESPONSIBILITY_MATRIX.md) | written |
| S0-03 | [`S0-03_GESTALTDB_CAPABILITIES.md`](S0-03_GESTALTDB_CAPABILITIES.md) | written |
| S0-04 / INV-01 | [`INV-01_RESPONSIBILITY_MATRIX.md`](INV-01_RESPONSIBILITY_MATRIX.md) | written |
| S0-04 / INV-02 | [`INV-02_CANONICAL_REPRESENTATION_ADR.md`](INV-02_CANONICAL_REPRESENTATION_ADR.md) | proposed |
| S0-04 / INV-03 | [`INV-03_SEMANTIC_MAPPING.md`](INV-03_SEMANTIC_MAPPING.md) | written |
| S0-04 / INV-04 | [`INV-04_ARTIFACT_VERSIONING.md`](INV-04_ARTIFACT_VERSIONING.md) | written |
| S0-04 / INV-05 | [`INV-05_PERSISTENCE_ADR.md`](INV-05_PERSISTENCE_ADR.md) | proposed |
| S0-04 / INV-06 | [`INV-06_DELEGATION_MATRIX.md`](INV-06_DELEGATION_MATRIX.md) | written |
| S0-05 | `tests/test_ontology_conformance.py` | written (16 tests, passing) |
| S0-06 | [`S0-06_BASELINE.md`](S0-06_BASELINE.md) + `scripts/ontology_baseline.py` | written + measured |

## Conformance coverage map

The epic requires ten invariant areas. Each is covered by existing tests and/or
the Stage 0 conformance suite. The suite deliberately reuses the same fixtures
as the feature tests instead of freezing incidental shapes.

| Invariant | Primary tests |
| --- | --- |
| Exact ontology round-trips | `test_ontology_artifact.py`, `test_ontology_persistence.py`, conformance: artifact JSON/TOML and persisted release equality |
| Hierarchy and constraint semantics | `test_ontology_compilation.py`, `test_ontology.py`, conformance: subclass closure, inherited alternatives, native singleton axioms |
| Aliases, merges, deprecation, version identity | `test_ontology.py`, `test_ontology_compilation.py`, conformance: alias lookup, merge rewrite, deprecation release, fingerprint identity |
| Repeated and conflicting publications | `test_ontology_releases.py`, conformance: idempotent replay, divergent reuse rejected |
| Interrupted/incomplete publication | `test_ontology_releases.py`, conformance: missing activation/member stays inactive |
| Missing/mutated/tampered artifacts | `test_ontology_artifact.py`, `test_ontology_releases.py`, conformance: fingerprint and member tamper |
| Historical selection and horizons | `test_ontology_persistence.py`, `test_read_sessions.py`, conformance: pin selects old release, future horizon hidden |
| Approval and authorization boundaries | `test_ontology_releases.py`, `test_context.py`, conformance: proposed release not policy, scope mismatch rejected |
| Evidence and citation fidelity | `test_read_sessions.py`, `test_retrieval.py`, conformance: evidence span/version preserved, missing evidence incomplete |
| Inferred versus observed assertions | `test_ontology_compilation.py`, `test_retrieval.py`, conformance: native entailment never becomes an approved extraction assertion |

## Decisions and open questions

ADRs here are **proposals with evidence**, not silently accepted decisions.
Open questions that need a reviewed decision before Stage 2/3 are listed in
each ADR and summarized here:

1. **Canonical representation (INV-02).** Recommend a versioned canonical
   ontology document (RDF semantic declarations plus a separate application
   policy artifact) with a lossless `onto:*` projection. Open: exact RDF
   dialect/profile, whether the application policy is a sibling RDF graph or a
   JSON/TOML manifest, and how aliases/lifecycle metadata survive third-party
   RDF round-trips.
2. **Semantic delegation (INV-03/INV-06).** GestaltDB's `gestalt-core-v1`
   fragment can own hierarchy, singleton domain/range and positive Datalog
   entailment. Synirmos must retain disjunctive alternatives, closed-world
   extraction admissibility, approval and source horizons. Open: whether SHACL
   is worth a dependency for authoring-time checks.
3. **Persistence (INV-05).** Recommend canonical artifact + verified activation,
   with member graph records retained only while query/history requirements
   prove they are needed. Open: exact reconstruction benchmark thresholds and
   whether any in-tree consumer queries class/property nodes directly.
4. **Versioning (INV-04).** Current v3 fingerprints semantic content, not source
   bytes or a complete bundle. Open: adopt W3C RDFC-1.0 for RDF releases,
   separate source/semantic/bundle hashes, and where lifecycle metadata lives.

## Acceptance checklist

- [x] Current lifecycle, responsibilities and GestaltDB capabilities documented.
- [x] INV-01..INV-06 recorded, with delegation boundaries and open questions.
- [x] Conformance suite covers all ten invariant areas.
- [x] All existing relevant tests pass.
- [x] Complexity/performance baseline measured and recorded.
- [x] No behavior-changing refactor in this stage.
