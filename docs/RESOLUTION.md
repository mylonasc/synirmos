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

## Reviewed support revisions

`store.revise_support(session, change, policy=write_policy)` withdraws one
published domain **relationship support**, not every assertion of the same
statement. The host supplies an `ApprovedVersionReview` (decision ID, actor,
rationale and time), a `PublishedSupportRef.from_record(edge)` from the
approved read session, and the event-valid interval to change. The write
policy must authorize the exact ontology activation and affected records.

Omit `correction` on `ReviewedSupportChange` to retract the support. For a
correction, supply `SupportCorrection` with a new polarity and/or replacement
typed attributes, and `frozen_reads=` with the cited original bytes. The
correction keeps endpoints, predicate, holder, assertion ID and evidence;
the schema and source bytes are rechecked. It does not reinterpret a mention
or rewrite the original review. The new decision is retained in version audit.

The change can only narrow the target's validity and cannot backdate review
or change the original source availability. The target must still be the
latest active support version in the write transaction, and must win over the
requested interval. Reuse the original pin to replay an identical decision;
it adds no commits. A different payload under the same decision ID or a fresh
decision against a stale target fails. New pins see eligible corrections or
retractions, while historical pins and corroborating supports remain intact.

Run `uv run --locked pytest -q tests/test_reviewed_supports.py` for the
offline LMDB example. No migration is required for existing unreviewed intents.

## Open work and evidence

Replaying a merge does not retract already-published facts. Multi-collection approval
partitioning needs an explicit policy before broader use; the current composer
is not a general authorization service.

Tests: `tests/test_resolution.py`, `tests/test_publication.py`.
Examples: `examples/onto_kg/notebooks/04_resolution.ipynb` for resolution/replay;
`06_final_demo.ipynb` for reviewed publication and cited retrieval.
See [staging](GUIDED_EXTRACTION.md) and [storage](STORAGE_PROFILES.md).
