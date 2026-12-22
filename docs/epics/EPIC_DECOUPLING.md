# EPIC: Source-neutral documents, storage and context

Architectural prerequisite **#10** of [ONTO-KG #1](EPIC_ONTO_KG.md).
Shared implementation and the opt-in agent implementation (#9) are on `main`.
Backend: GestaltDB **0.17.0**, verified on LMDB.

## Execution status — update during delivery

Temporal follow-up (draft [#91](https://github.com/mylonasc/synirmos/pull/91)):
the [integration epic](../../EPIC_TEMPORAL_REASONING-v2.md) tracks #83 validation-only
plans and #90 remediation on `feature/temporal-improvements`. Native consistency
and structural diagnostics stay separate from proposal admissibility and review.
Exact v3/v4 replay passed. T1 now shares signed, typed projection across point
and range evaluation; proof parity and half-open denial boundaries verified.
Audited filter-only discovery is opt-in for repeated reads. Verified exact
parity, legacy fallback and index disagreement handling. Full locked gate:
1,233 library and 32 example tests passed, three optional skips, 93.08% coverage.
Integrated demo (`tests/test_temporal_story.py`) and #88 matching fixture passed:
150 chunks, median retrieval 0.7968 s; full gate now 1,234 library tests passed.
Named Horn scope (#83) passed the full gate (1,238 library tests, 93.05% coverage)
and v3/v4 reopen. Next: independent review on PR #91. #71 owns broader SLOs.

This section records the current capabilities and acceptance gaps. Use Git,
linked issues and PRs for delivery history, and the technical guides for operating
instructions.

| Track | Current capability | Remaining acceptance |
| --- | --- | --- |
| D0–D2 / #11–#13, closed | Neutral contracts; transactional writer; explicit capture and byte-mapped Markdown/plain-text chunking | Preserve provenance, capability parity and format boundaries in consumers |
| D3 / #14, closed | Pinned, scoped reads and source evidence; empty, in-memory and graph contexts | #7 owns selective reads; #17 verifies integration. A result limit is not a physical-work limit |
| D4 / #15 and #5, closed | Neutral extraction, verified evidence, and durable staging/review | Agent evaluation and runtime wiring: #9 |
| #2/#3, closed | Versioned ontology artifacts, v4 bundle publication, exact scoped reads, native compilation; frozen v3 reads | Full OWL/SHACL is out of scope |
| #48, closed | Completed ontology simplification track ([REFACTOR-ONTO](../../EPIC_REFACTOR_ONTO.md)): Stages 0–6 in #49–#55, hardening in #61/#64, superseding the earlier A–E simplification plan | Old Phase B2 (hierarchical retrieval expansion) was rejected in Stage 4; merged-class logical equivalence (old Phase C) remains optional and unimplemented |
| #4, closed | Scoped lexical/vector/hybrid candidates carry pinned record and generation IDs without reprojecting the graph | Performance testing is deferred separately to #71 |
| #6, closed | Reviewed reversible resolution and idempotent publication of independent supports | Published-fact retraction is tracked as technical debt in #81; #43 replay fix is merged |
| #7, closed | Opt-in candidate-first retrieval, exact ontology verification, selective graph reads and citations; lexical reference remains available | Cross-feature verification passed under #17 |
| #8, closed | Offline public-document walkthrough with citations, identity review, historical replay and policy changes | Fixtures are not real-model evaluation; live-model reruns require consent/cost limits |
| #9, closed | Explicitly configured chat-based JERE; optional local GLiNER also implements the neutral extractor interface | Agent evaluation remains opt-in; no live-model requirement |
| D5 / #16, closed / deferred | Frozen resumable document pages, versioned jobs, journal append and pure repository projections | Shared restart and budget recovery is deferred under technical debt #73; not a #17 blocker |
| D6 / #17, closed / [PR #74](https://github.com/mylonasc/synirmos/pull/74) | Both retrieval paths return byte-verified citations for reviewed claims, exclude proposed and later-known passages, and report missing evidence after idempotent replay; CI passed on Python 3.11–3.13. Post-merge verification on `main` re-ran the four `tests/test_integration.py` cases and the `D6_integration` notebook execution test | No performance or crash-recovery gate; #71 owns performance and #73 owns shared recovery |
| #71, deferred | Non-functional testing backlog for scoped search and cited retrieval | Opt-in benchmark harness and workload targets only when requested; not a gate for #4, #7, or #17 |
| #46, closed / [PR #68](https://github.com/mylonasc/synirmos/pull/68) | Bounded reference induction in 0.3.0: byte-grounded corpus proposals, optional same-pin graph context, explicit review and a new ontology release | No automatic indexed induction integration; external bulk onboarding and recurring scheduling are separate |

**Product scope.** The [project specification](../../PROJECT_SPEC.md) defines
Synirmos as a source-neutral layer for knowledge graph construction, hybrid
retrieval for agents and other applications, and reviewed ontology growth.
This epic covers the document and Git/GitHub specializations of that design.

**Entry points.** The [quickstart](../../examples/onto_kg/notebooks/00_quickstart.ipynb)
connects capture, extraction, review, identity, and cited retrieval. The
[documentation index](../README.md) links the contracts and current usage;
[KG Studio](../../apps/kg-studio/README.md) provides a local, review-only UI,
not canonical publication. The [induction guide](../ONTOLOGY_INDUCTION.md)
explains the proposal-to-release workflow. The
[benchmark review](../GESTALTDB_SCALE_REVIEW.md) states the limits of the LMDB
measurements; it does not certify production scale.

**Documentation acceptance.** Current guides describe supported behavior and
limitations. Changelogs, review findings, recorded benchmarks and completed
design records retain their historical scope. The documentation pass verified
local links, lint and formatting, and the offline notebook and repository
example suites (26 tests passed). Remaining implementation acceptance is
unchanged.

**Release 0.3.0.** The [PyPI release](https://pypi.org/project/synirmos/0.3.0/)
includes reviewed induction. The release gate passed (1,041 library tests,
one skipped, and installed-wheel smoke); the tracker audit also ran the 17
focused induction cases successfully.

**#43, merged in [PR #78](https://github.com/mylonasc/synirmos/pull/78):**
[Resolved mapping v3](../RESOLUTION.md)
keys domain edges by reviewed support. The resolved-only regression failed before
the fix and all six publication tests now pass, including unchanged history on
conflict and fresh-store replay. The full local gate passed: 1,086 library tests,
one opt-in skip, 93.67% coverage, 29 example tests and installed-wheel smoke.
**Milestone audit (#1):** #10 closed after 73 focused tests passed on `56235f8`.
The [final demo](../FINAL_DEMO.md) now compares a populated collection with
empty and graph contexts at one pin (0/2/15 nodes). Both fixture relations
survive the merge; the fake misclassifies Ada. See `D5_standalone_and_composed.ipynb`
for repository composition. The test and notebook passed locally (`c9779b8`).

**Release candidate:** [draft PR #79](https://github.com/mylonasc/synirmos/pull/79)
passed the locked local gate, artifact validation and Python 3.11–3.13 CI. Merging the version bump
to main triggers PyPI publication. Release review is separate from #36.

**#36, source projection implemented:** the repository preview cleans and
truncates docstrings at 1,000 characters. Parser v3 records AST byte coordinates
over verified frozen blobs instead. The 35 focused tests passed, including
Unicode, CRLF, BOM, repeated text and capture limits. Adjacent string literals
are refused because their interiors do not have a single byte range.
Combined-run and publication tests passed (10 cases). Three different horizons
survive for commit, PR and docstring. Scoped evidence quotes match the original
Python bytes after extraction, review and publication. The full local gate
passed: 1,090 library tests, one opt-in skip, 93.70% coverage, 29 example tests
including D5 and the final demo, build and installed-wheel smoke.

**Next review:** 0.4.0 is released; [PR #79](https://github.com/mylonasc/synirmos/pull/79)
and [PR #80](https://github.com/mylonasc/synirmos/pull/80) are merged, and
`onto-kg-feature` is synced with `main`. Published-fact retraction is deferred
under technical debt #81; shared crash recovery (#16) is deferred under
technical debt #73. Do not start [#71](https://github.com/mylonasc/synirmos/issues/71),
tuning, or new configuration until explicitly requested.

**#4/#7 implementation:** the [system map](../ISSUE_4_SCOPE.md) separates
candidate ranking from selective graph reads and cited traversal. Functional
checks cover no whole-graph reprojection or read on the query path, changed
grants and retired generations, legacy and bundled policy, historical replay,
an approved policy flip, original quotes, and explicit version mismatch.
The full local gate passed: 1,046 library tests, one skipped, 29 example tests,
93.19% coverage, and installed-wheel smoke. The offline indexed example
produces a cited quote without a live model.
The [quickstart](../../examples/onto_kg/notebooks/00_quickstart.ipynb) also
demonstrates #4/#7 on its reviewed example: rank passages, follow the approved
relationship, and verify the original quote. All 19 notebook execution checks
pass with `rag`; a separate core-only run confirms that the optional section
skips cleanly without LanceDB. [PR #70](https://github.com/mylonasc/synirmos/pull/70)
is merged and its Python 3.11–3.13 quality checks passed.

**Tracked debt:** #19 remote-authoritative Git capture; #20 provider-neutral
repository consumers; #81 published-fact retraction. See the
[correctness review register](../reviews/PR23_CORRECTNESS_REVIEW.md) for remaining
review issues. Debt does not waive slice acceptance.

## 1. Purpose and scope

Standalone documents and captured repository text share capture, parsing,
chunking, scoped context, extraction, validation, resolution, review, temporal
persistence and cited retrieval. Documents never require fabricated repositories.
Context providers are independently usable without an agent or real model.

Deliver documents and Git/GitHub composition, not new hosting providers, full
OWL/SHACL, autonomous publication, a second graph engine or every item in the
[repository refactoring roadmap](../REFACTORING_PLAN.md). Untracked
`ref_ontokg_files/` is reference material, not a runtime/package dependency.

## 2. Architecture and ownership

```text
explicit text/bytes/files       captured repository text
          |                         | pure projections
          +------------+------------+
                       v
             immutable document revisions
                       v
             pure parsing -> byte-mapped chunks
                       v
                ExtractionSubject
                       |
approved release -> schema/profile    scoped reader -> context/exposure
                       +--------------------+
                                            v
                                  Extractor proposes
                                            v
                         validation -> staging/review -> resolution
                                            v
                               approved publication composer
                                            v
                             mappers -> neutral writer -> GestaltDB
                                            v
                             pinned policy-driven cited retrieval
```

| Owner | Responsibility | Must not own |
| --- | --- | --- |
| `sources/` | Explicit capture and pure captured-text projections | Extraction, hidden crawling, ontology decisions |
| `parsing/` | Structure, original-byte maps, deterministic chunking | Git traversal, DB handles, models, target-code execution |
| `context/` | Read/select through neutral scoped ports | Authorization issuance, graph mutation, handle lifetime |
| `processing/agentic/` (opt-in, #9) | Model/tool loop; unapproved proposals | Canonical IDs, lossy predicate folding, publication |
| `extraction/`, `staging/`, `resolution/` | Admissibility, durable review, conservative identity | Treating schema conformity as factual truth |
| `storage/` | Profiles, mappings, native transactions/history/index readiness | Source acquisition or merge approval |
| `runtime/` | Inject resources/policy/budgets; compose replay and publication | A monolithic universal context object |

## 3. Identity, evidence and time

- Logical document identity is source/native-key qualified, independent of
  collection membership. Equal bytes may share artifacts, never access rights.
- Keep document, revision, content, parse artifact, chunk content/occurrence,
  mention, canonical entity, statement, assertion support and run identities
  distinct. Chunk ordinal and normalized names are not canonical identity.
- Original immutable bytes and half-open byte spans are authoritative. Preserve
  Unicode, CRLF, BOM, repeated text and overlap mappings; never recover provenance
  with ambiguous substring lookup or loader metadata.
- Source validity, observation, justified information horizon and DB commit time
  are independent. Old validity does not justify old knowledge. Readers select
  the eligible historical winner, not merely filter today's latest value.
- Retry identity excludes incidental run IDs; changed payload under the same key
  conflicts. Deliberate new analysis/configuration needs a new versioned identity.
- Distinct supports and positive/negative claims remain distinct. Names,
  embeddings and native scoped equality are signals, not physical merge authority.

Specifications: [documents](../DOCUMENT_CONTRACTS.md),
[graph/context](../GRAPH_CONTEXT_CONTRACTS.md),
[extraction](../EXTRACTION_CONTRACTS.md).

## 4. Storage and scoped reads

Use GestaltDB's native transactions, temporal history and authenticated MVCC
views, not a parallel temporal engine. Bounded neutral batches publish history
and current projections atomically on LMDB. An external journal is a separate
durability boundary recovered through idempotent replay.

Compose immutable profiles deterministically; reject vocabulary, mapping and
reserved-property conflicts. Profile changes produce reviewed migration/index
plans, not automatic data conversion. Writers establish index readiness;
scoped readers never repair indexes or silently fall back to current data.

Runtime issues finite grants and adapter-issued pins, intersects requested
scope, owns bounded sessions and closes them on all paths. Readers enforce
collection/source/approval/time scope on entities, endpoints and evidence before
ranking. Dependency-closed pages and receipts bind exact selection/provider/pin
identity. Deserializing a grant, receipt or pin does not authenticate authority.

Output caps are not physical-work, RSS or deadline guarantees. Native physical
usage is unknown where unmeasured; unsupported requested guarantees fail before
session work. See [readers](../CONTEXT_READERS.md),
[storage](../STORAGE_PROFILES.md) and the [scale review](../GESTALTDB_SCALE_REVIEW.md).

## 5. Ontology, extraction and publication

New releases use immutable v4 bundles with exact native compilation bindings;
activation is last. Scoped loading verifies the approved bundle under the same
pin as retrieval. The frozen v3 member reader preserves historical pins; see
[ontology persistence](../ONTOLOGY_PERSISTENCE.md).

Closed-vocabulary extraction validation is separate from native entailment.
Multiple allowed domains/ranges are alternatives, not several conjunctive
native axioms. Compile the supported logical subset through GestaltDB and record
extraction-only constraints explicitly.

`allowlist_for_schema`, `profile_for_schema` and `propose_and_validate` connect
schemas to any neutral `Extractor`. The runner verifies returned lineage and
validates the proposal; hosts must verify source/access/schema before dispatch.
The agent proposes only. Byte/schema validation, durable review and canonical
resolution remain outside its tool loop. `publish_approved` revalidates approved
staged candidates and preserves evidence, polarity, review and support identity.

`CapitalizedMentionFake` is a test fixture, not a semantic extractor. The
opt-in JERE provider uses LangChain `create_agent` and `StructuredTool`; its
offline integration exercises the provider through review and publication, not
real-model quality or production scheduling.

## 6. Runtime, migration and verification

Standalone document runs have separate configuration, frozen source pages and
explicit continuation/status/gaps. Pure commit-message, work-item-body and
repository-path projections preserve origin identity and source horizons without
fetching. Shared recovery across composed runs remains #16 acceptance.

Prefer one more capable neutral replacement over parallel legacy paths. Document
breaking versions; never reinterpret persisted hashes/envelopes or destructively
convert user stores. Use trusted recapture/reprojection into separately selected
stores. Live handles/models/providers never belong in serializable jobs.

Each slice includes code, focused tests, migration notes and an executable
example. Run `uv run python scripts/check.py` for lint/format, 90% coverage,
example/notebook regressions, metrics, build and installed-wheel checks. Keep
isolation, evidence, corrections/replay and resource-lifetime failures explicit.

## 7. Scope ownership and design decisions

| Owner | Required outcome / boundary |
| --- | --- |
| #10 / D0–D6 | Shared source-neutral contracts, storage/context/runtime and integration gates |
| #2 | Registry, artifact round-trips, collision/merge consistency, immutable releases; seed is optional example vocabulary |
| #3 | Exact immutable persistence, selected native compilation, linked bindings and horizon-safe release reads |
| #4 | Lexical content/occurrence graph and scoped, generation-qualified ranked candidates without a full graph read |
| #5 | Dynamic schema IDs, evidence/endpoint validation, persisted candidates/gaps/reviews; mapper owns writes |
| #6 | Qualified conservative resolution, reviewed reversible merges, distinct supports and idempotent publication; published-fact retraction is deferred to #81 |
| #7 | Approved same-pin ontology policy, selective graph hydration and scoped retrieval/citations |
| #8 | Sole final public-document demonstration; licensing, context comparisons, cited answers and measured findings |
| #9 | JERE prompts, tools, model plumbing, exposure adapter, evaluation and agent runtime wiring |
| Refactoring P1/P4/P5 | Only document-relevant seams here; full provider/Git/language migration stays separately scoped |

No full OWL/SHACL, new hosting providers or autonomous publication. Do not add
whole-tracker #9 blockers or treat backend optional features as integrated merely
because they exist. Define workload/SLO targets before claiming scale readiness.

## 8. Slice acceptance

These requirements remain in force; closed tracker status is not a replacement
for evidence. Notebook paths are under `examples/onto_kg/notebooks/`.

| Slice | Acceptance | Executable example |
| --- | --- | --- |
| D0 | Qualified identity/collision and multi-origin/collection tests; independent UTC/time semantics; immutable JSON round-trips; recursive import boundaries; scope/approval/session ownership; logical vs physical limits | `D0_contracts.ipynb` |
| D1 | Repository capability parity on neutral storage; arbitrary non-repository profiles; conflict/provenance checks; bounded native record/byte batches; LMDB history/current rollback; correction/retraction/idempotent replay; explicit indexes; commit-growth measurement | `D1_graph_profiles.ipynb` |
| D2 | Explicit bounded text/bytes/file capture; symlink/decoding/limit cases; shared Markdown capability parity and plain text; Unicode/CRLF/BOM/repeated-text maps; deterministic chunking/cache invalidation; no hidden I/O or execution; bounded batches and byte-growth reporting | `D2_text_sources.ipynb` |
| D3 | Model-free empty/in-memory/backend conformance; future-invisible/older-wins; endpoint/evidence/collection/approval filtering; staged excluded; truncation vs empty; cache identity; pinned concurrent writes; session reuse/close, index checks and honest work instrumentation | `D3_context_providers.ipynb` |
| D4 | Same extraction API for standalone/repository text; interchangeable contexts; supplied Person/Organization/custom predicates; fake-model grounding/cache tests; rejected-never-written; explicit legacy-schema migration | `D4_extraction_profiles.ipynb` |
| D5 | No-DB extraction and indexed standalone/composed runs; preserved PR/commit identities/horizons; pure projections including source-mapped Python docstrings (#36); shared restart and budget recovery deferred under #73; versioned jobs/replay; journal prefix integrity and nonquadratic append characterization | `D5_standalone_and_composed.ipynb` |
| D6 | Synthetic ontology-guided indexing/resolution/replay/scoped retrieval; repository parity; no staged/future leakage; installed-wheel and CI notebook execution; accurate migration/API docs and verified backend scope | `D6_integration.ipynb` |

The deferred #71 performance harness can vary cold/warm reads, corpus growth,
graph degree, scope selectivity, payload sizes and concurrency. It must report
measured work separately from unknowns and limit any claims to the measured
backend and workload. No performance threshold is part of D6 acceptance.

#8 additionally requires a clearly licensed, revision/hash-pinned public corpus,
selection rationale and competency questions; ontology approval through cited
answers; empty/collection/graph context comparisons and repository-text
projection; constraint rejection and approved policy change; separate extraction,
resolution and retrieval measurements; reproducible offline path with labeled
fakes/recordings. Live-model reruns require consent/cost limits, and unavailable
live validation must be reported honestly.

## 9. Dependencies and completion

| Slice / issue | Completion prerequisites |
| --- | --- |
| D0 / #11 | Baseline |
| D1 / #12; D2 / #13 | #11 (independent of each other) |
| D3 / #14 | #11, #12 |
| #3 ontology persistence | #2, #12, #14 |
| #4 lexical/embeddings | #12, #13 |
| D4 / #15 | #11, #13, #14 and the #9 prototype, not tracker closure |
| #5 extraction/staging | #3, #4, #15 |
| #6 resolution/publication | #5 |
| D5 / #16 | #12, #13, #14, #15 |
| #7 retrieval | #3, #4, #6, #14 |
| D6 / #17 | #7; #16 recovery is deferred under #73 |
| #8 final demonstration | #2–#7, #17 |

These are completion gates, not a ban on independent preparation. #1 owns
#2–#8 and architectural child #10; #10 owns #11–#15 and #17. #73 owns deferred
#16. #9 is related, not a
whole-tracker blocker. Do not block a parent on itself or merge either feature
branch automatically.

Completion means documents are independently capturable, parsable, extractable,
indexable and queryable through interchangeable scoped contexts; repository
evidence composes through the same seams; and #8 demonstrates traceable results.
It does not mean every refactoring, governance or optional backend capability
has shipped.
