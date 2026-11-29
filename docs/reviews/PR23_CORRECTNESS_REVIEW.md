# PR #23 correctness review register

**PR #23 merged as a foundation checkpoint on 2026-11-29; repair coverage is
not approval and the findings below remain open until their terms are met.**
The initial review examined `772eea4297878386fda997b9e3269e89bfb12f40`
on 2026-11-29 and required changes. Current implementation and unfinished slice
acceptance are summarized in the [execution status](../epics/EPIC_DECOUPLING.md).

This register keeps finding IDs, correction requirements and regression evidence.
The [original review](https://github.com/mylonasc/synirmos/blob/d75522c/docs/reviews/PR23_CORRECTNESS_REVIEW.md)
preserves the detailed failure descriptions and original locations. Those line
numbers and initial failure counts do not describe the repaired head.

## Current verification baseline

- Latest recorded full gates at `b5be279`: **859 library tests, 94.18% coverage**,
  three repository-example checks, 16 notebook checks, lint/format, metrics,
  build and installed-wheel smoke passed.
- Persistent independent probes last passed **15/15**. They are outside default
  CI collection and cover a subset of findings; ordinary tests cover repairs.
- The initial green suite missed these failures. Passing either suite alone
  cannot establish complete acceptance, real-model quality or merge readiness.

Run the independent probes from the repository root:

```bash
PYTHONPATH=.:src TMPDIR=/tmp/opencode uv run pytest docs/reviews/pr23_regressions.py -q --tb=short
```

## Findings and repair evidence

All paths below are relative to `tests/`. “Covered” means implementation and
regression coverage exist on the feature branch, not that the PR is approved.

| Finding | Required behavior / current repair | Evidence |
| --- | --- | --- |
| R1 — pinned reads | Covered: owned native MVCC/authenticated history; exact v2 adapter-issued pins, including empty prefix; historical IDs survive current deletion | `test_read_sessions.py`, `test_context.py` |
| R2 — source-horizon retractions | Covered: authenticated audit timing/visibility determines eligibility, separately from commit order | `test_read_sessions.py` |
| R3 — honest physical budgets | Covered: unsupported native candidate/byte/RSS/deadline ceilings refused before session work; unknown usage remains `None`; reference retrieval uses one admitted context | `test_read_sessions.py`, `test_retrieval_policy.py` |
| R4 — evidence closure | Covered: dependency-closed pages and scoped neutral evidence mapping; unavailable evidence yields gaps and excludes dependents | `test_context_paging.py`, `test_context.py` |
| R5 — continuation | Covered: only remaining groups on final page; bounded selection/provider/payload-bound cursor | `test_context_paging.py` |
| R6 — exact ontology release | Covered: immutable v3 artifact/member manifest, compilation binding, activation last and exact same-pin loading; no mixed/truncated fallback | `test_ontology_releases.py`, `test_ontology_persistence.py`, `test_retrieval_policy.py` |
| R7 — policy authority | Covered: trusted ontology-context provider verifies approved complete release/native binding on borrowed reader's exact pin; arbitrary `release=` removed | `test_retrieval_policy.py` |
| R8 — name-based identity | Covered: qualified mention identity; names are candidate signals only, reviewed physical merges | `test_resolution.py` |
| R9 — failed journal writes | Covered: dedup state commits after flush/fsync; failed append rolls back or poisons handle | `test_journal_failures.py` |
| R10 — dropped capture pages | Covered: explicit status/gaps/continuation and source/config-bound run tokens. Shared runtime spending recovery remains #16 | `test_document_run_paging.py` |
| R11 — job path escape | Covered: strict v2 envelope, hashed opaque filenames, descriptor-anchored symlink refusal, atomic no-overwrite publication | `test_document_jobs.py` |
| R12 — ambiguous quote offsets | Covered: explicit test fake uses saved match coordinates for overlapping names/Unicode/BOM/CRLF; not semantic extraction evidence | `test_fake_evidence_offsets.py` |
| R13 — reviewed/cited vertical | Covered: schema/byte validation, durable review, qualified resolution, support/evidence/polarity-preserving approved publication and real citations. Actual combined JERE execution remains unproven | `test_guided_extraction.py`, `test_publication.py`, `test_retrieval_policy.py` |
| R14 — placeholder demos | Executed vertical, policy flip, cited competency answers and old-pin replay replace placeholder output; workload/final acceptance remains #17/#8 | `test_final_demo.py`, `test_integration.py`, notebooks 05/06/D6 |
| R15 — merge consistency | Covered: class merge rewrites dependent parent/domain/range references and validates releases | `test_ontology_artifact.py`, `test_ontology_compilation.py` |
| R16 — inherited constraints | Covered: immutable schema v2 shares finite admissibility semantics; native compilation has explicit exact bindings | `test_ontology_compilation.py` |
| R17 — memory temporal winners | Covered: eligible winner selection precedes querying; conflicting equal-time versions fail explicitly | `test_context_paging.py` |
| R18 — unmerge aliases | Covered: home mentions/pointers retain aliases, reversible reviewed nested/independent merges and restart snapshots | `test_resolution.py` |
| R19 — staging identity | Covered: operation/payload identity excludes incidental run IDs; merged run lineage, bounded paging, integrity checks and guarded durable reviews | `test_guided_extraction.py` |
| R20 — same-size journal rewrites | Covered under trusted local single-writer assumptions: descriptor/stat continuity plus validated reopen, without per-append full-prefix rereads | `test_journal_failures.py` |
| R21 — silent partial top-k | Covered: explicit admitted/complete outcomes; full index/scope/snapshot/deletion strategy remains #4/#29 | `test_lexical_embeddings.py` |
| R22 — false cosine | Covered: true cosine; zero-vector/dimension failures explicit | `test_lexical_embeddings.py` |
| R23 — fabricated model identity | Covered: caller-supplied stored embedding model identity; anonymous vectors refused | `test_lexical_embeddings.py` |
| R24 — self-alias collision | Covered: typed-owner collision checks permit own aliases and reject cross-owner conflicts | `test_ontology_artifact.py` |
| R25 — provider receipt identity | Covered: selector and borrowed reader artifacts both bind receipts/cursors | `test_context_paging.py` |

## Remaining acceptance and review boundaries

- **#16:** composed execution must persist shared budget/continuation state across
  failures, restart and duplicate delivery; safe job files alone are not execution.
- **#17:** complete cold/warm workload matrix and declared targets. Page/result
  caps do not establish upstream streaming or hard physical-memory/work bounds.
- **#4/#7:** ANN/index/model/snapshot/access/deletion strategy and retrieval
  quality/cost metrics remain incomplete (#29).
- **#6:** retract already-published supports/facts without destroying independent
  evidence or historical answers.
- **#8:** reconcile final-demo acceptance after prerequisites; fake extraction and
  hash embeddings establish no real-model/semantic quality.
- **JERE:** neutral contracts and source inspection align the branches;
  `tests/test_jere_publication.py` and `07_jere_to_kg.ipynb` now execute a
  scripted provider → validation → review → publication pipeline offline. That is
  fixture evidence, not real-model quality or default runtime wiring.

Review debts remain open until their terms are met; PR #23 merging did not close
them. The register does not close issues, waive correctness, authorize data
conversion or merge either feature branch.
