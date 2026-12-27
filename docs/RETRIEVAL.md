# Same-pin ontology-driven reference retrieval

The small-corpus reference uses approved policy, persisted native compilation
bindings and source evidence. Run
`examples/onto_kg/notebooks/05_dynamic_retrieval.ipynb`. Its synthetic annotations
are explicitly human-curated; this is not extraction/model quality evidence or
the final public-document demo.

The optional [LanceDB sidecar and graph bridge](LLM_HYBRID_RAG.md) add hybrid
candidate ranking for approved pinned corpora, with hits resolved to graph
records and evidence. They do not replace this reference's policy traversal or
citation checks.

## Authority and composition

The trusted runtime selects an `OntologyContextProvider` and borrowed reader;
agents/caller data do not select providers, grants or releases. Use:

```python
retrieve(query, scope, reader=session.reader, ontology=provider,
         expected_release_id=mapper.release_id(version))
```

The provider selects policy; the API does not accept a `release=` override.
An optional expected qualified activation ID is a guard, never authorization. Scope must be the
borrowed reader's exact scope/pin and **approved-only**, granting the domain,
ontology and evidence sources/collections together. Missing ontology authority,
future/unapproved releases, changed pins or unexpected activation fail explicitly.

The neutral port/value live in `processing.ontology.context`, without storage
or native framework imports. `GraphOntologyContextProvider` is the concrete
runtime-configured adapter: it reads once through that borrowed reader, requires
COMPLETE output, verifies exact artifact/membership/activation and recomputes the
persisted native binding. It never opens another reader, changes scope or repairs
indexes. Model-supplied `ApprovedOntologyContext` objects are not authenticated
merely by constructing/deserializing them; host provider/reader selection remains
the trust boundary, as for `ScopeGrant`.

## One admitted context, not a false indexed-work guarantee

The provider returns the same complete context it verified. The bounded reference
does lexical matching/top-k, MENTIONS seeding and active contextualizing-predicate
traversal over that one admitted selection. It never ranks a continuation prefix
as complete or repeats whole-scope reads per hop. Hops/fanout bound traversal;
record/output-byte ceilings bound admitted corpus output. Native physical work
remains unknown and requested candidate/read-byte/RSS/deadline guarantees are
refused before session work. These limits do not certify physical work, model
tokens, RSS, latency or larger-corpus indexing. Scopes too large for complete
admission fail instead of returning incomplete recall as ordinary top-k.

Metrics include the whole admitted context's usage (including ontology/evidence),
with unknown counters preserved. Result metadata binds its scope/snapshot,
admitted-context fingerprint, activation and exact compilation artifact. This
is not a model exposure receipt; a host must account for what it actually sends.

## Citations, not entity IDs disguised as proof

Citations contain scoped approved evidence ID/native version, original source
span/content digest, quote and source instance. Citation assembly requires a
complete mapped span/quote with matching encoded length. It relies on the trusted
publication path to have verified the quote against captured bytes; it performs
no hidden source acquisition. The curated notebook/tests explicitly verify
returned quotes against original immutable bytes. Changing the ontology tag
changes traversal without changing retrieval code; reopening an old pin keeps
the previous traversal.

Selected records without usable evidence produce PARTIAL/gaps and explicit
`uncited_record_ids`; chunk/entity IDs are never substituted as citations.
Manually seeded records without evidence remain partial. Native entailment does
not approve a fact.

## Indexed retrieval

For a scope that pins an **exact approved ontology activation**, build a
generation with the existing [hybrid store](LLM_HYBRID_RAG.md) and use the
opt-in indexed path:

```python
with owner.open_candidates(scope, generation.generation_id, ledger=ledger) as candidates:
    ranked = candidates.search("river habitat", kind="chunk", mode="lexical")
    cited = retrieve_indexed(
        "river habitat", candidates=candidates, ontology=GraphOntologyContextProvider(),
        mode="lexical", top_k=3, max_hops=2, max_fanout=10,
    )
```

Import `retrieve_indexed` from `synirmos.retrieval.indexed` and
`GraphOntologyContextProvider` from `synirmos.storage.mappings.ontology`.
`search()` is useful on its own; `retrieve_indexed()` runs its own chunk ranking,
so a caller that only needs citations can skip the first call. The session uses
the same private generation and authenticated graph pin until it closes.
Generation identity and format are unchanged: matching existing generations
need no rebuild. There is no fallback to current data or to the lexical retriever.

The indexed path verifies the exact policy before ranker dispatch, then reads
selected graph records, version-checked links, and evidence by ID. Both `MENTIONS`
and policy traversal are bounded. Logical graph read usage is cumulative across
policy and hydration calls. Some metadata filtering and neighborhood discovery
scan the bounded sidecar; native pin authentication still does work. No physical
work or performance guarantee is implied.

Run `uv run --extra rag python -m examples.onto_kg.indexed_retrieval` without
credentials, a network model, or user data.
For the same workflow in the context of capture, extraction, review, and
publication, see section 7 of the
[quickstart notebook](../examples/onto_kg/notebooks/00_quickstart.ipynb).

## Opt-in inferred traversal

Traversal is **observed-only by default**. Passing `include_inferred=True` (to
`retrieve()` or `retrieve_indexed()`) additionally follows *single declaration
steps* from the pinned release's own `SubPropertyOf`, `InverseOf` and `Symmetric`
declarations. Run `examples/onto_kg/notebooks/11_inferred_retrieval.ipynb`.

What that means contractually:

- Derived edges are returned only under a separate `derived` key, each labeled
  with its `derivation` (`subproperty`/`inverse`/`symmetric`) and the
  `base_relationship_ids` of the **observed** relationships that ground it.
  `traversed` stays observed-only and includes those bases; a derived edge is
  never presented as a stored record, and an already-observed pair is never
  re-reported as derived.
- The gate is retrieval policy, not entailment: a step fires only when its base
  or derived predicate is contextualizing-and-active in the pinned release.
  What this admits is therefore always a subset of what the native program
  entails at the same pin; the notebook checks that containment against point
  reasoning and shows the same leaf evidence on both sides.
- Rule composition and transitive closure are **not** synthesized here. They
  stay native entailment, reported with proofs by point reasoning
  (`storage.point_reasoning`). The output's `inference.note` says so explicitly,
  and `inference.declarations` counts what the pin declared.
- Only positive, approved, world-state edges ground a derivation. Negative
  claims, belief worlds and staged/unapproved history never traverse and never
  derive; nothing is auto-merged or silently rewritten.

Breaking/version note: this is additive for callers and stored snapshots —
`retrieve()` and `retrieve_indexed()` only *gain* the `derived`/`inference`
keys and the `derived_edges` metric, and default-off output is byte-identical.
The `CandidateSession` port (`retrieval.indexed`) gains a required
`incoming(target_ids, predicates, *, fanout)` method, so **host-implemented
candidate sessions must supply it**; `storage.hybrid.ScopedGraphCandidates`
does, mirroring the same positive world-state adjacency.

## Unified local retrieval

Local workspaces (`KnowledgeBase`) expose one request path (`kb.retrieve(...)`)
returning a bounded, cited `RetrievalContext` (`passages`, `entities`,
`relations`, `inferences`, `citations`, `diagnostics`, `.to_json()`,
`.to_markdown()`):

```python
with KnowledgeBase.open(root, ontology=ontology, embeddings=embedder) as kb:
    kb.sync_index()
    ctx = kb.retrieve("How does Gateway authenticate?", mode="hybrid", hops=1, max_tokens=1500)
    print(ctx.to_markdown())
```

| Mode | Requires `synirmos[rag]` & `sync_index()` | Requires `embeddings` | Query embed calls | Notes |
| --- | --- | --- | --- | --- |
| `graph` | No | No | `0` | Direct `entity_ids`/`relationship_ids`, `labels`, `predicates`, or query + bounded `hops`/`fanout` at any current or historical pin. |
| `lexical` | Yes | No (if index already built) | `0` | LanceDB BM25 (`MatchQuery`) across `seed_kinds` + ID-hydrated graph expansion. Never falls back to a non-BM25 scorer. |
| `vector` | Yes | Yes | `1` | LanceDB cosine similarity across `seed_kinds`; single query embedding reused across channels. |
| `hybrid` | Yes | Yes | `1` | LanceDB BM25 + cosine RRF fusion across `seed_kinds`; single query embedding reused across channels. |

- **Same-pin historical context:** pass `as_of=T` to pin both validity and
  knowledge horizon to `T`, or pass `valid_time` and `info_horizon` separately.
  Indexed historical queries require an explicit `kb.sync_index(as_of=T)` (or
  matching `valid_time`/`info_horizon`); a missing historical generation raises
  `StaleIndexError` and never falls back to current data.
- **Fail closed:** any write/replacement/withdrawal, ontology change, or
  embedder change invalidates the current pin (`StaleIndexError`) until
  `kb.sync_index()` runs. `hops=0` permits seed-only retrieval. `diagnostics`
  reports `metadata_scans`, `hydrated_records`, `embed_calls`, `token_budget`,
  `estimated_tokens`, `truncated`, and `generation_id` separately.
- **Metadata filters & SQL pushdown (S5):** pass `filters={...}` (constrains
  seeds, traversal, and returned citations) and/or `seed_filters={...}` (narrows
  starting points only so e.g. a Python seed can reach allowed project docs).
  Supported operators: scalar equality, list membership, `$eq`, `$ne`, `$in`,
  `$nin`, `$prefix`, `$gte`/`$gt`/`$lte`/`$lt`, `$exists`. Typed columns (`path`,
  `project`, `repository`, `date`, `source_kind`, `language`, `author`,
  `ontology_class`, `predicate`, `source_instance`, `labels`) push into safe
  LanceDB SQL prefilters on both BM25 and vector channels before top-k (`0`
  Python callback scans); extra metadata is preserved and filtered explicitly
  before top-k (reported in `metadata_scans`). Invalid fields/operators fail
  closed (`ValueError`). Shared multi-owner entities filter individual supports
  so cross-project citations are never leaked.
- **Bounded ontology reasoning (S5):** pass `entity_types=[...]`,
  `include_subclasses=True`, `relations=[...]`, and `reasoning=True` (with
  `max_inferences` / `max_reasoning_steps` bounds). Uses the S1 `Ontology` for
  subclass expansion, subproperty, inverse, symmetric, cycle-guarded transitive,
  and property-chain derivations over admitted positive edges only. Asserted
  facts stay in `relations`; inferred facts appear only in `inferences` with
  `derivation`, `base_relationship_ids`, and visible `citation_ids` (never
  persisted or visible to ordinary `kb.cypher(...)`).
- **Incremental sync, recovery & retirement (S7):** every write report exposes
  `report.index_ready`, and `kb.index_status()` inspects readiness without
  mutating files or invoking embeddings. `kb.sync_index()` incrementally diffs
  against the previous sealed generation under matching `embedding_fingerprint`
  (reusing vectors for unchanged and metadata-only items; `0` embeddings on
  unchanged replay or deletions), stages atomically in a temporary directory,
  and publishes `index/pins.json` only after verification so active pinned
  readers stay consistent across crashes. Pass `force_rebuild=True` as the full
  repair oracle, `retire_previous=True` or `kb.retire_index(generation_id)` for
  durable logical retirement (files preserved on disk for backup/audit), and
  `vector_search="ann"` to opt into IVF_FLAT ANN indexing (characterized
  separately from exact cosine search). Older schema generations fail closed
  (`StaleIndexError`) and require an explicit rebuild rather than silent
  in-place migration.
- Run `uv run --extra rag python -m examples.onto_kg.agent_context`,
  `uv run --extra rag python -m examples.onto_kg.filtered_reasoning`, and
  `uv run --extra rag python -m examples.onto_kg.incremental_sync` offline.

## Verification

Tests: `tests/test_incremental_index_sync.py`, `tests/test_filtered_reasoning_retrieval.py`,
`tests/test_unified_retrieval.py`, `tests/test_retrieval.py`,
`tests/test_retrieval_policy.py`, `tests/test_inferred_retrieval.py` (opt-in inverse/subproperty/symmetric steps,
negative/unapproved non-grounding, observed-duplicate suppression, native
point-reasoning conformance and indexed `incoming` parity). The approved
extraction-to-citation vertical is exercised in `tests/test_publication.py` and
`tests/test_final_demo.py`.
