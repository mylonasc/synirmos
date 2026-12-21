# Neutral storage, profiles and migration

Neutral transactional publication is the only Synirmos graph write path. The
`examples/onto_kg/notebooks/D1_graph_profiles.ipynb` executes the implemented
profile, policy, batch, retry/correction, readiness, borrowed-lifetime and
synthetic repository projection seams.

The v1 facade is removed. Breaking formats/identities below require explicit
recapture/reprojection; they are never silently applied to existing user stores.

## Breaking API and repository migration

`storage.graph.GraphSink`, `storage.records`, `core.protocols.GraphSink`,
`map_git_index`, `map_discovery`, per-record writes/correction helpers and
processing-owned `link_edge_writes` are removed. Consumers use neutral writes,
explicit profiles/policy and `VersionIntent` for retries/corrections/retractions.
Repository logical IDs remain source-qualified v1 IDs; mapper/profile version 2
and complete neutral payloads determine new intent keys, not incidental run IDs.
Do not append these values to graph-v1 stores: use a separately selected new
store and explicitly recapture/reproject evidence. No old user data is converted.
History convenience methods return native `NodeVersion`/`EdgeVersion` values
(e.g. `version.node.properties`), not the removed graph-v1 record wrappers.

Implementation homes separate responsibilities:

- `core/graph.py`: shared immutable neutral values and write contracts.
- `storage/mappings/repository.py`: streaming `RepositoryMapper` specialization.
- `storage/repository.py`: pure repository profile/vocabulary/explicit indexes.
- `storage/batches.py`: bounded streaming neutral intent packing.
- `storage/backends/gestaltdb.py`: source-independent persistence mechanics.
- `storage/backends/gestaltdb_writes.py`: neutral bounded transactional writer.
- `storage/write_policy.py`: finite trusted policy and audited-history limits.
- `storage/profiles.py`: pure composition, validation, capability/migration plans.

`processing/linking.py` contains only neutral link/abstention values and exact
triple scoring. `LinkRecord.relation` is a string predicate identity, not a fixed
enum; there is no `.relation.value`. GitHub reference syntax, PR/branch rules and
repository-scoped topic association live in `processing/repository/linking.py`.
All three entry points accept `RepositoryLinkVocabulary`; pass its `predicates`
to `repository_profile(link_predicates=...)`, then inject that profile into the
mapper. Predicate choices participate in mapping/profile/intent identity. The
repository inspector moved to `reporting/repository/inspection.py` and accepts
the same vocabulary. No aliases under the former general module are retained.
Document canonical resolution is separate (see [resolution](RESOLUTION.md));
remaining provider-neutral repository consumer work is tracked in #20.

### Source clocks, endpoints and bounded recovery

`mapper.git(index, captured_at=...)` uses commit time for validity and capture
time for default knowledge. Historical availability requires explicit
evidence-bearing `RevisionTiming` input matching capture and source validity;
a commit hash/timestamp alone is not availability proof. Branches are capture
observations. Mutable GitHub payloads use observation-time validity/knowledge,
not issue creation time; label assignments cannot erase richer catalog metadata.
Merge validity may use merge time but knowledge remains observation time.
Missing parents, snapshots, branch tips, work items or merge commits produce
explicit `CoverageGap` values; no placeholder nodes/dangling edges are published.

Feed the ordered mapping stream to `iter_write_batches`, supplying
`payload_size=writer.encoded_payload_bytes` for actual native preflight. It
retains one bounded batch plus a lookahead record; record/wire/native byte caps
all apply. Same-destination updates/retries split into separate ordered batches.
An indivisible oversized record fails explicitly rather than clipping evidence.
The captured source inputs themselves must already be bounded: this packer is
not a hard process-memory/time bound and does not make a capture one transaction.

The evaluation CLI writes to `graph-neutral-v2`, never the old `graph` directory.
Its two frozen `*-projection-v2.json` inputs have a 16 MiB serialized ceiling
each, integrity fingerprints and repository/config/persisted-journal identity.
Graph-prefix recovery replays those inputs without re-observing branches/API
values. Fingerprints detect corruption; they are not an adversarial signature.
Missing/inconsistent or uncheckpointed captures fail safely; preserve the old
output and explicitly start a fresh directory. The external JSONL checkpoint
and graph are not one transaction. D5 still owns the general runtime/recovery
composition, not a new generic capture engine introduced by this example.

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
composer descriptor. Neutral contracts are unchanged.

Recompute experimental descriptors that predate composition-v1; never
reinterpret persisted identities or rewrite history under a new descriptor.

Migration plans describe required/reserved-property and capability changes,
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
The old read-repair facade is removed. This backend is not a scoped knowledge reader:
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

New neutral versions also record native `knowledge_time` from audited source
availability (`RevisionTiming.info_horizon`), raised to `Visibility.reviewed_at`
when approval was later. The adapter verifies the native stamp against
the neutral audit for each version, including corrections and payload-free
retractions. Legacy versions remain unstamped; exact retries do not rewrite
them. Standard scoped reads still use the neutral access and winner rules.
When issuing a native horizon query directly, account for unstamped legacy
records and rebuild a v5 temporal index explicitly if needed.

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
mapping/version decisions as described above.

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

Neutral `core.graph.Properties` is immutable and JSON-only. Python datetime,
bytes and native tagged values are not silently coerced into neutral properties.
Source-specialization mappings serialize known clocks explicitly under their
versioned contract. Old native payloads require explicit reviewed conversion or
recapture, never automatic re-interpretation. The per-record writer is removed;
an external journal/outbox still recovers by idempotent replay.
Source observation/information horizons remain stored provenance, distinct from
the database commit clock. No deployment scale/SLO claim follows from this split.
