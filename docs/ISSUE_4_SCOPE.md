# Issue #4: Where scoped embedding search fits

[#4](https://github.com/mylonasc/synirmos/issues/4) owns the acceptance of
**candidate search over an approved, pinned corpus**. The lexical graph and
the search implementation already ship in Synirmos 0.3.0. What is missing is
evidence for **which workloads this search supports**, at what cost, and when
approximate nearest-neighbor search (ANN) is preferable to exact search.

## What runs today

Solid arrows are shipped data flows. Dashed arrows show optional use or a
possible future handoff. Blue marks the components whose behavior #4 needs to
characterize, not components that need replacing.

```mermaid
flowchart TB
    DOC["Captured document revision"] --> CHUNK["Parse + chunk<br/>Occurrence IDs and original byte spans"]
    CHUNK -->|DocumentMapper| KG[("GestaltDB<br/>Chunk text, approved facts and source evidence<br/>No vectors on graph records")]
    CHUNK --> EXTRACT["Ontology-guided extraction → review → publication"]
    EXTRACT -->|approved records and evidence| KG

    KG -->|approved scope + exact pin| READ["Scoped graph reader"]
    READ -->|complete admitted selection| BRIDGE["HybridVectorGraphStore + GraphHybridIndexer<br/>Scope checks and text projection"]

    subgraph SEARCH["Candidate search boundary — #4 acceptance"]
        CONFIG["IndexerConfig + budgeted embedder<br/>Model revision, dimensions, metric and projection"]
        INDEX[("LanceDB generation<br/>Full-text, exact cosine, optional IVF ANN")]
        CONFIG -->|embed projected text and queries| INDEX
    end

    BRIDGE -->|build: project approved chunks, entities and relations| INDEX
    BRIDGE -->|search: verify scope and matching generation first| INDEX
    INDEX -->|ranked candidate items| HIT["Graph search hits<br/>Match IDs to records and evidence already read at that pin"]
    BRIDGE -->|already-admitted records and evidence| HIT
    HIT --> DEMO["Hybrid document search demo<br/>Inspect matching records and source evidence"]

    READ -->|complete admitted context| RET["Cited retrieval today<br/>Lexical seeds + ontology-guided traversal"]
    INDEX -. proposed ranked-ID handoff, not wired today .-> NEXT["#7: index-first retrieval<br/>Fetch matching IDs, permitted neighbors and evidence at the same pin"]
    READ -. optional KnowledgeReader context .-> INDUCT["Reviewed induction<br/>No direct LanceDB dependency"]

    classDef affected fill:#dbeafe,stroke:#2563eb,color:#172554
    classDef future fill:#f3e8ff,stroke:#7e22ce,color:#3b0764,stroke-dasharray: 5 3
    class BRIDGE,CONFIG,INDEX affected
    class NEXT future
```

The current bridge reads and projects a **complete scoped graph selection on
each build, search or resolve operation**. It does not re-embed the indexed
corpus on search. `top_k=10` limits the result, not the graph read. For #7,
the handoff is ranked IDs from an authorized generation, followed by selective
reads; it is **not** a call to the existing full-context search bridge as-is.

## Which workflows change?

| Workflow | Components | #4 effect and boundary |
| --- | --- | --- |
| Capture and publish | [Chunker](../src/synirmos/parsing/chunking.py), [document mapper](../src/synirmos/storage/mappings/document.py), extraction/review | No new parser, graph schema, write path, or extraction behavior. Existing chunks and approved records are inputs. |
| Build or reopen a generation | [GraphHybridIndexer](../src/synirmos/retrieval/graph_hybrid.py), [HybridVectorGraphStore](../src/synirmos/storage/hybrid.py), [IndexerConfig](../src/synirmos/embeddings/hybrid.py), [budgeted embeddings](../src/synirmos/embeddings/budgeted.py) | Verify what fits and report build/reopen cost. Preserve exact binding to scope, pin, model and projection. Compare build/projection/embedding costs separately. |
| Rank candidates and inspect hits | [LanceDB adapter](../src/synirmos/integrations/lancedb.py), [hybrid example](../examples/onto_kg/document_hybrid_search.py) | Compare exact and ANN with the same eligible records, query vectors and filters; measure recall against exact, latency and resource cost. Measure graph admission separately from ranking. Candidate hits are not cited answers. |
| Change access or retire a generation | [Hybrid store and LanceDB lifecycle](LLM_HYBRID_RAG.md#invalidation-and-retirement) | [#29](https://github.com/mylonasc/synirmos/issues/29) owns the operational exercise. A persisted tombstone already rejects reuse through the owner; it does not erase files, historical table versions or backups. |
| Follow ontology policy and cite sources | [Reference retriever](../src/synirmos/retrieval/retriever.py) | [#7](https://github.com/mylonasc/synirmos/issues/7) owns selective graph reads, permitted traversal and citation quality/cost. The reference currently uses lexical seeds. It does not call LanceDB. |
| Induce ontology terms or review a document in KG Studio | [Induction runner](../src/synirmos/processing/ontology/induction.py), [KG Studio](../apps/kg-studio/README.md) | No direct change. Induction can borrow a scoped reader and could benefit from #7; Studio does not use this index for extraction review. [#17](https://github.com/mylonasc/synirmos/issues/17) verifies the integrated workload rather than the ranker alone. |

## Suggested acceptance to agree before implementation

| Decide | Suggested starting point |
| --- | --- |
| **What corpus should #4 promise?** | Use chunks as the primary workload and keep entity/relation search as regression coverage. Name corpus sizes, total indexed bytes, scope selectivity, projection, embedding model/dimension and hardware. Decide whether to raise today's build caps (4,096 rows and 32 MiB logical payload) or publish them as the supported envelope. A bigger sidecar-only benchmark does not, by itself, extend the graph bridge's supported envelope. |
| **What passes?** | Pick `k`, a minimum ANN recall versus exact on the same scoped queries, a latency target (e.g. p95), and build/disk budgets. Record cold and warm runs; separate graph admission and projection, provider work, and sidecar ranking. Use exact search where ANN does not earn its complexity. ANN recall versus exact is **not** semantic relevance; if #4 must prove relevance too, add a small labeled query set and name that as a separate gate. |
| **Which lifecycle guarantees block #4?** | Require scope-before-ranking, rejection of incompatible or retired generations, and authorized replay at old pins. Have #29 document and exercise the operator's revoke/retire/rebuild steps. Decide explicitly whether automated revocation and physical erasure are prerequisites or deployment follow-ups; do not equate logical refusal with deletion. |
| **What does #7 get?** | A measured ranking contract for authorized, generation-qualified candidates: IDs, ranking/score and explicit failure behavior. Require no global top-k followed by access filtering. Keep selective reads, ontology hops, citations and end-to-end answer/context metrics in #7, not #4. |

**Proposed issue wording:** “Validate scoped candidate ranking over a declared
chunk workload. Publish the supported exact/ANN envelope, benchmark report and
generation lifecycle checks. Provide generation-qualified candidate IDs to
consumers. Exclude selective graph hydration, ontology traversal and citations
(#7), and cross-feature workload certification (#17).”

The most useful scope decision is the **minimum workload that counts as a
pass**. Without a target corpus size, representative filter selectivity and
a recall/latency trade-off, “supports larger corpora” has no testable endpoint.
These are proposed acceptance choices, not performance claims or changes to
the GitHub dependency graph.
