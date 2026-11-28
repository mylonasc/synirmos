# Dynamic ontology-driven retrieval (lexical entry PoC)

Slice 7 minimal checkpoint (#7): lexical top-k chunks, `MENTIONS` hop and
`contextualizing`-tagged bounded traversal over pinned scopes. Tag updates in a
new approved release change traversal with no retriever code change. Vectors and
ANN remain deferred to #29; this PoC uses text matching as the bounded entry.
Run `examples/onto_kg/notebooks/05_dynamic_retrieval.ipynb` offline.

Scope, horizon and pinning precede ranking; fan-out/hops/token budgets bound
traversal; citations reference chunk/entity IDs. Metrics log top-k, counts and
candidate work; recall claims need a declared workload/SLO (not claimed here).
