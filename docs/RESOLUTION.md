# Conservative qualified resolution (breaking v2)

**#6 is not complete:** qualified identity and reversible reviewed merges are
repaired; validated review lifecycle, distinct support/polarity preservation and
reviewed domain-relation publication remain required. See
`examples/onto_kg/notebooks/04_resolution.ipynb` (notebook still exercises the
previous name-based scaffold and must be updated before claiming #6 delivery).

## Breaking identity v2

`ResolutionMap.resolve(mention_id, class_id, name)` derives the entity ID from
the caller-qualified `mention_id` only (for example `docs:test:chunk:1:0`), via
`contract_id("entity", mention_id)`. Mention IDs must contain `":"` to prove
source/domain qualification; bare names are rejected. The same qualified mention
always returns the same current canonical entity; a new qualified mention always
creates a distinct entity, even with identical spelling. Reusing a mention ID
with a different class fails; new spellings for the same mention are recorded as
aliases.

`canonical_key(class, name)` is removed. Normalized names are candidate signals
only through `candidates(class_id, name)`, which returns current canonical
entities for human review and never auto-merges. Two different people named Ada
in unrelated sources stay distinct until an explicit reviewed merge.

## Support-preserving reviewed publication

`runtime/publication.py::publish_approved` composes the reviewed path: it
requires a currently APPROVED staged review, re-validates candidates under the
caller's schema with caller-supplied frozen bytes, resolves qualified mentions,
publishes each evidence span as an `Evidence` record, and writes entities,
`MENTIONS` and domain relationships with evidence IDs, polarity, review
provenance and distinct assertion/statement identities. Relationship identity
derives from the assertion, so distinct supports remain distinct records and
exact retries stay idempotent. Unapproved, rejected, byte-mismatched or
schema-drifted proposals fail closed and publish nothing. Published entities
carry mapper-owned visibility, approval and source horizons; evidence keeps the
subject's observation scope. Retraction of already-published facts and
multi-collection approval partitions remain later #6 work.

## Reviewed reversible merges

Merges and unmerges require an explicit approved `ReviewDecision` (actor,
rationale, timestamp); booleans and unreviewed calls fail. The same decision ID
replays idempotently. Absorbed mentions keep their home entity and follow a merge
pointer, so spelling variants observed while merged stay with their home mention
and cannot leak into the survivor on unmerge. Independent merges into one
survivor unmerge independently; chained merges require outer-first unmerge.
State serializes via `to_state()`/`from_state()` for restart without
re-deriving identity; unknown formats fail.

Names and embedding similarity remain proposal signals only. Distinct
supports/contradictions, alias history, polarity, evidence and correction
versions are not yet preserved by domain publication; the current resolved
`Entity`/`MENTIONS` writer still hardcodes empty evidence and admits only
`MENTIONS`. Support-preserving reviewed publication is active #6/#5 acceptance,
not established by this identity repair.
