# D3 scoped context readers

Initial D3/#14 checkpoint: empty, in-memory and graph-backed providers share
`ContextProvider` selection with pinned scope enforcement. `GestaltScopedReader`
plus `PinnedReadSession` enforce one `GraphScope` over a pinned
`through_commit` history prefix; `GraphContextProvider` borrows that reader
without broadening it. Run
`examples/onto_kg/notebooks/D3_context_providers.ipynb` offline (disposable
LMDB only, no agent/model/network).

## Scope before ranking

Providers filter by `GraphScope.includes` before any text/predicate ranking:
source instance, collection, approval and `ReadPoint` (valid time plus
information horizon). Empty scope means none, never an implicit wildcard.
Staged (`proposed`) records are excluded by default approval sets. Future
observations stay invisible even with an old valid time; the older visible
version wins by `(valid.start, info_horizon, commit)`. Retractions hide prior
assertions and are never resurrected. Endpoints must be visible and delivered;
referenced evidence must be visible and delivered. Missing/invisible evidence
drops dependents rather than inventing records.

## Pinned sessions, no hidden work

`GestaltReadSessionFactory.open(scope)` checks readiness without repairing,
captures the latest temporal commit as `through_commit` and hands out one
borrowed reader. All history scans pass `through_commit`, so concurrent writes
stay invisible until a new session. Close invalidates the reader on every path;
reuse across tool calls needs no new handle. Reads never create handles or
repair indexes; missing/stale indexes raise `IndexNotReadyError`. Candidate
counts include scanned IDs plus versions; `max_candidates`/`max_read_bytes`
raise `ReadLimitError` with actual usage, while `max_results`/`max_output_bytes`
truncate with continuation. Character/byte caps are not RSS/time guarantees.

## Extension boundary

`EmptyContextProvider` proves truncation differs from empty.
`InMemoryContextProvider` is the offline oracle for parity; descriptions alter
its artifact fingerprint and thus result identity. Graph reads support only
evidence-free assertions in this slice; evidence-backed extraction stays in D4.
Full-text ranking, ANN/vector search and persistent sessions are later slices.
