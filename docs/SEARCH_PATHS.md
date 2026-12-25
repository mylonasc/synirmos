# Scoped search and cited retrieval

The index ranks graph references. The retriever uses those references to load selected graph records and return citations.
Neither changes document capture, extraction, review, or publication.

![Three workflows: build the index from approved text; search with the full-context bridge; or rank first and load selected graph records for citations.](assets/search-paths.svg)

| Workflow | Component and behavior |
| --- | --- |
| Local unified retrieval (S4) | [`KnowledgeBase.sync_index`](../src/synirmos/workspace.py) and [`KnowledgeBase.retrieve`](../src/synirmos/workspace.py) unify `lexical` (BM25), `vector`, `hybrid` (RRF), and `graph` (IDs/labels/predicates) into a bounded [`RetrievalContext`](../src/synirmos/retrieval/context.py) with `.to_json()` and `.to_markdown()`. `graph` needs neither `synirmos[rag]` nor embeddings; `lexical` needs a built LanceDB generation (0 query embeds); `vector`/`hybrid` need `synirmos[rag]`, `sync_index()`, and `embeddings` (reusing 1 query embedding across chunk/entity/relation channels). Stale writes, ontology/embedder changes, and unindexed historical `as_of` pins fail closed with `StaleIndexError`. |
| Build a governed generation | [`HybridVectorGraphStore.build`](../src/synirmos/storage/hybrid.py) uses a complete approved graph selection to build the sidecar. Vectors stay outside the graph. |
| Rank candidates | [`open_candidates`](../src/synirmos/storage/hybrid.py) borrows the generation at the exact scope and pin. Choose lexical, vector, or hybrid search with optional record-kind and metadata filters before ranking. Hits carry the record ID, version ID, generation-qualified reference, and ranking information. This path does not reproject the graph. |
| Retrieve cited context (governed) | [`retrieve_indexed`](../src/synirmos/retrieval/indexed.py) verifies the pinned ontology, ranks chunks, follows `MENTIONS` and approved ontology predicates, checks graph record versions, and assembles citations. It uses explicit graph IDs. |
| Run without an index | [`retrieve`](../src/synirmos/retrieval/retriever.py) remains the separate no-index lexical reference (not BM25). Existing hydrated hybrid `search` and `resolve` continue to use the complete-selection bridge. |
| Induce terms or review in Studio | No new dependency on the index. Induction can borrow a scoped reader; Studio stays review-only. |

The indexed query no longer loads every graph record. It can still scan
relation metadata in the bounded sidecar, and the backend authenticates the
snapshot; these are not physical-work guarantees. A stale or retired generation
fails explicitly. Logical retirement does not delete retained files or backups.

See the [usage guide](RETRIEVAL.md#unified-local-retrieval)
and run the offline examples:

```bash
uv run --extra rag python -m examples.onto_kg.agent_context
uv run --extra rag python -m examples.onto_kg.indexed_retrieval
```
