# Conservative resolution, entity linking, and reviewed publication

Synirmos separates **pipeline entity linking** (proposing canonical links for
newly extracted mentions *before* publication so duplicate nodes are avoided
during multi-chapter and cross-document ingestion) from **retroactive identity
maintenance** (recording reversible `ReviewedSameAs` merges or unmerges on
already-published entities without rewriting historical supports).

Resolution v2 uses qualified mentions, not normalized names, as identity.
`ResolutionMap.resolve(mention_id, class_id, name)` derives the home entity from
`contract_id("entity", mention_id)`. Mention IDs must contain `":"`; qualification
is a structural requirement, not authentication of the caller.

## Pipeline entity linking

Between extraction/validation and staging/review, hosts run the pluggable
`synirmos.core.ports.linking.EntityLinker` port (`link(context, *, run_id) ->
LinkingReport`) against already-approved entities visible in the same pinned
read scope (`#121`). Linkers are strictly read-only: they emit typed
`LinkProposal` records (`LINKED`, `AMBIGUOUS`, `NEW`, or `PRESERVED`) with
confidence scores, strategy names, ranked `LinkCandidate` alternatives, and
rationales, and never mutate graph storage directly.

Concrete implementations live in `synirmos.resolution.linking` (re-exported
from `synirmos.resolution`):

- **`BaseEntityLinker`:** Abstract base class handling `ReviewedSameAs`
  equivalence-class canonicalization (`canonical_representatives`), ontology
  subclass compatibility (`class_ancestors`), stage logging
  (`resolution.linking`), and preservation of extractor-supplied
  `reuse_entity_id`.
- **`ExactNameEntityLinker`:** Deterministic normalized-name and merged-alias
  matcher with an optional `same_document_boost` discourse prior for entities
  published from earlier chunks of the same document. Homonyms with close
  scores surface as `AMBIGUOUS`.
- **`FuzzyNameEntityLinker`:** Deterministic initial/abbreviation (for example,
  `"A. Vale"` ↔ `"Ada Vale"`), token-overlap, and surface-similarity matcher.
- **`LLMDisambiguatingEntityLinker`:** Provider-agnostic disambiguator
  (`from_provider(provider, model_config, ...)`) invoked only for ambiguous
  top-K mentions. Presents numbered choices `[1..K, NEW]` rather than opaque
  SHA-256 IDs, enforces a per-request timeout, and fails closed to `AMBIGUOUS`.
- **`CompositeEntityLinker`:** Ordered pipeline short-circuiting resolved
  mentions across stages (for example, `ExactNameEntityLinker` →
  `FuzzyNameEntityLinker` → optional `LLMDisambiguatingEntityLinker`).
- **`apply_link_proposals(candidates, report, *, known_entities, known_evidence, overrides)`:**
  Trust-boundary helper that sets `EntityCandidate.reuse_entity_id` for
  `LINKED`/`PRESERVED` proposals and explicit reviewer overrides (`{local_key:
  target_id | None}`), synthesizes verified `ExposureSet` receipts (including
  referenced `EvidenceRecord`s), and re-binds `operation_id` so the updated
  `ExtractionCandidates` stay strictly valid for staging and publication.

```python
from synirmos.core.linking import LinkingContext, LinkingPolicy
from synirmos.resolution import (
    CompositeEntityLinker,
    ExactNameEntityLinker,
    FuzzyNameEntityLinker,
    apply_link_proposals,
)

linker = CompositeEntityLinker((ExactNameEntityLinker(), FuzzyNameEntityLinker()))
report = linker.link(
    LinkingContext(
        candidates=validated_candidates,
        known_entities=approved_entities,
        identity_decisions=active_same_as_records,
        same_document_entity_ids=earlier_chapter_entity_ids,
        policy=LinkingPolicy(auto_link_threshold=0.90),
    ),
    run_id="link:ch2",
)
linked_candidates = apply_link_proposals(
    validated_candidates,
    report,
    known_entities=approved_entities,
    known_evidence=approved_evidence,
)
```

Because linking runs downstream of extraction, it works uniformly across every
`Extractor` backend (JERE, GLiNER, GLiNER-Relex, or rule/custom extractors)
and resolves through active `ReviewedSameAs` equivalence classes so merged
aliases remain discoverable on subsequent documents. Future extensions tracked
in `#121` add a bounded **agentic entity-linking loop** (reading a scoped
graph subset during ingestion) and a LanceDB-backed semantic candidate
generator through the same `EntityLinker` port.

Tests: `tests/test_entity_linking.py`.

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
- `ResolutionMap` stays an in-process mention map. Durable graph identity
  decisions are separate audited records (next section); merges never rewrite
  this map or the observed entity/mention versions.

Breaking migration: `canonical_key(class, name)` and name-derived canonical IDs
are removed. Reconstruct trusted mention/resolution state explicitly; do not
reinterpret old IDs or convert existing graph data in place.

## Reviewed identity merge/unmerge on graph storage

`store.merge_entities(session, ReviewedEqualityMerge(...), policy=...)` publishes
one approved decision as an audited `ReviewedSameAs` **node record** in the
`resolution:reviewed-identity` collection — not as an edge and not as a rewrite
of the endpoints. Each record pins actor, rationale, decision ID, decision clock
(`decided_at`), the event-valid interval and evidence. Identity is per endpoint
pair: resubmitting an identical approved decision replays with no new commit,
while a changed decision must supply `revision=PublishedEqualityRef(entity_id,
version_id)` targeting the current version. `store.unmerge_entities` retracts
that exact version; the retraction retains the original payload as audit and may
only narrow validity.

Review is fail-closed: endpoints must be visible published individuals of the
pinned ontology's active classes, the decision cannot be backdated before the
review pin, and review must run at the current commit head so a stale pin
cannot hide a decision someone else already recorded.

Reasoning applies decisions only on opt-in: `store` reasoning sessions canonicalize
scope-admitted facts with native scoped equality and report justifications apart
from facts. `evaluate(..., equality=EqualityPolicy(max_links=..., max_classes=...))`
returns an `EqualityReport` (decision supports, equivalence classes, digest and
gaps); `evaluate_range(...)` returns a `RangeEqualityReport` whose per-segment
entries bind exactly the decisions admitted over that segment's event window.
Observed and derived facts never carry a synthetic `same_as`; proof leaves stay
tied to their original record/version IDs, and unadmitted endpoints surface as
`equality-endpoints-unadmitted` gaps instead of silent merges. Equality is
restricted to the shared world frame; epistemic queries are never canonicalized.
`valid_time` and `info_horizon` pins decide which decisions are eligible: a pin
before the decision clock keeps people apart, the decision clock joins them, and
an unmerge restores separation at later pins without touching observed supports.
Range equality also honors `max_links`/`max_classes` per segment.

## Ontology identity declarations and candidates

A release can declare identity *signals*: `PropertyIdentity(functional=...,
inverse_functional=...)` on object properties and `ClassKey(properties=...)`
(1..64 distinct property IDs) key groups on classes. Datatype properties cannot
carry them. In the canonical pair, FP/IFP travel as
`owl:FunctionalProperty`/`owl:InverseFunctionalProperty` typing triples; key
groups live only in the policy manifest because `owl:hasKey` needs an RDF list
and blank nodes are not an exchange form — strict import rejects `owl:hasKey`
instead of dropping it, and manifest identity claims must match the document.
Undeclared releases keep their previous fingerprints and native programs:
declarations add no native axioms and are recorded as extraction-only signals
(`identity:functional:...`, `identity:inverse-functional:...`, `key:<class>:...`)
in the compilation binding.

`resolve_identity(IdentityPolicy(max_work=..., max_matches=...))` on a pinned
reasoning session runs native `resolve` with `infer=False` over the same
scope-admitted projection used by point reasoning and returns an
`IdentityResolutionReport`: the pinned snapshot/scope/activation, the
declarations in effect, and cited candidates (each pair names its declaration
plus the asserting records/versions). It applies nothing — candidates never
rewrite stored records or enter equality reports. A join still requires the
reviewed merge above; scans are bounded and exceeding `max_work`/`max_matches`
raises `ReasoningLimitExceeded` rather than truncating silently.

Tests: `tests/test_ontology_identity.py` (round-trips, guards, compilation
neutrality) and the `signals_world` cases in `tests/test_reviewed_equality.py`.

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
or `MENTIONS`. Review-approved graph identity no longer needs that replay: the
decision record above applies at read time under `EqualityPolicy`.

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

## Choosing the right change

To link incoming mentions across chapters or documents before duplicate nodes
are created, use [pipeline entity linking](#pipeline-entity-linking) during
extraction and review. To retroactively reconcile two already-published
individuals (or reverse a prior merge without rewriting historical supports),
use `merge_entities` / `unmerge_entities`. Replaying a resolution map changes
future publication. To withdraw a published support, use `revise_support`. To
interpret several passages together, use
[cross-chunk synthesis](CROSS_CHUNK_SYNTHESIS.md). Applications must enforce
approval boundaries between collections.

Tests: `tests/test_entity_linking.py`, `tests/test_resolution.py`,
`tests/test_publication.py`, `tests/test_reviewed_equality.py` (offline LMDB
merge/unmerge, pin eligibility and the separate `EqualityReport`).
Examples: `examples/onto_kg/notebooks/04_resolution.ipynb` for resolution/replay;
`10_reviewed_identity.ipynb` for declared signals, candidate-only `resolve_identity`
and the reviewed merge; `06_final_demo.ipynb` for reviewed publication and cited
retrieval.
See [staging](GUIDED_EXTRACTION.md) and [storage](STORAGE_PROFILES.md).
