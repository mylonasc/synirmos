# Scoped search and cited retrieval (#4 and #7)

[#4](https://github.com/mylonasc/synirmos/issues/4) exposes ranked graph
references from a scoped sidecar. [#7](https://github.com/mylonasc/synirmos/issues/7)
consumes those references to load selected graph records and return citations.
Neither changes document capture, extraction, review, or publication.

![Three workflows: build the index from approved text; search with the full-context bridge; or rank first and load selected graph records for citations.](assets/issue-4-scope.svg)

| Workflow | Component and behavior |
| --- | --- |
| Build a generation | [`HybridVectorGraphStore.build`](../src/synirmos/storage/hybrid.py) uses a complete approved graph selection to build the sidecar. Vectors stay outside the graph. |
| Rank candidates (#4) | [`open_candidates`](../src/synirmos/storage/hybrid.py) borrows the generation at the exact scope and pin. Choose lexical, vector, or hybrid search with optional record-kind and metadata filters before ranking. Hits carry the record ID, version ID, generation-qualified reference, and ranking information. This path does not reproject the graph. |
| Retrieve cited context (#7) | [`retrieve_indexed`](../src/synirmos/retrieval/indexed.py) verifies the pinned ontology, ranks chunks, follows `MENTIONS` and approved ontology predicates, checks graph record versions, and assembles citations. It uses explicit graph IDs. |
| Run without an index | [`retrieve`](../src/synirmos/retrieval/retriever.py) remains the separate lexical reference. Existing hydrated hybrid `search` and `resolve` continue to use the complete-selection bridge. |
| Induce terms or review in Studio | No new dependency on the index. Induction can borrow a scoped reader; Studio stays review-only. |

The indexed query no longer loads every graph record. It can still scan
relation metadata in the bounded sidecar, and the backend authenticates the
snapshot; these are not physical-work guarantees. A stale or retired generation
fails explicitly. Logical retirement does not delete retained files or backups.

Benchmarking, tuning, workload targets, and new configuration are deferred
until explicitly requested. See the [usage guide](RETRIEVAL.md#indexed-retrieval)
and run the offline example:

```bash
uv run --extra rag python -m examples.onto_kg.indexed_retrieval
```
