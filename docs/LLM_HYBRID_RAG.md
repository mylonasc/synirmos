# LLM providers and local hybrid retrieval

Synirmos provides an object-oriented, provider-agnostic LLM integration layer
(`synirmos.integrations.llm_providers`) supporting interchangeable OpenAI
(including OpenAI-compatible gateways such as local Strata) and Ollama chat and
embedding models. An optional LanceDB index combines full-text and vector
search over scoped projections. It ranks candidate context; the same-pin
[cited graph retriever](RETRIEVAL.md) owns ontology-guided traversal and
citations.

## Provider architecture and factory

Install the extras you use: `uv sync --extra rag --extra openai` or
`uv sync --extra rag --extra ollama`. Neither the base install nor importing
the provider modules requires the optional SDKs or network credentials.

The integration seam centers on three abstractions in
`synirmos.integrations.llm_providers`:

- **`LLMProvider[ConfigT]`** (`base.py`): Abstract base class implemented by
  `OllamaProvider` and `OpenAIProvider`. Translates portable
  `ChatModelConfig` and `EmbeddingModelConfig` settings into lazy LangChain
  `BaseChatModel` and `Embeddings` instances without issuing network requests at
  construction time. Credentials use `pydantic.SecretStr` and are excluded from
  `repr`, logs, and deterministic option fingerprints.
- **`LLMProviderFactory` / `default_factory`** (`factory.py`): Registry-backed
  factory mapping provider names (`"ollama"`, `"openai"`, or custom registered
  subclasses) and typed/dict configs (`OllamaProviderConfig`,
  `OpenAIProviderConfig`) to concrete `LLMProvider` instances.
- **Explicit catalog discovery**: `provider.list_models()` queries
  `GET /models` (OpenAI / OpenAI-compatible endpoints) or `GET /api/tags`
  (Ollama) only when explicitly called, returning `tuple[ModelDescriptor, ...]`
  without running inference.

```python
from synirmos.integrations.llm_providers import (
    ChatModelConfig,
    EmbeddingModelConfig,
    LLMProviderFactory,
    OllamaProviderConfig,
    OpenAIProviderConfig,
)

factory = LLMProviderFactory.default()

# Swap providers by changing only the provider config:
provider = factory.create_provider(
    OpenAIProviderConfig(base_url="http://127.0.0.1:8080/v1", check_embedding_ctx_length=False)
)
# or: provider = factory.create_provider(OllamaProviderConfig(base_url="http://127.0.0.1:11434"))

chat = provider.build_chat_model(ChatModelConfig(model="gpt-4.1-mini", temperature=0.0))
embedder = provider.build_embedding_model(
    EmbeddingModelConfig(model="text-embedding-3-small", dimensions=512)
)
```

Low-level module helpers `ollama.build_chat_model(...)`,
`ollama.build_embedding_model(...)`, `openai.build_chat_model(...)`, and
`openai.build_embedding_model(...)` delegate to the same provider classes.

### Provider-agnostic probing grounds

Downstream consumers accept any `LLMProvider` directly without branching on
vendor SDKs:

- **Hybrid indexing:** `LanceDBHybridIndex.create_indexer(provider, embedding_config, ...)`
  builds both the secret-free `IndexerConfig` and the runtime `EmbeddingModel`.
- **JERE extraction:** `JereExtractor.from_provider(provider, model_config, ...)`
  constructs a provider-agnostic JERE extractor, propagating
  `limits.request_timeout_seconds` into `ChatModelConfig.timeout` when unset.
- **Entity disambiguation:** `LLMDisambiguatingEntityLinker.from_provider(provider, ...)`
  disambiguates ambiguous entity-linking candidates using numbered choices.
- **Ontology induction:** `induction_chat_backend_from_provider(provider, model_config)`
  builds a JSON-mode chat backend for reviewed ontology induction.

For Ollama provenance, `ollama.list_installed_models()` and
`ollama.get_installed_model(name, require_capability="embedding")` (or
`provider.resolve_model(name, require_capability=...)`) expose the installed
tag, SHA-256 digest, and capabilities when advertised. Use the returned digest
for `IndexerConfig.model_revision`, as the Wikipedia example does. OpenAI's
provider uses explicit snapshot/model identifiers as revisions.

The factories themselves do not authorize disclosure or enforce budgets. A
non-local endpoint can receive full indexed text or a query. Budget and
disclosure policy belong to the caller; the sidecar never invokes a chat model.

## Build, reopen and search

`embeddings.hybrid.HybridIndex` is the abstract disk-index contract, independent
of LanceDB and LangChain. `LanceDBHybridIndex` is its local adapter. Items carry
an application-unique ID, kind (`entity`, `relation`, or `chunk`), full text and
arbitrary JSON metadata. The text can combine names, descriptions, predicates,
endpoints and approved evidence excerpts. Only `text` is full-text indexed and
embedded by default. Supply `embedding_text` for a different model input; it
is not included in FTS. Include metadata values in `text` if they should be
keywords as well.

Build an immutable generation at a new local path and reopen using the **same**
`IndexIdentity` and embedding configuration. Use the exact authorized scope's
fingerprint (for example, a verified `GraphScope.fingerprint`, including its
pin), a fingerprint naming the projection/corpus generation, and one naming the
provider, model revision, output dimensions and options affecting vectors. Do
not include credentials. These identities are caller assertions; the adapter
checks the stored identity and vector dimension, not the provider's true weights
or the caller's authorization. Store distinct scope generations separately.

```python
index = LanceDBHybridIndex.build(path, identity, approved_items, embedder)
reopened = LanceDBHybridIndex.open(path, identity, embedder)
hits = reopened.search(
    "river habitat", mode="hybrid", kind="relation", top_k=5,
    metadata_filter=lambda data: (
        data.get("review", {}).get("status") == "approved"
        and "riparian" in data.get("tags", [])
    ),
)
```

Metadata predicates are trusted, in-process callables, not raw SQL or code to
accept over an API. They may inspect any keys and nested values, combine
conditions, and be compiled from a higher-level filter language. This version
scans metadata for the chosen population and passes eligible row ordinals to
LanceDB **before** either ranking leg. Predicate errors propagate; no results
are silently widened. Kind and metadata filters narrow an already-authorized
population: neither can authenticate access. Callers must scope rows, endpoints,
and evidence before indexing, not use a global sidecar then filter the top-k.

- **Lexical:** LanceDB's native BM25 on literal match text; no query embedding.
- **Vector:** exact cosine by default. Set `vector_search="ann"` on
  `IndexIdentity` (or on both graph build and search) for native cosine
  `IVF_FLAT`. Builds require at least two items and verify full vector index
  coverage. ANN searches probe one partition and can miss or return fewer
  hits, including with filters; no silent fallback. Both modes apply
  metadata filters before ranking and use normalized float32 embeddings.
- **Hybrid:** reciprocal-rank fusion (`k=60`) over both candidate lists; a row
  can appear in one or both lists. The default per-leg depth is four times
  `top_k` (capped at 1,000); set `candidate_k` to tune it. The returned score
  is specific to the mode. Fusion ties sort by item ID after native ranking;
  ties at a native candidate cutoff are not globally ordered by the adapter.

Build caps: 4,096 rows, 32 MiB logical payload, and 32 documents per embedding
batch. Queries are limited to 16 KiB and at most 1,000 hits/candidates per leg.
These are admission/output limits, not token, deadline, memory or disk SLOs.
Reopen does not re-embed the corpus; missing/incompatible generations error
out rather than being rebuilt on a read. Use trusted, privately permissioned
directories; the format is not an authenticated archive, encrypted store or
crash-durability contract. Rebuild into a new path after projection, model,
approval or access changes. Switching readers and securely retiring stale copies
are host responsibilities; old sidecars contain the original indexed text.
Existing graph history is not rewritten. The new document writer does not
write vectors on chunks. Rebuild old sidecars at a new path.

### LanceDB versions and retention

With LanceDB 0.29.2, writes, FTS creation and ANN creation produced distinct
table versions in a local probe. The adapter publishes the fully indexed
version with a `synirmos-ready` tag and records its numeric version in the
manifest. Reopen verifies the tag and table head, then checks out the numeric
version. A moved tag or external write is rejected rather than followed.
This changes the unreleased sidecar format: rebuild earlier generations at a
new path; no automatic conversion or deletion is performed.

LanceDB exposes version listing, checkout by version/tag, restore, and cleanup
of older versions. These are storage lifecycle tools, not graph authorization
or deletion policies. In particular, deleting a row at the head is not proof
it is gone from retained versions. Do not use restore to recover from grant
revocation. The adapter does not run cleanup; retiring directories, retained
versions, and backups remains the host's responsibility.

## Connect an approved graph snapshot

Use `GraphHybridIndexer` with a JSON-round-trippable `IndexerConfig`, and
`HybridVectorGraphStore` to own scoped generation selection. The configuration
records provider, model, model revision, options fingerprint, dimension,
metric, ANN choice and the versioned projection specification. Inject the
matching live embedder/projector at runtime; neither credentials nor code is
serialized, and the adapter does not attest to the provider's actual weights.
The public LanceDB `describe()` interface reads the recipe, graph identity and
native table version, but does not grant read access.

```python
provider = LLMProviderFactory.default().create_provider(
    OllamaProviderConfig(base_url="http://127.0.0.1:11434")
)
indexer = LanceDBHybridIndex.create_indexer(
    provider,
    EmbeddingModelConfig(model="nomic-embed-text", dimensions=dimension),
    resolve_revision=True,
    projection=DEFAULT_PROJECTION,
)
owner = HybridVectorGraphStore(graph, vector_root, indexer)
generation = owner.build(scope, ledger)
hits = owner.search(scope, generation.generation_id, "river habitat", kind="relation", ledger=ledger)
for hit in hits:
    print(hit.record.relationship_id, hit.evidence, hit.reference.model_dump_json())
    assert owner.resolve(scope, hit.reference, ledger=ledger) == hit.record
```

Build and the hydrated `search`/`resolve` methods admit one complete, gap-free,
approved-only graph selection.
An incomplete response fails with `GraphHybridUnavailable` (gaps and usage);
physical-limit errors propagate. There is no implicit rebuild or lexical fallback.
Chunks contain no vector or embedding model properties. The generation/item IDs
form the link to LanceDB independently of graph writes, so one chunk can belong
to multiple recipe/scope generations without mutating its graph record.

The projection (`graph-hybrid-v5`, `DEFAULT_PROJECTION` v5) indexes only
`Chunk` text, domain `Entity` text fields/labels (including humanized class
names), `MENTIONS`, and domain relations as natural-language triples
(`"<source> <humanized predicate> <target>"` plus the predicate IRI). Non-domain bookkeeping nodes
(`Document`, `Section`, `Evidence`, `OntologyRelease`, `OntologyClass`,
`OntologyProperty`, `OntologyArtifact`, `OntologyBundle`, `OntologyBundleChunk`,
`ReviewedSameAs`, `ReviewedSynthesis`, `RulePack`, `WorldAccessibility`) and
structural edges (`PART_OF`, `NEXT_CHUNK`) are excluded so they do not bloat
embedding calls or pollute top-k rankings. Active `ReviewedSameAs` equivalence
peer/decision IDs are attached in domain entity metadata (without modifying
observed text) so `retrieve_indexed(..., include_inferred=True)` can
authenticate and bridge merged individuals at the pinned snapshot.
`retrieve_indexed()` seeds across `seed_kinds=("chunk", "entity", "relation")`
by default while `LanceDBHybridIndex` caches the last query embedding per
instance so multi-channel vector/hybrid queries embed `query_text` only once,
returning unified relevance-scored `ranked_results` (combining normalized
channel scores, cross-channel graph corroboration, multi-support statement
grouping, and hop decay) alongside relevance-ordered `citations`.
It records graph/version and
evidence IDs; it does not independently embed attached evidence quotes or
serialize arbitrary graph properties into the model input. A search reopens
only the generation matching the current pin, grant, exact admitted context,
projection version and embedding fingerprint. Hits are matched to the pinned
projection; records and attached evidence come from the graph read, not the
sidecar. An ontology selection, history or grant change requires selecting or
building the matching generation. This is a bounded reference composition:
it still admits the complete graph context per operation and does not reduce
native graph traversal work, issue grants, delete old copies, or construct cited
answers. The separate `open_candidates()` path ranks within the already-built,
scope-bound generation without reading the graph corpus again. Combine it with
the [indexed cited retriever](RETRIEVAL.md#indexed-retrieval) to load selected
records and evidence using the same pin.

For richer indexing, configure the indexer with a trusted, deterministic
`text_projection` and an explicit versioned projection specification. It receives the admitted `ContextResult`, current record,
and default text, and returns `GraphIndexText(lexical=…, embedding=…)`. For
example, follow visible `MENTIONS` links from a chunk and append the endpoints'
descriptions to FTS, embedding input, or both. The rendered output is part of
the generation fingerprint; keep projection output ordered and bounded, and
do not fetch out-of-scope neighbors. Tests exercise a chunk enriched from an
actual pinned neighbor.

This supports embedding **text derived from the graph**, not precomputed
**graph vectors** yet. For graph embeddings, use a separately identified
retrieval channel with its own model/training-snapshot fingerprint, dimension,
metric and matching query encoder (or seed-node lookup). Fuse its ranks with
text ranks; do not compare vectors from unrelated spaces in one cosine index.

Build and search share the supplied `BudgetLedger` via `BudgetedEmbeddings`.
Each logical embedding batch/query reserves input UTF-8 bytes, one model call,
and an estimate of one token per four input bytes (rounded up per text).
Charges are taken before dispatch and failed provider calls still count.
Lexical queries do not spend an embedding allowance. This does not meter SDK
internal retries or transport batching, and estimated tokens are not actual
provider token counts. Hosts still own consent and retention policy.

### Invalidation and retirement

The generation ID hashes the exact graph scope (including pin, ontology and
grant), the admitted record versions and rendered projection, and the recipe.
A changed graph input, access scope, pin or configuration selects a different
ID. The owner checks the requested ID before opening the sidecar or calling
an embedding model. For an explicit historical replay, the original scope
must still be authorized and its generation must not be retired.

`owner.retire(generation_id)` persists a tombstone in the owner's root. Search,
resolve and build reject that ID even after reopening the owner. This is a
trusted administrative action, not automatic detection of access revocation.
Use one live owner per private root; the implementation does not coordinate
multiple processes or govern direct filesystem access. Logical retirement does
not erase LanceDB files or backups. Physical deletion and retention policies
remain deployment responsibilities. Do not remove tombstones when removing
retired data if the retired IDs must stay blocked.

## Verification and limits

Run the low-level fixture or the full Ollama-backed demo:

```bash
uv run --extra rag python examples/onto_kg/hybrid_search.py
uv run --extra rag --extra ollama --extra gliner python examples/onto_kg/document_hybrid_search.py --provider ollama
uv run --extra rag --extra openai --extra gliner python examples/onto_kg/document_hybrid_search.py --provider openai
uv run --extra rag --extra openai --extra ollama python scripts/check.py
```

The second and third commands run the full document path using either Ollama or
OpenAI/OpenAI-compatible embeddings via `LLMProviderFactory` and
`LanceDBHybridIndex.create_indexer(...)`: read the attributed, pinned
[Wikipedia excerpt](../examples/onto_kg/assets/README.md), chunk it into
paragraphs, propose entities and relations with a local GLiNER2.5 checkpoint
over a broad RAG schema compiled from a versioned `OntologyRegistry` release
(`demo:rag-schema-v3`), explicitly review and publish the proposals, then build and
query the hybrid store. It uses an installed Ollama embedding model (default
`qwen3-embedding:latest`, CPU, 512 dimensions) and records its digest in the
recipe. It runs BM25 and exact cosine vector retrieval in LanceDB and verifies
the relation's source byte span. Projected metadata includes `record_type`
(`entity`, `relation`, or `chunk`); examples filter for either or both graph
record types before ranking. Domain-relation search is restricted to the
schema's predicates, excluding bookkeeping edges such as `MENTIONS`.
The scoped read carries an explicit bounded budget sized for the fixture.
Select or build a generation with a projection that includes `record_type`.
The default extractor is GLiNER
(`--extractor rule` keeps the narrow lead-pattern smoke without torch);
the automated smoke test uses the rule path with Ollama HTTP fixture responses, not live inference.
Open the generated `rag-neighborhood.html` to compare the full approved graph
with the relation hit's one-hop selection, both from the same snapshot. Set
`--graph-output PATH` to write the standalone HTML elsewhere.

Automated tests use real LanceDB and fixture embeddings, and construct both
provider SDKs without network calls. They do not benchmark semantic quality or
ANN performance. The pinned graph integration is exercised by
`pytest tests/test_graph_hybrid.py` against real GestaltDB and LanceDB. Exact
fixture recall and embedding accounting are not semantic or scale evidence.
Automated revocation orchestration and physical retention/erasure remain host
responsibilities. ANN support is verified functionally. Search hits are candidate context,
not cited answers.
