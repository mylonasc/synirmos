# EPIC: Agentic Joint Entity-and-Relation Extraction (JERE)

## 1. Goal

Add a LangChain-based **joint entity-and-relation extraction** (JERE) module
under `synirmos.processing.agentic`, starting with a basic provider at
`processing/agentic/basic_jere_provider.py`.

- The extractor is a **LangChain agent** (`BaseChatModel`, `langchain-core`
  only, no new dependencies) that proposes **entities and relations jointly**
  in a single proposal.
- The agent's only view of known state is a **`ParsingContext` handle**:
  a read-only, horizon-filtered, bounded accessor over other entities,
  relations, and — in a later stage — the already parsed graph.
- House rules carry over from `processing/enrichment.py`: explicit consent,
  bounded budgets, file-backed caching, complete provenance, structural
  grounding, and **abstain-never-invent** on failure.

Non-goals for this epic: changing the active pipeline/orchestration wiring,
multi-language parsing, graph-write mapping, and a second provider. Those
are staged explicitly below.

## 2. What shipped in this iteration (design v0)

New package `src/synirmos/processing/agentic/`:

| File | Responsibility |
| --- | --- |
| `agentic/__init__.py` | Re-exports; declares agentic as owner of agent plumbing |
| `agentic/common.py` | **Single owner** of consent gates, model checks, token estimates, JSON parsing, cache keys, file-backed `AgentCache` |
| `agentic/parsing_context.py` | `ParsingContext` protocol (read-only, bounded, horizon-filtered) + `InMemoryParsingContext` for tests/offline + `ExposureParsingContext` neutral adapter |
| `agentic/vocabulary.py` | Caller-supplied closed vocabulary (`ProposerVocabulary`); membership checks only, no domain/range engine |
| `agentic/evidence_spans.py` | Exact quote-to-byte-span mapping; ambiguous/missing quotes fail closed |
| `agentic/basic_jere_provider.py` | `BasicJereProvider` v2: implements the neutral `Extractor` port against D0 contracts; `create_agent` tool loop over `StructuredTool`s with a budget middleware; exposure-validated grounding; cache; `ProposalReport` diagnostics |

Consolidation (no behavior change, full suite green):

- `processing/enrichment.py` now **imports from `agentic.common`** and keeps
  backward-compatible aliases (`EnrichmentError`, `EnrichmentCache`, …).
  Cache-key bytes and error messages are unchanged, so existing caches and
  all 352 tests keep passing. README/example/worker imports are untouched.

Tests: `tests/test_jere_basic.py` (acceptance, cache, tool round-trip,
empty-subject fast path, grounding rejection, budget exhaustion, exposure
validation, quote/span mapping, vocabulary enforcement, context accessors).

## 3. Core design

### 3.1 ParsingContext (the handle)

```python
class ParsingContext(Protocol):
    subject_id / subject_text / info_horizon  # decision under analysis
    list_entities(limit) / search_entities(query, limit) / get_entity(id)
    list_relations(entity_id?, limit) / neighbors(entity_id, relation?)
    snapshot_digest()  # identity set hash for cache keys
```

- **Read-only by construction**: agents propose; they never mutate state.
- **Exposure-validated**: `ExposureParsingContext` only exposes records that
  match the operation's exposure receipts (identity, version, payload
  fingerprint); anything else fails closed at construction.
- **Bounded everywhere**: every accessor takes a `limit`; prompts and
  observations are truncated (`JERE_MAX_CONTEXT_CHARS`,
  `JERE_MAX_OBSERVATION_CHARS`).

### 3.2 Agent loop (`BasicJereProvider.propose`)

```text
operation + run_id → cache lookup (hit: return, no budget spent)
  → empty subject? abstain deterministically (no LLM call)
  → per attempt (settings.max_attempts, profile max_model_calls):
       build history [system, subject + entity/relation snapshot + vocabulary]
       loop (max_tool_steps + 1 model calls):
         reserve_llm → invoke → parse JSON
           tool_call? → dispatch against exposure context (bounded, errors become
                        observations, malformed calls are retried) → continue
           final JSON? → validate candidates + grounding + byte spans → propose
           invalid? → feedback message → retry
  → exhausted? abstain with empty candidates (never cached)
```

- **Tools** (prompt-described, provider-dispatched, no framework needed):
  `search_entities`, `get_entity`, `list_relations`, `neighbors`.
- **Grounding**: relation endpoints must be declared entity keys or exposed
  entity IDs referenced through an explicit reuse entry; entity/relation counts
  are capped (32/64). Failures are retried, then abstained.
- **Identity**: the provider mints no canonical IDs — proposals carry
  caller-local keys only (`reuse_entity_id` only for already-exposed IDs).
  Resolution stays downstream.
- **Vocabulary**: the prompt lists caller-supplied allowed classes/predicates
  verbatim; unknown values fail the attempt (no RELATED_TO-style folding).
  Domain/range admissibility stays downstream in validation.
- **Evidence**: every quote must occur exactly once in the subject text and is
  mapped to original bytes; ambiguous or missing quotes fail the attempt.
  Cache identity binds model, prompt, vocabulary, and the full operation ID;
  validation failures and budget exhaustion are never cached.

### 3.3 Agent framework: `create_agent` + `StructuredTool`

The tool loop is LangChain's `create_agent` over caller-supplied
`StructuredTool` definitions (`langchain` + `langgraph`, bounded
`>=1.0,<2`; still no model providers or community stacks). Tools carry
pydantic arg schemas, so malformed calls fail closed with feedback instead
of ad-hoc parsing. A small `wrap_model_call` middleware charges the shared
`BudgetLedger` per model call; validation of the final proposal stays in the
provider so failures carry domain-specific feedback, and a bounded outer
retry loop turns repeated failures into abstention with a reason.
`create_react_agent` (langgraph.prebuilt) and the hand-rolled dispatcher it
replaces are not used. The provider emits neutral `ExtractionCandidates`,
not agent envelopes; `AnalysisResult` composition (if needed) belongs to the
runtime caller.

## 4. Staged implementation plan

### Stage 1 — Prompt/version hardening (next)

- Extract prompt builders into `agentic/prompts.py` (pure functions,
  `prompt_version`-parameterized, golden-tested).
- Add `JereSettings` (max entities/relations, observation chars, tool
  steps) to `core/models.py` + config plumbing; keep provider defaults
  identical.
- Acceptance: prompt goldens for v1; settings round-trip via TOML.

### Stage 2 — Richer context tools

- Add tools: `get_entity_details` (spans/sections/symbols),
  `text_search` over subject-adjacent content, `candidate_relations`.
- Tool specs derive from the `StructuredTool` definitions (shared by prompt
  rendering and dispatch validation); no separate spec registry.
- Acceptance: fake-model tests per tool; unknown/malformed-arg cases.

### Stage 3 — Finish the consolidation (agentic owns all agent code)

- Move `build_chat_model` provider logic behind an `agentic/models.py`
  factory; `enrichment.build_chat_model` becomes a thin wrapper.
- Acceptance: zero duplicated cache/parse logic (`grep`);
  architecture test extended to assert `enrichment` imports agent
  plumbing only from `processing.agentic`.
- (Superseded 2026-11-29: envelope unification is moot — the re-implemented
  provider emits neutral `ExtractionCandidates`, not `AnalysisResult`
  envelopes.)

### Stage 4 — Exposure-backed context (done via neutral ports)

- `ExposureParsingContext`: read-only adapter over host-delivered neutral
  records validated against exposure receipts (identity, version, payload).
  The agent never reads stores directly; horizon/scope enforcement stays in
  the runtime's scoped reader. `InMemoryParsingContext` stays for tests.
- Acceptance: exposure-mismatch tests (unexposed/tampered records refused),
  parity of tool behavior across both context implementations.

### Stage 5 — Evaluation harness

- `score_jere` (entity/relation precision/recall/F1, mirroring
  `linking.score_links`) + golden extraction fixtures.
- Acceptance: deterministic scores; regression goldens in CI.

### Stage 6 — Framework wiring (needs wider refactoring — deferred)

- Orchestration stage calling the provider with a graph-backed context;
  journal/replay of `kind="jere"` results; worker job support.
- Map resolved JERE entities/relations to `EntityWrite` /
  `RelationshipWrite` via `storage` mappings (not from processing).
- Acceptance: end-to-end replay test; budget/resume behavior preserved.

## 5. Open questions (for iteration)

Resolved 2026-11-29 by the neutral re-implementation:

1. ~~Relation vocabulary: fold structural relations into `RELATED_TO`?~~ No —
   predicates pass through verbatim from a caller-supplied vocabulary;
   domain/range stays downstream.
2. ~~Entity identity: reuse canonical `IdFactory` IDs?~~ No — the provider
   mints no canonical IDs; only caller-local keys plus `reuse_entity_id`
   for already-exposed entities. Resolution stays downstream.
3. ~~Tool-calling models: JSON-in-text or `bind_tools`?~~ Both: native tool
   calls via `bind_tools` drive the loop; the final proposal stays a JSON
   object so validation failures carry domain-specific feedback.
4. Second provider: a stricter/cheaper variant, or a reviewer-critic over
   the basic provider's proposals? Still open.

## 6. Iteration hooks

- The seams to iterate on are `ParsingContext` implementations, prompt
  versions, tool sets, and the caller-supplied vocabulary — all additive.
- `propose(operation, *, run_id)` is the stable neutral entry point; framework
  wiring (Stage 6) can land without touching the provider core.

## 7. Execution status (jere-feature)

- 2026-11-29: synced with merged `main` (D0/D1 contracts), re-implemented the
  provider on neutral contracts (`66c53ce`), then replaced the hand-rolled
  loop with `create_agent` + `StructuredTool` (`86b6255`). Full gates pass
  (549 tests, 92.60% coverage, notebooks, build, wheel smoke). Pushed, not
  merged. Closed #15 with evidence-mapped verification; #9 stays open for
  Stages 1–6 follow-ups. No canonical IDs, no predicate folding, no graph
  writes from the agent path.
