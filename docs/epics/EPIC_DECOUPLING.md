# EPIC: Source-neutral documents, storage and context

Architectural prerequisite **#10** of [ONTO-KG #1](EPIC_ONTO_KG.md).
Shared implementation and the opt-in agent implementation (#9) are on `main`.
Backend: GestaltDB **0.17.0**, verified on LMDB.

## Execution status — update during delivery

Updated 2026-11-29. This is the current progress record, not a changelog.
Keep completed capabilities, remaining acceptance, evidence and the next action
here; use Git history and issue/PR discussions for checkpoint chronology.

**Delivery:** D0/D1, the document-first foundation (PR #23), and the opt-in
JERE provider (PR #39) are on `main`. The README leads with source-neutral KG
construction and cited retrieval; repository and SDLC analysis is a specialization.
Production JERE wiring and evaluation remain under [#9](EPIC_JERE.md), and
shared composed recovery (#16) and the parent epics remain open.

**Quickstart:** [`00_quickstart.ipynb`](../../examples/onto_kg/notebooks/00_quickstart.ipynb)
maps the library's capabilities and demonstrates capture through reviewed
publication and cited historical reads on a temporary store. It uses an explicit
test double, not a real-model evaluation. Linked from the public documentation
and covered by offline notebook execution (21 example tests passed, one optional
LanceDB test skipped; lint and format checks passed). Next: review the quickstart
with the existing ONTO-KG walkthroughs; no change to feature acceptance.

**Ontology refactor (#48 — complete 2026-11-30):** Stages 0–6 merged through
PR #63 (merge `4cd0986`), including the #61/#64 review fixes (durable reopen,
exact release verification, source-qualified revision evidence, explicit
observation/publication clocks, verified pre-#62 v4 reads, canonical document
validation). Full release gate green on the merge: 1,023 tests passed,
2 skipped, 93.38% coverage; examples, build and installed-wheel smoke passed.
Issues #49–#55, #61, #64 closed. GestaltDB conditional mirrors #546–#548 never
triggered (stages completed on released 0.17.0 with no new native APIs);
G6-01 recorded as docs-only no-op (gestaltdb#549). Note: the PyPI publish step
on the 0.2.0 version-bump merge failed on missing PyPI trusted-publisher
configuration (`invalid-publisher`) — a maintainer-side PyPI setting, not a
code or gate failure. The version bump itself validated (`detect` reports
`release=true, version=0.2.0`; distributions built and verified).

**JERE walkthrough (#9, PR #39):** `07_jere_to_kg.ipynb` runs the actual provider
with scripted replies, stages and explicitly approves a fictional relation,
and verifies the published triple and source quote in a temporary LMDB graph.
The walkthrough renders the approved pinned read with GestaltDB’s offline
visualizer; it does not query the graph from the viewer. Real-model evaluation
and worker/restart integration remain open.

**Model-free GLiNER2.5 proposer (`gliner-extractor` branch, PR pending):**
`extraction.gliner.GlinerExtractor` implements the same port with a local
open-weight GLiNER2.5 boundary checkpoint: one backend call per operation,
collision-checked ontology-ID→label projection, closed output (off-schema
labels dropped, never mapped), character-offset-to-byte-span grounding and
deterministic budget abstention with no backend call. Optional `gliner` extra
keeps torch out of the core install; the module never imports torch at import
time. Conformance is pinned offline by an injected stub backend; the real 74M
`fastino/gliner2.5-small-v1` checkpoint test is opt-in (`model` marker plus
`SYNIRMOS_MODEL_TESTS=1`) and CPU-pinned — GPU support is planned (device
`auto`, CUDA-only fp16 `quantize`) but unverified on this machine. Notebook
`08_gliner_extractor.ipynb` runs the real 74M checkpoint on CPU; where the
extra is absent it prints install guidance instead of simulating a model run,
keeping the offline notebook gate hermetic. This closes the “no model-free
production Extractor” gap on the neutral path; corpus extraction quality and
GPU validation remain unmeasured.

| Track | Current capability | Remaining acceptance |
| --- | --- | --- |
| D0–D2 / #11–#13, closed | Neutral contracts; generic transactional writer/profiles; explicit capture, pure Markdown/plain-text parsing and deterministic byte-mapped chunking | Preserve provenance, capability parity and explicit format boundaries in consumers |
| D3 / #14, closed | Native pinned scoped readers, evidence loading, dependency-closed paging; empty/in-memory/graph contexts | No native hard physical-work guarantee; larger indexed workloads remain #7/#17 |
| D4 / #15, closed | Neutral subject/profile/candidate/exposure boundary; opt-in JERE provider on `main` | #9 still owns prompt/tool/evaluation/runtime stages |
| #2/#3, closed | Consistent immutable ontology releases, artifact I/O, exact v3 membership/activation and real native compilation bindings | Full OWL/SHACL is not in scope |
| #5, closed | Schema/byte validation, durable staging/reviews; actual JERE provider exercised through reviewed publication offline | Runtime wiring and real-model evaluation remain #9 |
| D5 / #16, open | Frozen resumable document pages, safe v2 jobs, durable journal append, pure repository-text projections | Shared budget/continuation recovery across composed execution, failures and duplicate delivery; docstrings explicitly deferred to #36 |
| D6 / #17, open | Synthetic indexing/resolution/replay/cited retrieval; leakage, notebook and installed-wheel checks | Full workload matrix, declared targets and honest reporting of unmet measurements/backend scope |
| #4, open | Lexical graph, co-located identified vectors, true cosine, explicit search admission | Measured ANN strategy; index/model/snapshot/access/deletion identity; workload/SLO targets (#29) |
| #6, open | Qualified resolution, reviewed reversible merges, distinct supports/polarity, idempotent approved publication | Retraction of already-published facts; layer-independent re-resolution guard (#43) |
| #7, open | Same-pin approved compiled policy, complete-context reference retrieval and actual citations | Recall@k/context-precision metrics logging and indexed retrieval (#29) |
| #8, open | Offline CC0 vertical, competency answers, citations, old-pin replay and policy flip | Reconcile full final-demo acceptance after prerequisites; no real-model quality claim |

**LLM / hybrid retrieval integration (#4, #7, #29):** [PR #45](https://github.com/mylonasc/synirmos/pull/45)
targets `main` from `llm-hybrid-rag`. OpenAI and Ollama factories centralize LangChain model
construction; production enrichment retains its consent and retry policy.
The neutral search port and optional local LanceDB sidecar now build and reopen
entity/relation/chunk projections from an already-scoped snapshot. Real-backend
tests cover lexical, vector and hybrid ranking plus arbitrary nested metadata
predicates before top-k. The opt-in graph bridge projects a complete approved
pinned read and resolves hits back to authoritative graph records and evidence;
embedding calls share the runtime's request/estimated-token/UTF-8 byte ledger.
Opt-in IVF ANN and separate FTS/embedding text projections now work on sealed
LanceDB versions. #29's crossover benchmark is deferred; no scale claim.
The configured indexer and HybridVectorGraphStore now own external vector
lineage, generation-qualified references and persisted logical retirement;
new chunk writes omit vectors. See [the integration guide](../LLM_HYBRID_RAG.md).
Next under #4/#7/#29: deployment revocation/physical retention. Native graph-vector
channels, graph authorization and cited traversal are separate from this
text-enrichment slice. No semantic quality claim.
The [Wikipedia hybrid walk-through](../../examples/onto_kg/document_hybrid_search.py)
exercises capture, paragraph chunking, reviewed GLiNER2.5 extraction over a
broad RAG schema compiled from a versioned registry release (with a narrow
rule fallback for the hermetic smoke), and scoped hybrid
search against real GestaltDB and LanceDB with Ollama embeddings. `record_type`
prefilters cover entities and relations; the smoke test uses the rule path with
an HTTP fixture. Automated schema induction above the closed vocabulary is
tracked in [#46](https://github.com/mylonasc/synirmos/issues/46).
The walk-through exports the full scoped graph and the relation hit's one-hop
selection in one HTML page, both using the same approved graph snapshot as
search, not the graph head.
It uses the Ollama integration for both installed-model digest discovery and
embedding construction; the HTTP fixture exercises both calls.
This is a focused smoke example, not #8's final demonstration or evaluation.
Full local gates with rag/ollama/openai/gliner extras passed: 938 tests
(1 skipped), 93.56% coverage, 19 ONTO-KG example checks plus notebook suites,
build and installed-wheel smoke. The walk-through default path also ran live
against `qwen3-embedding:latest` (512 dims, CPU) with digest discovery and the
GLiNER small checkpoint on CPU: 3 chunks, 31 entities, 1 relation, with the
vocabulary compiled from registry release `demo:rag-schema-v3`.

**Schema induction ([#46](https://github.com/mylonasc/synirmos/issues/46), reference
slice implemented, not merged):** The explicitly invoked corpus runner grounds
class/property drafts in verified bytes, records model/prompt identities and byte
usage, and optionally includes bounded approved KG context from the exact pin.
Explicit review precedes native bundle publication; stale bases, term collisions,
incomplete context, and unresolved endpoints fail closed. The offline
[`09_ontology_induction.ipynb`](../../examples/onto_kg/notebooks/09_ontology_induction.ipynb)
demonstrates grounded drafts, review, native publication, and the same scripted
extraction reply under both releases (18 notebook tests passed). Integration
tests verify old-pin reads and closed GLiNER vocabularies before and after
publication. The implementation's full gate passed (1,021
tests passed, 21 skipped, 91.01% coverage; example regressions and installed-wheel
smoke passed). See the
[workflow guide](../ONTOLOGY_INDUCTION.md). Index-first context retrieval and
scale verification remain #7/#29 and #17; bulk onboarding is separate. Next: review
[PR #68](https://github.com/mylonasc/synirmos/pull/68); no live-model quality or
large-KG performance claim.

**Evidence baseline (2026-11-29, GLiNER adapter checkpoint):** full gates
passed: 908 library tests (one opt-in model test skipped), 93.43% coverage,
three repository-example checks, 17 notebook checks, lint/format, metrics,
build and installed-wheel smoke. The opt-in `model` test additionally passed
locally (`SYNIRMOS_MODEL_TESTS=1`) against the real 74M CPU checkpoint.
Persistent review probes last passed 15/15; see the
[review register](../reviews/PR23_CORRECTNESS_REVIEW.md). These are recorded
results, not a new verification run or performance SLO.

**Final-demo notebook (#8 evidence shape, not acceptance):** `06_final_demo.ipynb`
is now a staged walkthrough — capture, frozen ontology release, byte-mapped chunks,
validate/stage/approve, layered writes and support-preserving publication, cited
answers, three GestaltDB views of the approved pinned read (the reviewed facts, the
supporting document/chunk/mention layer, and the one-survivor result of a reviewed
identity merge), then old-pin replay and the `contextualizing` policy flip. The
merge stage shows the resolution guarantee end to end: `candidates()` surfaces the
two Ada homes without merging, an approved `ReviewDecision` merge is reversible via
`unmerge`, re-publishing the absorbed decision into the stage-5 store is refused as
a retry-key write conflict with counts unchanged, and a fresh-store replay of the
same approved decisions yields one Ada carrying both facts and both `MENTIONS`
edges. Earlier notebook slices
were retitled to the canonical slice numbers and the offline notebook harness now
executes notebooks from the repository root with a Jupyter-like `sys.argv`, so
path assumptions fail in the gate rather than in a user's kernel.

**Documentation cleanup:** current architecture/open-work summaries replace
checkpoint diaries; technical guides retain guarantees and migration details.
Added a documentation index, corrected notebook/import references and linked the
original review from a compact findings register. No implementation scope,
dependency edge, issue or merge state changed.

**KG Studio (`onto-kg-feature`, unmerged 2026-12-01):** `apps/kg-studio`
(own `uv` project, root gates untouched) ships a FastAPI + background-executor
backend and a React/Vite frontend for interactive NER/relation/resolution
inspection. Reuses `capture_text`, `TextParser`, `LangChainChunker`,
`ExtractionSchema`, `propose_and_validate`, `ResolutionMap`; HTTP in
`routes.py`, composition-only `main.py`; metadata-driven strategy forms;
`heuristic` (offline default), `ollama` (`/api/chat`), `gliner` (optional
extra with install hint), visual-only resolutions. Samples suggest presets
(research/legal/product); heuristic tuned so all three classify sensibly
(17/10/16 entities, relations, no warnings); annotation contract
(`name === quote`, re-run to apply) and JSON/Markdown/CSV exports verified
live; backend 13 tests pass, root ruff clean, `npm run build` green.
Remaining: interactive browser pass of graph/minimap/inspector against the
live server, then slice PR.
Verified: local Markdown links/anchors and `git diff --check`; full gates pass
(859 tests/94.18%, three repository checks, 16 notebooks, build/wheel smoke);
independent review probes pass 15/15. This is a documentation-only checkpoint;
PR #23 subsequently merged as a foundation checkpoint.

**Next implementation action:** finish #16 shared-ledger recovery with restart,
failure and duplicate-delivery tests plus D5 notebook coverage; then complete
#17's workload matrix. Neither closes #10 until its acceptance passes.

**Tracked debt:** #19 remote-authoritative Git capture; #20 provider-neutral
repository consumers; #29 ANN/index strategy; #36 source-mapped docstring
projection; #43 layer-dependent retry-key conflict on re-resolution (a
resolved-only store can append duplicate facts under a merged map instead of
refusing; mitigation and regression tests landed with the final-demo merge stage,
the fix belongs to #6's correction path). Review debts
#24/#25/#27/#28/#30–#35/#37/#38 remain open until their
terms are met. Debt is not a waiver of required slice acceptance.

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

Immutable source/release-qualified v3 artifacts retain exact members and native
compilation bindings; activation is last. Scoped loading requires complete,
approved, fingerprint-verified membership under the same pin as retrieval.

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

The branch's `CapitalizedMentionFake` is a test fixture, not grounded semantic
extraction. JERE uses `create_agent` and `StructuredTool` on its own branch.
Matching ports and a stub are not an executed two-branch integration test.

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
| #4 | Lexical content/occurrence graph, identified embeddings, honest bounded search and measured larger-corpus strategy |
| #5 | Dynamic schema IDs, evidence/endpoint validation, persisted candidates/gaps/reviews; mapper owns writes |
| #6 | Qualified conservative resolution, reviewed reversible merges, distinct supports, idempotent publication and retraction |
| #7 | Approved same-pin ontology policy, scoped retrieval/citations, quality/cost metrics and indexed-work strategy |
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
| D5 | No-DB extraction and indexed standalone/composed runs; preserved PR/commit identities/horizons; pure projections/no hidden fetch; docstring source mapping explicitly deferred to #36; process restart/duplicate delivery preserve budgets/results; versioned jobs/replay; journal prefix integrity and nonquadratic append characterization | `D5_standalone_and_composed.ipynb` |
| D6 | Synthetic ontology-guided indexing/resolution/replay/scoped retrieval; repository parity; no staged/future leakage; installed-wheel and CI notebook execution; accurate migration/API docs; full workload matrix below | `D6_integration.ipynb` |

D6 workload matrix: cold/warm reads, commit/version growth, degree skew,
collection/approval selectivity, batch/payload sizes and concurrent writes.
Report p50/p95/p99, throughput, candidates/KV work, RSS, disk/index size,
rebuild/recovery cost and retrieval quality against declared targets. State
unknown measurements, unmet targets and backend coverage; small probes do not
certify capacity. LMDB results do not establish PyRex/LevelDB behavior.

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
| D6 / #17 | #16, #7 |
| #8 final demonstration | #2–#7, #17 |

These are completion gates, not a ban on independent preparation. #1 owns
#2–#8 and architectural child #10; #10 owns #11–#17. #9 is related, not a
whole-tracker blocker. Do not block a parent on itself or merge either feature
branch automatically.

Completion means documents are independently capturable, parsable, extractable,
indexable and queryable through interchangeable scoped contexts; repository
evidence composes through the same seams; and #8 demonstrates traceable results.
It does not mean every refactoring, governance or optional backend capability
has shipped.
