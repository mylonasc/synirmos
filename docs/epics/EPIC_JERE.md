# EPIC: Joint entity-and-relation extraction (JERE)

Tracker **#9**, open. The opt-in provider (PR #39) and the shared ONTO-KG
contracts and publication pipeline (PR #23) are on `main`; #9 remains open for
evaluation, richer tools, prompts and production runtime wiring. See
[the decoupling epic](EPIC_DECOUPLING.md) for shared follow-ups.

## Goal and boundary

An injected LangChain chat model jointly proposes entities and relations from a
neutral `ExtractionOperation`. Its only knowledge view is a read-only
`ParsingContext`. Agents propose; schema validation, durable staging/review,
canonical resolution and graph publication remain downstream.

No canonical IDs, name-based merges, predicate folding, hidden acquisition or
direct graph writes. Consent, budgets, and privacy/transport enforcement live
with the deploying layer, not the provider. Provenance and abstention remain required.
This epic does not own new providers, a graph engine or language parsers.

## Current implementation

All agent modules live in `src/synirmos/processing/agentic/`:

| Module | Responsibility |
| --- | --- |
| `common.py` | Consent/model checks, token estimates, JSON parsing, cache identity and `AgentCache`; shared with `processing.enrichment` |
| `parsing_context.py` | Read-only protocol, in-memory implementation and `ExposureParsingContext` over host-delivered neutral records |
| `vocabulary.py` | Supplied exact class/predicate allow-list; membership only, not domain/range validation |
| `evidence_spans.py` | Unique quote-to-original-byte mapping; missing/ambiguous quotes fail |
| `prompts.py` | Pure versioned prompt/tool-spec builders; `JERE_PROMPT_VERSION` participates in cache identity |
| `limits.py` | Explicit `JereLimits` context/observation/proposal/tool bounds supplied to the provider |
| `models.py` | Settings-based `build_chat_model` provider selection and error translation; provider factories stay in `integrations.llm_providers` |
| `evaluation.py` | Fixture-local `score_jere` / `JereGold` scoring: structural diagnostics separate from semantic precision/recall/F1 |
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
- Tools: `search_entities`, `get_entity`, `list_relations`, `find_relations`,
  `neighbors`, `search_subject_text` and `get_subject_excerpt`. Text search
  returns exact offsets plus bounded adjacent windows; excerpts are clamped to the
  subject and observation budget. The exposure adapter checks identity, version
  and payload fingerprint against host receipts before tool access. Scoped
  readers/runtime own horizon/access enforcement; the agent never opens the
  store.
- The loop is bounded without any shared ledger: `max_attempts` retries the
  whole proposal, `max_tool_steps` ends an attempt that dispatches too many
  tool calls, and `recursion_limit` caps the agent graph. Bounded retries
  provide validation feedback; exhausted/invalid attempts abstain and are not
  cached. Character/entity limits are not hard model-token,
  memory or time guarantees. The model is injected and may live anywhere —
  cost, privacy, and transport policy belong to the deploying layer.
- Cache identity binds model/prompt/vocabulary, ordered tool inputs, dispatch
  settings and full operation identity. On a hit, the provider revalidates the
  payload and returns the caller's current run ID without spending calls. The
  v4 cache namespace ignores earlier entries without rewriting them.

### Prompts and limits

Prompt text and tool specs are built by pure functions in `prompts.py`;
`JERE_PROMPT_VERSION` and the effective `JereLimits` are part of the cache
identity. `JereLimits` is explicit library configuration passed to the provider,
not a TOML setting: `max_context_chars`, `max_observation_chars`,
`max_entities`, `max_relations` and `max_tool_steps`. Character/entity limits
bound provider input and output shapes, not model tokens or wall-clock time.
The golden in `tests/fixtures/jere/prompts.json` pins the current wording, so a
prompt edit requires a version bump and intentionally misses old cache entries.

### Candidate checks

Full supplied class/predicate IDs pass verbatim. Domain/range and inherited
admissibility stay downstream. Candidates use local keys; canonical reuse is
allowed only for exposed IDs. Relations require declared local endpoints,
explicit polarity and their own evidence quotes. Every quote must occur exactly
once in the subject and map to original bytes. Matching bytes and allowed IDs
do not establish factual truth; the host must verify captured bytes/access.

### Evaluation harness

`score_jere(predicted, gold, original=...)` compares
`ExtractionCandidates` with an annotated `JereGold` fixture. Entity identity is
the fixture-local normalized `(name, class_id)` pair; relation labels resolve
their entity keys to those pairs and include polarity. Nothing here mints
canonical identity or approves a merge.

Structural diagnostics (`JereStructure`) report duplicate candidates, missing
relation endpoints, evidence failures and empty proposals. Semantic quality
(`JereQuality`) reports set-based precision/recall/F1 per proposal kind. Empty
predictions score `0.0` precision when gold is non-empty; duplicates are counted
structurally but do not inflate quality. Passing `original` bytes re-verifies
every entity and relation quote; omitted bytes leave evidence unchecked rather
than assumed.

The deterministic fixture at `tests/fixtures/jere/people.json` drives the
golden in `people.expected.json` through a scripted model. A perfect score there
proves harness/provider wiring and regression stability, not real-model
accuracy. Run it with `uv run pytest tests/test_jere_evaluation.py -q`.

## ONTO-KG integration seam

Shared `extraction/profiles.py` derives the verbatim
allow-list, binds schema/release in a profile and runs any neutral `Extractor`
through lineage/schema/byte validation. `ProposerVocabulary` accepts those
class/predicate lists; the core contracts and `propose` signature match.

`tests/test_jere_publication.py` runs the actual provider with a deterministic
tool-calling model through validation, staging, explicit review and LMDB
publication. It asserts scoped byte evidence, no commits on exact publication
replay, cached redelivery with new run lineage, domain/range gaps, no writes for
pending/rejected proposals, and explicit host handling of abstention. Run it
offline with `uv run pytest tests/test_jere_publication.py -q`. This proves the
opt-in composition, not real-model accuracy or production scheduling.

See the [JERE-to-KG notebook](../../examples/onto_kg/notebooks/07_jere_to_kg.ipynb)
for a standalone walkthrough that publishes a fictional fact and reads back its
exact source quote from a temporary graph. It runs offline without credentials.

## Open stages and acceptance

| Stage | Remaining work | Acceptance |
| --- | --- | --- |
| 1 — Prompts/settings (delivered) | Pure versioned prompt builders and explicit `JereLimits` constructor configuration | Prompt goldens; limit bounds; prompt version and limit identity invalidate cached proposals |
| 2 — Richer tools (delivered) | Source excerpts, adjacent subject-text search and endpoint/predicate relation lookup | Fake-model cases per tool; malformed args become feedback; outputs bounded by the observation limit; tool specs derive from `StructuredTool`, not a second registry |
| 3 — Model plumbing (delivered) | Settings-based chat-model construction owned by `agentic.models`; consumers import the shared factory | Architecture tests enforce a single shared owner; enrichment and runtime use the neutral path |
| 4 — Context conformance (delivered) | Exposure adapter refuses unexposed/tampered records; in-memory and exposure handles return matching tool views | Refusal tests plus cross-context parity for entity lookup, relations, neighbors, text search and excerpts |
| 5 — Evaluation (delivered) | `score_jere`, labeled entity/relation fixtures and a committed golden | Deterministic precision/recall/F1 and CI regression goldens; structural acceptance is reported separately from semantic quality |
| 6 — Runtime wiring (delivered, simplified) | Recorded attempts with resume, worker JERE envelope, durable diagnostics | Attempt journal + provider-cache resume (model-free for completed/abstained), crash-resumable worker jobs; no ledgers, no charge-back — cost/privacy live with the deploying layer |

Prompt/model evaluation can proceed independently of shared runtime work. D4/#15
is closed for the neutral adaptation; it does not close #9 or all six stages.
The wider ONTO-KG epic is not blocked on completion of the entire JERE tracker.
A second provider/reviewer agent is not an agreed delivery requirement.

## Next acceptance

Stage 6 is delivered and closes #75 (child of parent tech-debt tracker
#73); #9 stays open until the `jere-feature` work on `main` is reviewed
and merged. Production runtime wiring also requires the composed
recovery guarantees in #16. The provider is explicit and
does not run automatically. The focused offline tests cover prompt goldens,
dispatch limits, context-tool dispatch, cross-context parity, cache lineage,
reviewed publication, model-factory ownership and deterministic scoring; they do
not measure real-model quality.
