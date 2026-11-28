# D1 storage/profile migration

Status: incremental implementation under #12, not full D1 acceptance. Neutral
transactional batches remain to be delivered. The incremental
`examples/onto_kg/notebooks/D1_graph_profiles.ipynb` executes the implemented
profile/readiness seam and explicitly identifies the missing batch guarantees.

**User priority revision (2026-11-28):** the v1 API/implementation may be dropped
in favor of a cleaner, more general replacement that is at least as capable.
The facade described below is the currently shipped intermediate checkpoint,
not promised ongoing compatibility. Next, repository consumers converge onto
the neutral writer; superseded write paths are removed after capability parity
is verified. Breaking formats/identities are documented, never silently applied
to existing user stores. This supersedes earlier compatibility/removal promises.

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

Re-exports may be removed as consumers migrate (#12/#20). No v1 compatibility
layer is required by acceptance. Explain public API/version changes; moving an
implementation alone is not permission to silently reinterpret persisted keys.

## Profile validation, composition and review

`validate_profile()` rejects required/reserved-property contradictions, both
within one descriptor and across composition. Global adapter-owned keys include
`type` and the entire `prov_` namespace, not just today's known keys. v1
`required_properties` applies globally to both entities and relationships.
`validate_record()` accepts neutral values, stored records and write intents;
unlabelled entities cannot bypass an empty or nonempty vocabulary.

The `mapping` supplied to `compose_profiles()` identifies the **composer**
implementation/version/configuration. The returned mapping retains that
implementation/version, with a config fingerprint binding
`synirmos-profile-composition-v1`, the supplied composer descriptor and sorted
unique constituent profile fingerprints. Thus changes to a constituent mapper,
version or identity change the result even when vocabulary is unchanged. Order
and exact duplicates do not. Consumers must use the **returned** `profile.mapping`
and `profile.fingerprint` when constructing `WriteContext`, not the original
composer descriptor. Neutral contracts and legacy graph-v1 IDs are unchanged.

This corrects the unshipped first D1 checkpoint's composition identity; recompute
any experimental composed descriptors created with `25e50c7`/`0bc5ddd` before
using them in a new neutral write context. Do not reinterpret already persisted
identities or rewrite legacy history. No neutral writer had shipped at those
checkpoints.

Migration plans now describe required/reserved-property and capability changes,
mapping changes, profile-ID changes and version changes as well as labels,
predicates, indexes and identity schemes. Mapping/constraint changes always
require review, even if no declaration is dropped. Removed labels/predicates/
indexes and changed profile/identity-scheme IDs additionally require
`allow_drops=True` to **describe** the change. This flag never approves or applies
anything; all returned plans retain `requires_approval=True`.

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
