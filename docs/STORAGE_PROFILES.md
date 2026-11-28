# D1 storage/profile migration

Status: incremental implementation under #12, not full D1 acceptance. Neutral
transactional publication is implemented; repository consumer convergence and
superseded-write removal remain. The incremental
`examples/onto_kg/notebooks/D1_graph_profiles.ipynb` executes the implemented
profile, policy, batch, retry/correction, readiness and borrowed-lifetime seams.

**User priority revision (2026-11-28):** the v1 API/implementation may be dropped
in favor of a cleaner, more general replacement that is at least as capable.
The facade described below is the currently shipped intermediate checkpoint,
not promised ongoing compatibility. Next, repository consumers converge onto
the neutral writer; superseded write paths are removed after capability parity
is verified. Breaking formats/identities are documented, never silently applied
to existing user stores. This supersedes earlier compatibility/removal promises.

## Existing repository consumers

Existing consumers still import `GraphSink`, graph-v1 writes, mappings/reports and
repository constants from `synirmos.storage.graph`; migration is next. The
facade composes one backend; it does not duplicate persistence. Existing
graph-v1 IDs, property/provenance encoding, per-record commits, corrections,
duplicate handling, repository count defaults and index names are retained.
Pre-extraction mapping hashes and a persisted version-ID golden guard this seam.

Implementation homes now separate responsibilities:

- `storage/records.py`: existing graph-v1 values (not the new neutral contracts).
- `storage/mappings/repository.py`: pure captured Git/GitHub evidence mappings.
- `storage/repository.py`: repository vocabulary and compatibility defaults.
- `storage/backends/gestaltdb.py`: source-independent persistence mechanics.
- `storage/backends/gestaltdb_writes.py`: neutral bounded transactional writer.
- `storage/write_policy.py`: finite trusted policy and audited-history limits.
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

## Neutral transactional writer

Call `store.writer(profile=profile, policy=trusted_policy, limits=WriteLimits(...))`
to borrow a `GraphWriter`. Supply `core.graph.EntityWrite`/`RelationshipWrite` in
a `GraphWriteBatch`, with the **effective** profile mapping/fingerprint in its
`WriteContext`. The owner retains handle lifetime; closing it invalidates borrowed
writers. The verified backend is LMDB only; other backends fail explicitly.
Required capability names are `temporal`, `transaction`, `atomic_history_current`,
`indexes` and `json_properties`; undeclared capabilities fail closed.

Runtime authenticates the application principal and issues `WritePolicy` with
finite source instances, collections, approval statuses and an exact optional
ontology release. Constructing/deserializing this value is not authentication,
review or authority. Every record's source, **all** collection memberships and
approval status must fit policy. A batch cannot override record provenance;
domain properties cannot supply `prov_*`/`type` keys. Profile/mapping/release/run
conflicts fail before mutation. Truth, actual evidence exposure and ontology-
guided admissibility remain validation/approval responsibilities, not this policy.

The writer also checks authenticated retained destination history and referenced
endpoints. It rejects unmanaged/current-only or old-format collisions rather
than silently treating them as neutral records. Conservatively, **all retained
versions** of a destination must fit authority. A forged incoming source or
collection cannot overwrite/retract an inaccessible existing entity, including
a previously retracted one. Endpoints for new edges must exist (or be asserted
in this batch), be policy-admitted and not retracted. One batch admits at most
one write per `(kind, logical_id)`; same-batch correction chains are not supported.

One native transaction performs admission, `commit_versions` and current-node/
edge updates. Corrections retain native supersession semantics. The adapter uses
the supplied half-open source-valid interval and stores complete visibility,
observation/horizon and evidence metadata without substituting DB commit time.
No second temporal engine or idempotence database is introduced.

### Retry identity, retraction and recovery

`native_version_id(version_key)` derives a canonical UUID from the versioned
`synirmos-neutral-graph-v1` format and the **global** intent key, not payload,
entity kind or incidental run. Reusing a key with different kind, data, source
times, evidence, operation, mapping/profile or ontology provenance is an error.
Only the context's incidental run ID is excluded from semantic retry comparison;
the first publication still retains its actual run in the audit. A deliberate
new analysis/mapping must use new intent keys. Exact retries add no commits and
**never rewrite current projections**, so replay cannot undo a later correction
or resurrect a retracted entity/edge. Attempt/run accounting belongs in the
external run journal, not a duplicate factual version on every retry.

Native retractions cannot carry entity payloads. Complete typed audit payloads,
including the explicit last domain payload for a retraction, are stored in native
authenticated commit metadata. Native history payloads and audit values are
cross-checked during admission. Node retractions write label-free provenance-only
current tombstones: native `delete_node` would cascade into incident edges outside
the proposed batch/authority. Edge retractions remove only the current edge.
Tombstones are not assertions; D3 readers must exclude them and enforce endpoint/
approval/time scope. Prior versions and incident assertion histories stay intact.

An exception/cancellation after temporal publication or partial current updates
rolls back both inside the LMDB transaction. No receipt is returned before commit.
An external journal/outbox cannot share that transaction: persist the bounded
intent first, publish it, then record the receipt; recover interruption or a lost
receipt by exact idempotent replay. Native sequence reservations/gaps are not
proof of a visible application batch. No destructive conversion of user stores
is performed; rebuild into a separately selected neutral store with explicit
mapping/version decisions when repository migration lands.

### Limits and measured commit growth

Caller `GraphWriteBatch.limits` and writer-owned `WriteLimits` both apply. The
writer caps records, serialized input bytes and encoded native payload/current
copies plus audit metadata. These are application serialization limits, not an
exact on-disk envelope/index size or hard RSS guarantee. Retractions are counted
conservatively. Native indexes are maintained; missing/stale profile indexes fail
instead of being repaired from admission/reads.

`WriteHistoryLimits` separately caps cumulative audited versions and JSON bytes
per batch; commit/audit/destination decode is reused within that transaction.
Native indexed selection can materialize candidates and authenticate commit
siblings before yielding, so these hydration caps are **not** physical native
I/O, memory or deadline guarantees. Source/commit/degree growth still requires
D6 workload/SLO measurement; unsupported hard guarantees must not be claimed.

Real-LMDB tests publish 32 distinct versions in batches of 1/8/32: visible commit
counts are 32/4/1, respectively; reversed replay adds zero commits. Fault injection
after history and node publication (both ordinary exception and cancellation)
leaves no partial visible batch, then replay succeeds. These prove batching/
recovery behavior, not deployment capacity or latency SLOs.

## Property codecs and temporal boundaries

Neutral `core.graph.Properties` is immutable and JSON-only. Legacy graph-v1
values retain their existing property types and identity codec. Default native
JSON does **not** serialize Python `datetime` or `bytes`; those continue to fail
explicitly. Native tagged temporal values are supported and retain their types.
No legacy/native payload is silently converted into neutral JSON strings during
this extraction. A future codec conversion needs an explicit versioned mapping.

Legacy history/current writes remain per-record until consumers migrate; do not
infer neutral `GraphWriter` guarantees from that superseded API. The neutral
writer above is the transactional path and replaces it, not a new v1 support
layer. An external journal/outbox still recovers by idempotent replay.
Source observation/information horizons remain stored provenance, distinct from
the database commit clock. No deployment scale/SLO claim follows from this split.
