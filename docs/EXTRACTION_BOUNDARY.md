# Neutral extraction boundary

`synirmos.core.ports.extraction.Extractor` exposes
`propose(operation, *, run_id) -> ExtractionCandidates`. Standalone and
repository-origin text use the same subject/profile/context contracts.
The port supplies no canonical writer or approval authority.

## Composition

1. Compose a subject with `extraction.subjects.subject_for_span`: immutable
   revision, original-byte span, decoded text, visibility and optional chunk
   occurrence. The host retains and verifies original bytes/access.
2. Compile the approved ontology to `ExtractionSchema` and use
   `profile_for_schema` to bind schema/release plus task/model/prompt/tool/limits.
3. Deliver scoped context and retain exact exposure receipts. Empty, in-memory
   and graph-backed contexts are interchangeable at this boundary.
4. Run the proposer through `propose_and_validate`. It checks returned operation/
   run lineage and validates schema admissibility and original evidence bytes.
   Hosts must check approved schema/source/access before model dispatch; the
   runner is not authorization or a durable attempt/budget ledger.
5. Link validated entity candidates against already-approved entities in the
   same pinned scope via the pluggable
   [`EntityLinker` port](RESOLUTION.md#pipeline-entity-linking) and
   `apply_link_proposals(...)` so cross-chunk and cross-document mentions reuse
   canonical IDs before staging and review.
6. Stage candidates/gaps (and proposed entity links) for review; publication
   and retroactive identity maintenance are separate.

Candidates have operation-local keys and `PROPOSED` status. Reuse is limited to
actually exposed canonical IDs; relations reference declared local endpoints and
retain full predicates/polarity. Evidence must lie inside the subject and match
original bytes. Retry identity excludes incidental run IDs. These structural
checks do not prove the claim is true.

## Implementations and limits

- **Deterministic fixture:** `extraction.fakes.CapitalizedMentionFake` is a
  deterministic test fixture. It assigns classes by mention order and chooses
  compatible relations; capitalization, a compatible predicate and matching quote
  bytes are not semantic grounding. Saved match coordinates preserve evidence
  offsets even with repeated/overlapping names, Unicode, BOM and CRLF.
- **Opt-in agent:** `JereExtractor` implements the same port using
  LangChain `create_agent` and `StructuredTool`, supplied vocabulary and
  exposure-backed context. Use `JereExtractor.from_provider(provider, ...)`
  to swap between `OpenAIProvider`, `OllamaProvider`, or custom registered
  providers. It mints no canonical IDs and folds no predicates. Default limits
  (`JereLimits`) set `max_tool_steps=10` (dynamically injected into the `v3`
  system prompt) and a per-request wall-clock timeout
  `request_timeout_seconds=30.0` (abstaining cleanly on timeout). When no
  `known_entities` or `known_relationships` are supplied (`has_graph_context`
  is `False`), graph lookup tools (`search_entities`, `get_entity`,
  `list_relations`, `neighbors`, `find_relations`) are omitted from both tool
  binding and `tools_spec`, leaving only subject grounding tools
  (`get_subject_excerpt`, `search_subject_text`). When `max_tool_steps=0`, no
  tools are bound. It is constructed explicitly; the default pipeline does not
  invoke it. `tests/test_jere_publication.py` and
  `examples/onto_kg/notebooks/07_jere_to_kg.ipynb` execute provider →
  validation → review → publication offline with a scripted model. This is
  integration fixture evidence, not real-model quality.
- **Local non-generative model:** `extraction.gliner.GlinerExtractor` runs a
  local GLiNER2.5 boundary checkpoint (optional `gliner` extra) through the
  same port: one backend call per operation, closed-vocabulary label
  projection and byte-grounded spans. See
  [the GLiNER backend guide](EXTRACTION_GLINER.md) for device, budget and
  testing policy; offline evidence is
  `tests/test_gliner_extractor.py` and `examples/onto_kg/notebooks/08_gliner_extractor.ipynb`.

Use `extraction.subjects` for subject composition. For existing v1 policies,
recompile the ontology explicitly to schema v2 rather than reinterpreting
persisted policy.

## Rolling discourse context

Extraction stays **single-subject**: one `ExtractionOperation` per chunk, and
every candidate evidence span verifies inside that chunk's own
`ExtractionSubject`. Earlier results may only steer a later proposal through an
explicit bounded window (`processing/agentic/discourse.py`):

- `DiscourseWindow` is one immutable snapshot fixed by `capture_id`,
  `info_horizon`, ordered records and `DiscourseLimits`
  (`max_entities`/`max_relationships`/`max_context_bytes`). Its `context_id`
  binds capture, horizon and order, so equal content in a different capture or
  at a different horizon is a different window.
- `RollingDiscourse` is the host-side selector. It refuses non-approved records
  and records whose `Visibility.available_at` (including review) exceeds the
  window horizon. It dedupes by ID, rolls oldest-first within the incoming
  record kind, accounts each admission once, and shares one
  byte budget across records and evidence (budgets count serialized payload bytes, not
  fixed-length digests); a record that cannot fit even after rolling older ones
  out is refused without eviction. Direct construction, worker replay and JERE
  also check the assembled snapshot.
- **Migration:** use the frozen `DocumentRevision.revision_id` as
  `capture_id`. Pass exactly the cited, delivered `EvidenceRecord` values via
  `rolling.window(evidence=...)`; leave space for these in the byte budget.
  JERE and queued jobs require each record to cite evidence from this revision
  with matching source, content and trusted receipt. Every cited span must end
  before or at the next subject's start. Overlapping supports are ineligible.
  The window cutoff cannot exceed the operation's information horizon.
  Rebuild old windowed jobs from the approved pinned context. `discourse-window-v2`
  covers the evidence payload and invalidates windowed cache entries only.
- `JereExtractor(discourse=...)` merges the window into its existing
  `known_entities`/`known_relationships` (window first, no duplicate IDs) and
  puts `discourse.context_id` in the cache identity, so a windowed attempt can
  never hit an unwindowed cache entry or vice versa. `JereJobSpec.discourse`
  carries the same snapshot through the worker queue file.
- The window holds read records only: it mints no canonical IDs, approves
  nothing and never widens scope or exposure. Reusing a published canonical ID
  still requires that the record was actually exposed to the operation
  (`ExtractionCandidates.grounded_references`).

**Breaking (one-time JERE cache invalidation):** the discourse identity joined
the cache key, so `JERE_CACHE_NAMESPACE` moves `jere-neutral-v4` → `v5`,
`JERE_METHOD_VERSION` `2` → `3` and `JereExtractor.version` `2` → `3`.
Existing JERE caches stop hitting exactly once; `discourse=` is an optional
keyword and no public call signature changed. Cross-chunk *claims* are not
extraction output — they stay the reviewed synthesis path
([cross-chunk synthesis](CROSS_CHUNK_SYNTHESIS.md)).

Evidence: `tests/test_discourse_context.py` and
`examples/onto_kg/notebooks/13_discourse_context.ipynb`.

## Stage-contextualized logging

`synirmos.core.logging` (also re-exported from `synirmos`) provides stdlib-only,
`ContextVar`-backed structured logging controlled at top level via the
`SYNIRMOS_LOG_LEVEL` environment variable (`DEBUG`, `INFO`, `WARNING`, `ERROR`,
`CRITICAL`) or programmatically via `configure_logging()` / `set_log_level()`.
Processing stages bind hierarchical stage labels via `log_stage(...)` (for
example, `extraction.jere`, `extraction.jere.tool`, `extraction.validation`,
`resolution.linking`, `publication`, `indexing.lancedb`, `retrieval.indexed`,
`llm.provider`) and automatically redact credential-like keys (`api_key`,
`token`, `secret`, `password`, `authorization`).

## Evidence and related guides

Tests: `tests/test_extraction.py`, `tests/test_extraction_seam.py`,
`tests/test_fake_evidence_offsets.py`, `tests/test_gliner_extractor.py`,
`tests/test_jere_basic.py`, `tests/test_jere_prompts.py`,
`tests/test_logging.py`, and `tests/test_knowledge_contracts.py`.
Offline example: `examples/onto_kg/notebooks/D4_extraction_profiles.ipynb`.

See [contracts](EXTRACTION_CONTRACTS.md), [compilation](ONTOLOGY_COMPILATION.md),
[validation/staging](GUIDED_EXTRACTION.md) and [publication](RESOLUTION.md).
For replay and recovery limits see [runtime composition](RUNTIME_COMPOSITION.md).
