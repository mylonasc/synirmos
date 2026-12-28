# Agent notes

## Architecture and API boundaries

[Epic #154](https://github.com/mylonasc/synirmos/issues/154)
([EPIC_PRIORITY_ARCH_SIMPLIFICATION.md](docs/EPIC_PRIORITY_ARCH_SIMPLIFICATION.md))
and [#241](https://github.com/mylonasc/synirmos/issues/241) established
Synirmos's primary architecture:

- **Single embedded KG workflow (`synirmos`):** `KnowledgeBase`, `Ontology`,
  `Pipeline`, `RetrievalContext`, and `synirmos.enrichment` (`Enricher`,
  `parse_enriched`, `ParserRegistry`) for enriched acquisition, ontology-guided
  extraction & agentic loops, entity disambiguation/linking, GestaltDB graph
  reuse, and incremental LanceDB hybrid + TBox/ABox + reasoning retrieval.
  Ordinary local runs must never require or create staging journals, policy
  files, or ontology release exports.
- **Opt-in lifecycle staging (`KnowledgeBase.staging`, `synirmos.staging`):**
  Staging KG extraction proposals (`KnowledgeStaging` / `StagingStore`) and
  ontology changes (`publish_ontology`, `stage_ontology_induction`,
  `apply_ontology_induction`), plus bounded point/epistemic reasoning and
  reversible entity merges, operate directly over `KnowledgeBase` and neutral
  `ReadView` snapshots — with **no** multi-user authorization, principals,
  `WritePolicy`, `TrustedAccess`, `ScopeGrant`, `GraphScope`, hosted facade, or
  library-owned SQLite job queue (application job queues live in host apps such
  as `apps/kg-onto-studio-full`). See [docs/MIGRATION.md](docs/MIGRATION.md).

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
