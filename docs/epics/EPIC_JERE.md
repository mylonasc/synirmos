# EPIC: Joint entity-and-relation extraction (JERE)

Tracker **#9**, open. Implementation: `jere-feature`, pushed and unmerged.
Shared ONTO-KG contracts/runtime belong to `onto-kg-feature`; consult that
branch's `docs/epics/EPIC_DECOUPLING.md` for current cross-feature status.
The copy inherited here from `main` is not the latest shared progress record.

## Goal and boundary

An injected LangChain chat model jointly proposes entities and relations from a
neutral `ExtractionOperation`. Its only knowledge view is a read-only
`ParsingContext`. Agents propose; schema validation, durable staging/review,
canonical resolution and graph publication remain downstream.

No canonical IDs, name-based merges, predicate folding, hidden acquisition or
direct graph writes. Consent, budgets, provenance and abstention remain required.
This epic does not own new providers, a graph engine or language parsers.

## Current implementation

All agent modules live in `src/synirmos/processing/agentic/`:

| Module | Responsibility |
| --- | --- |
| `common.py` | Consent/model checks, token estimates, JSON parsing, cache identity and `AgentCache`; shared with `processing.enrichment` |
| `parsing_context.py` | Read-only protocol, in-memory implementation and `ExposureParsingContext` over host-delivered neutral records |
| `vocabulary.py` | Supplied exact class/predicate allow-list; membership only, not domain/range validation |
| `evidence_spans.py` | Unique quote-to-original-byte mapping; missing/ambiguous quotes fail |
| `basic_jere_provider.py` | Neutral `Extractor.propose`, framework tool loop, candidate translation, cache and `ProposalReport` diagnostics |

`BasicJereProvider.propose(operation, *, run_id)` returns
`ExtractionCandidates`, not a publication decision or an `AnalysisResult`.
Empty/failing attempts return empty proposals with abstention/reason in
`provider.report`; callers must retain diagnostics rather than treat failure
as successful empty extraction.

### Model/tool loop

- LangChain **`create_agent`** from `langchain`, with `StructuredTool`
  definitions and Pydantic argument schemas. No `create_react_agent` or
  hand-written dispatch loop. Dependencies are bounded `langchain`/`langgraph`
  `>=1.0,<2`; model-provider/community stacks are not required.
- Tools: `search_entities`, `get_entity`, `list_relations`, `neighbors`.
  The exposure adapter checks identity, version and payload fingerprint against
  host receipts before tool access. Scoped readers/runtime own horizon/access
  enforcement; the agent never opens the store.
- `wrap_model_call` charges the shared ledger per model invocation. One
  allowance covers all attempts and tool rounds; over-cap tool batches are
  refused in full before dispatch. Each requested call counts separately. Bounded
  retries provide validation feedback; exhausted/invalid attempts abstain and
  are not cached. Estimates and character/tool limits are not hard model-token,
  memory or time guarantees.
- Cache identity binds model/prompt/vocabulary, ordered tool inputs, dispatch
  settings and full operation identity. On a hit, the provider revalidates the
  payload and returns the caller's current run ID without spending calls. The
  v3 cache namespace ignores v2 entries without rewriting them.

### Candidate checks

Full supplied class/predicate IDs pass verbatim. Domain/range and inherited
admissibility stay downstream. Candidates use local keys; canonical reuse is
allowed only for exposed IDs. Relations require declared local endpoints,
explicit polarity and their own evidence quotes. Every quote must occur exactly
once in the subject and map to original bytes. Matching bytes and allowed IDs
do not establish factual truth; the host must verify captured bytes/access.

## ONTO-KG integration seam

Shared `extraction/profiles.py` on `onto-kg-feature` derives the verbatim
allow-list, binds schema/release in a profile and runs any neutral `Extractor`
through lineage/schema/byte validation. `ProposerVocabulary` accepts those
class/predicate lists; the core contracts and `propose` signature match.

Current evidence is source/contract comparison plus a shared-branch stub test.
An executed **actual JERE → validation → staging/review → publication** test is
still needed; branch compatibility is not equivalent to merged integration.
Include cached retries with changed incidental run IDs and downstream gaps/
abstention handling in that test. Do not duplicate agent code into the shared
branch to simulate integration.

## Open stages and acceptance

| Stage | Remaining work | Acceptance |
| --- | --- | --- |
| 1 — Prompts/settings | Pure versioned prompt builders and configurable JERE limits | Prompt goldens; settings/TOML round-trip; explicit cache invalidation |
| 2 — Richer tools | Source/detail lookup, adjacent text search and relation candidates, as supported by borrowed context | Fake-model cases per tool; unknown/malformed args; full exposure/output accounting; tool specs derive from `StructuredTool`, not a second registry |
| 3 — Model plumbing | Finish moving model factory ownership to `agentic` without duplicating cache/parse logic | Architecture tests enforce a single owner; migrate consumers rather than add compatibility-only paths |
| 4 — Context conformance | Exposure adapter implemented; retain parity/regressions as tools evolve | Unexposed/tampered records refused; matching behavior across in-memory/exposure contexts |
| 5 — Evaluation | `score_jere` and labeled entity/relation fixtures | Deterministic precision/recall/F1 and CI regression goldens; distinguish structural acceptance from semantic quality |
| 6 — Runtime wiring | Actual provider-to-ONTO-KG composition, journal/replay and worker support | End-to-end approved publication, cached retry lineage, rejection/abstention handling, restart/shared-budget preservation; storage mappings remain outside the agent |

Prompt/model evaluation can proceed independently of shared runtime work. D4/#15
is closed for the neutral adaptation; it does not close #9 or all six stages.
The wider ONTO-KG epic is not blocked on completion of the entire JERE tracker.
A second provider/reviewer agent is not an agreed delivery requirement.

## Execution status and next action

Updated 2026-11-29: documentation condensed to current implementation,
branch/integration boundaries and open stage gates. No code, dependencies,
issue states or merge state changed.

Verification for this documentation checkpoint: full gates pass **549 library
tests/92.60% coverage**, three repository checks, four notebook checks,
lint/format, metrics, build and installed-wheel smoke; `git diff --check` passes.
The provider's 16 focused tests establish fixture behavior, not semantic quality.
This is a documentation-only checkpoint; the branch remains unmerged.
Next implementation action: exercise the actual provider through the shared
neutral runner with deterministic tool-calling replies, including cached retries;
then continue prompt/settings goldens and evaluation without merging branches
implicitly.
