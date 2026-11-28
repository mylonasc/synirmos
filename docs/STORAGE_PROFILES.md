# D1 storage/profile migration

Status: incremental implementation under #12, not full D1 acceptance. Neutral
transactional batches and the complete D1 notebook remain to be delivered.

## Existing repository consumers

Continue importing `GraphSink`, `EntityWrite`, `RelationshipWrite`, mappings,
reports, errors and repository constants from `synirmos.storage.graph`. The
facade composes one backend; it does not duplicate persistence. Existing
graph-v1 IDs, property/provenance encoding, per-record commits, corrections,
duplicate handling, repository count defaults and index names are retained.
Pre-extraction mapping hashes and a persisted version-ID golden guard this seam.

Implementation homes now separate responsibilities:

- `storage/records.py`: existing graph-v1 values (not the new neutral contracts).
- `storage/mappings/repository.py`: pure captured Git/GitHub evidence mappings.
- `storage/repository.py`: repository vocabulary and compatibility defaults.
- `storage/backends/gestaltdb.py`: source-independent persistence mechanics.
- `storage/graph.py`: compatibility composition/re-exports.
- `storage/profiles.py`: pure composition, validation, capability/migration plans.

Re-exports stay supported throughout D1–D6 and the provider-neutral consumer
migration (#20). Removal needs an explicit public API/version migration; moving
an implementation is not permission to change persisted keys.

## Explicit generic index lifecycle

`GestaltGraphStore` accepts explicit node/edge property-index requirements and
count vocabularies; it installs no repository defaults. `create`/`open` declare
the requested indexes and close the owned handle if initialization fails.

After deferred writes, the **writer** calls `prepare_reads()`. This barrier
declares missing required indexes, rebuilds deferred indexes, then verifies
`index_statistics()` and freshness. `check_ready()` only verifies. Generic
historical/indexed/traversal/count reads fail with `IndexNotReadyError` instead
of repairing indexes. An undeclared exact-match property also fails explicitly,
since native unindexed lookup can otherwise return a misleading empty result.
The legacy facade alone retains read-time deferred-index repair and the old
unindexed lookup behavior. Neither interface is a scoped knowledge reader:
collection/horizon/approval enforcement and pinned read sessions belong to D3.

```python
from synirmos.core.models import GraphSettings
from synirmos.storage.backends.gestaltdb import GestaltGraphStore

with GestaltGraphStore.create(
    GraphSettings(path="data/documents"),
    run_id="document-run",
    node_indexes=("title",),
) as store:
    store.prepare_reads()  # explicit writer-owned readiness barrier
    assert store.label_counts(("Document",)) == {"Document": 0}
```

This example uses no repository configuration, Git, model or transport. The
backend owns its handle; `close()` is idempotent. Do not open the same LMDB path
with independently owned handles concurrently.

## Property codecs and temporal boundaries

Neutral `core.graph.Properties` is immutable and JSON-only. Legacy graph-v1
values retain their existing property types and identity codec. Default native
JSON does **not** serialize Python `datetime` or `bytes`; those continue to fail
explicitly. Native tagged temporal values are supported and retain their types.
No legacy/native payload is silently converted into neutral JSON strings during
this extraction. A future codec conversion needs an explicit versioned mapping.

Legacy history/current writes remain per-record, not atomic across those two
layers or a whole iterable. Do not infer neutral `GraphWriter` guarantees from
this compatibility API. D1's neutral adapter must use bounded native temporal
batches and an LMDB transaction for history/current together. An external
journal/outbox cannot share that transaction; recovery uses idempotent replay.
Source observation/information horizons remain stored provenance, distinct from
the database commit clock. No deployment scale/SLO claim follows from this split.
