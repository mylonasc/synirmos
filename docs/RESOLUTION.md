# Conservative resolution and reviewed publication

Resolution v2 uses qualified mentions, not normalized names, as identity.
`ResolutionMap.resolve(mention_id, class_id, name)` derives the home entity from
`contract_id("entity", mention_id)`. Mention IDs must contain `":"`; qualification
is a structural requirement, not authentication of the caller.

## Identity and reversible merges

- Same qualified mention returns the same current canonical entity. A new mention
  stays distinct even with identical spelling; changing a mention's class fails.
  New spellings for that mention become aliases.
- `candidates(class_id, name)` returns name-match signals for review, never
  automatically merges. Embeddings and native scoped equality are also signals.
- Merge/unmerge requires an approved `ReviewDecision` with actor, rationale and
  time; the trusted application authenticates authority. Decision IDs replay
  idempotently; booleans/unreviewed calls fail.
- Absorbed mentions retain home entities and follow merge pointers. Aliases
  observed while merged cannot leak into the survivor on unmerge. Independent
  merges reverse independently; chained merges require outer-first reversal.
- `to_state()`/`from_state()` preserves restart state; unknown formats fail.

Breaking migration: `canonical_key(class, name)` and name-derived canonical IDs
are removed. Reconstruct trusted mention/resolution state explicitly; do not
reinterpret old IDs or convert existing graph data in place.

## Approved publication

`runtime.publication.publish_approved` requires a currently APPROVED staged
review, revalidates candidates against the supplied schema/original bytes,
resolves qualified mentions and publishes through the neutral writer.

`ResolvedMapper` v3 distinguishes the canonical statement (subject, predicate,
object and polarity) from the reviewed source support. `publish_approved` derives
the domain assertion ID from the relation candidate (operation and local key),
evidence fingerprint and review decision ID. Direct mapper callers must likewise
keep `assertion_id` stable across resolution changes. Independent supports and
contradictions remain separate and exact retries add no commits. Each evidence
span is persisted as a scoped `Evidence` record. Domain visibility comes from
the mapper; evidence retains the subject's observation scope.

Replaying the same reviewed relation after a merge changes the endpoints and
statement ID but reuses the edge and retry key. The writer raises
`WriteConflictError` instead of appending another fact, even without documents
or `MENTIONS`. To apply the merge, replay approved staging into a fresh store.

**Breaking migration from v2:** domain assertion, edge and retry IDs and the
resolved profile fingerprint change. Reproject into a new store and repin reads;
do not mix v2 and v3 writes. The writer checks its configured profile against
each batch, not a store-wide schema. `ResolutionMap` state remains v2.

Unapproved/rejected, byte-mismatched and schema-drifted proposals fail closed.
Publication uses existing bounded native batches, not a cross-file/database
transaction. Read scope, deserialized review values and schema conformity alone
do not grant write authority.

## Open work and evidence

Replaying a merge does not retract already-published facts. Multi-collection approval
partitioning needs an explicit policy before broader use; the current composer
is not a general authorization service.

Tests: `tests/test_resolution.py`, `tests/test_publication.py`.
Examples: `examples/onto_kg/notebooks/04_resolution.ipynb` for resolution/replay;
`06_final_demo.ipynb` for reviewed publication and cited retrieval.
See [staging](GUIDED_EXTRACTION.md) and [storage](STORAGE_PROFILES.md).
