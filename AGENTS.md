<!-- TEMP-LARGESCALE-ONTOKG-INTEGRATION-START -->
> **TEMPORARY INTEGRATION-BRANCH INSTRUCTIONS — Epic [#218](https://github.com/mylonasc/synirmos/issues/218) (`largescale-ontokg`)**
>
> **CLEANUP REQUIREMENT:** Delete this entire tag-demarcated block (`<!-- TEMP-LARGESCALE-ONTOKG-INTEGRATION-START -->` through `<!-- TEMP-LARGESCALE-ONTOKG-INTEGRATION-END -->`) once the user explicitly approves merging `largescale-ontokg` into `main` (before or as the final step of the merge PR into `main`).
>
> - **PR & Branch Target:** All slice branches for Epic `#218` MUST start from `largescale-ontokg` and open PRs targeting **`largescale-ontokg`** (NOT `main`). Never auto-merge PRs, and never merge `largescale-ontokg` into `main` without explicit user approval.
> - **Tracker & Stage Order:** Follow [docs/epics/EPIC_LARGESCALE_ONTOKG.md](docs/epics/EPIC_LARGESCALE_ONTOKG.md) and child issues `#219` (L0) → `#220` (L1) → `#221` (L2) → `#222` (L3) → `#223` (L4) → `#224` (L5) → `#225` (L6) → `#226` (L7). Prioritize **L1 architectural decouplings** before building search/agentic stages on top.
> - **Binding Technical Rules for `#218`:**
>   - Pin `ExtractionProfile.schema_fingerprint` to the **full authoritative `ExtractionSchema`** (preserving `validate_proposal` and governed `publish_approved`); track per-passage/per-loop slices via `vocabulary_fingerprint` and explicit exposure receipts.
>   - Keep `OntologyHybridIndex` (TBox, immutable per `ontology.fingerprint`) separate from commit-pinned ABox LanceDB generations while reusing the shared `LanceDBHybridIndex` engine.
>   - Expose both TBox and ABox through one unified read-only hybrid (Dense+BM25) + graph search API (`KnowledgeSearchService`) for ontology mapping and conservative entity disambiguation/linking; eliminate remaining ABox full-graph scans (L4).
>   - Refactor JERE/extraction+linking into simple, bounded **LangChain (`langchain` / `langgraph` `>=1.0,<2`)** agentic loops implementing the neutral `Extractor` port, reusing weight-sharing GLiNER / GLiNER-Relex views (`.with_vocabulary()`). Agents propose only (`ApprovalStatus.PROPOSED`); never auto-merge on name similarity.
> - **Plant Ontology Corpus Hygiene:** Download full Planteome Plant Ontology (`po.obo`/`po.owl`), Wikipedia articles, and PMC papers only via the explicit `examples/plant_ontology/fetch_corpus.py` script into a git-ignored cache; commit only compact, license-clean deterministic fixtures under `tests/fixtures/plant_ontology/`.
> - **Gates & Tracking:** Run `uv run ruff check .`, `uv run ruff format --check .`, and focused `uv run pytest` per checkpoint; run `uv run python scripts/check.py` before stage PRs; add a slice review notebook under `review-notebooks/` showcasing the new features and a mini-benchmark comparison whenever measurable results apply; update the execution ledger in `docs/epics/EPIC_LARGESCALE_ONTOKG.md` and the corresponding `#219`–`#226` checklist on every milestone.
<!-- TEMP-LARGESCALE-ONTOKG-INTEGRATION-END -->

# Agent notes

## Architecture and API boundaries

[Epic #154](https://github.com/mylonasc/synirmos/issues/154)
([EPIC_PRIORITY_ARCH_SIMPLIFICATION.md](docs/EPIC_PRIORITY_ARCH_SIMPLIFICATION.md))
established Synirmos's primary architecture:

- **Ordinary workflow (`synirmos`):** `KnowledgeBase`, `Ontology`, `Pipeline`,
  `RetrievalContext`, and `synirmos.enrichment` (`Enricher`, `parse_enriched`,
  `ParserRegistry`) for enriched acquisition, ontology-guided extraction,
  GestaltDB graph reuse, and incremental LanceDB hybrid + reasoning retrieval.
  Ordinary local runs must never require or create job queues, staging journals,
  write policies, or ontology release exports; local candidates stay `proposed`.
- **Governed / hosted workflow (`synirmos.governance`):** `Synirmos`,
  `KnowledgeStore`, `KnowledgePublisher`, `OntologyGateway`, `Session`,
  `TrustedAccess`, `WritePolicy`, `StagingStore`, `ReviewDecision`,
  `SqliteJobQueue`, `JobDispatcher`, and specialist reasoning contracts. Keep
  governance out of ordinary construction/retrieval paths without duplicating
  storage or extraction logic. See [docs/MIGRATION.md](docs/MIGRATION.md).

Core correctness invariants (binding across all changes):

- Keep responsibilities separate: sources capture; parsers describe; context
  providers read/select; agents propose; validation/resolution/approval decide;
  storage persists; runtime composes. No monolithic universal context object.
- Breaking/removing old support is authorized once the replacement is at least as
  capable (no parallel legacy shims; retain tests for capabilities, not frozen old
  shapes; no destructive conversion of existing user data).
- A DB commit clock is not a source information horizon; names are not canonical
  entity identity. Separate extraction constraints (alternative domains/ranges)
  from native GestaltDB entailment; native equality never approves physical merges.
- Scope before ranking/traversal; reuse bounded pinned sessions; never silently
  fall back to current data or repair indexes from a scoped reader. Reuse GestaltDB
  capabilities behind neutral ports; full OWL/SHACL and autonomous publication are
  not goals.
- **Anti-bloat ([#177](https://github.com/mylonasc/synirmos/issues/177)):**
  Avoid strangler-fig accumulation. Track code, test, and markdown LOC via
  `scripts/metrics.py` and retire superseded code/docs promptly rather than
  maintaining parallel pipelines or growing prose walls.

## Branches

- Ongoing #154 integration work targets `priority-api-simplifications` until the
  user approves merging into `main`. Other follow-ups start from current `main`
  and target `main`. Never auto-merge PRs or merge `priority-api-simplifications`
  into `main` without explicit user approval.
- Synchronize the working branch with merged upstream work before continuing;
  inspect divergence and preserve user changes. Never reset/clean/force-push to
  hide a conflict. Leave untracked `ref_ontokg_files/` untouched and uncommitted.

## Progress, commits and handoffs

- **Update the plan frequently:** after each meaningful completed substep,
  changed assumption, blocker, experiment or scope decision, and before every
  handoff, update the active epic's execution status (`EPIC_DECOUPLING.md` for
  earlier ONTO-KG work). Record
  active issue/stage, completed versus remaining acceptance, evidence/checks,
  blockers/debt links, and the next concrete action. Update affected slice text
  and GitHub tracking when the design/dependencies change; keep ownership/DAG
  consistent rather than maintaining contradictory plans.
- Distinguish planned, implemented, verified, pushed and merged work. A notebook,
  closed issue or merged scaffold is not proof that all acceptance passed. If
  automatic closure hides incomplete work (as happened with #2 after PR #18),
  reconcile the tracker by reopening or linking an explicitly reviewed follow-up
  before treating that prerequisite as complete. Do not use closing directives
  in commits/PRs for incomplete issues.
- **Commit and push often:** make small, coherent, validated checkpoints at
  useful implementation/test/documentation milestones, not one giant end-of-epic
  commit. Include relevant progress notes and issue references; push after each
  such checkpoint and before a handoff. Run applicable gates first, report
  failures honestly, and do not bypass hooks or include unrelated user work,
  secrets, generated reports, or reference inputs. No empty churn commits.
- Each slice ships code, focused tests, migration notes and an informative
  notebook or executable example explaining the seam. Reviewable checkpoints
  do not replace full acceptance or a slice PR. Do not merge PRs automatically.

## Parsing and chunking reuse

- Reuse suitable deterministic, non-LLM LangChain parsing/chunking capabilities
  rather than reimplementing standard splitters. Evaluate the narrowly scoped
  `langchain-text-splitters` package (recursive/Markdown-aware splitting, for
  example); it is separate from the existing `langchain-core` dependency. Add a
  compatible bounded dependency and update `uv.lock` only when implementing its
  adapter. Do not assume an API/package is already installed or add the whole
  LangChain/community stack just for splitting.
- Keep framework types/imports inside concrete parser/chunker adapters, outside
  neutral core contracts and provider interfaces. Parsing must remain usable
  without an agent, model credentials, Git or graph storage. Adapt existing parser
  behavior; do not maintain duplicate Git and document parsers.
- Captured immutable bytes, neutral revision IDs and original-source spans are
  authoritative, not LangChain `Document` metadata or loader-generated IDs.
  Verify whether a splitter preserves whitespace/headings/overlap and whether
  offsets are characters or bytes. Maintain explicit source maps; never infer
  reliable spans from an ambiguous substring search in repeated text.
- Fingerprint algorithm/library version, configuration, tokenizer where used,
  and source-map behavior in artifacts/cache keys. Test Unicode, CRLF, BOM,
  repeated text, empty/oversized input, overlap and changed configurations.
  Token estimates are not hard model limits. If a splitter cannot preserve the
  required provenance, adapt it safely or use an existing/purpose-built parser
  with a documented reason; reuse is not permission to weaken correctness.
- No hidden loader crawling, URL fetches, model calls or code execution. Source
  acquisition remains explicit and bounded; parser/chunker reuse is not source
  acquisition policy.

## Technical-debt tracking

- When a concrete improvement needs refactoring beyond the active slice, search
  existing issues first. Create or update a GitHub issue labeled **`techdebt`**,
  using a descriptive `[techdebt]` title, rather than silently expanding scope
  or leaving an untracked TODO. This is an ongoing execution responsibility.
- Include affected files and observed evidence, consequences, why a safe fix is
  too large now, the bounded current mitigation, proposed incremental direction,
  dependencies/related slices, and testable completion criteria. Link the issue
  from the execution plan and relevant PR/code comment where useful. If GitHub
  is unavailable, record a pending issue in the plan and publish it when possible.
- Do not duplicate existing D0–D6/#2–#9 acceptance as "future debt". Security,
  correctness, provenance, isolation, replay and required slice acceptance cannot
  be deferred merely to make tests green: fix them, mark the slice blocked, or
  obtain an explicit scope decision. A debt issue is not approval to implement
  another feature or broaden the current refactor.

## Verification

- Fast gates: `uv run ruff check .`, `uv run ruff format --check .`,
  `uv run pytest tests/ -q`.
- Full gates (also CI): `uv run python scripts/check.py` — lint, format,
  tests with a 90% coverage floor, example regressions, metrics, build,
  and installed-wheel smoke test.
- Notebooks under `examples/` are linted by ruff (code cells included);
  keep every imported name used and verify cells execute in order.
