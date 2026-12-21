# Scoped context readers

Empty, in-memory and graph-backed providers share the context port.
`GestaltScopedReader` borrows authenticated native history from an owned MVCC
session. Run
`examples/onto_kg/notebooks/D3_context_providers.ipynb` offline (disposable
LMDB only, no agent/model/network).

## Scope before ranking

Providers filter by `GraphScope.includes` before any text/predicate ranking:
source instance, collection, approval and `ReadPoint` (valid time plus
information horizon). Empty scope means none, never an implicit wildcard.
Staged (`proposed`) records are excluded by default approval sets. Future
observations stay invisible even with an old valid time; the older visible
version wins by `(valid.start, info_horizon, observed_at, commit, ordinal)`. A retraction wins
only when its own authenticated neutral audit timing/visibility is eligible at
the requested point. Later corrections/reassertions may establish a new winner.
Malformed/unmanaged history fails explicitly; it is not an implicit retraction.
Endpoints must be visible and delivered; referenced evidence must also be visible
and delivered. Each page packs complete dependency groups: entity plus evidence,
or relationship plus both endpoints and all their evidence. A later page may
redeliver endpoints/evidence to stay independently usable. Shared dependencies
appear only once per page and count against both record and output-byte caps.
If one complete group cannot fit, `ReadLimitError` is explicit (no empty looping
cursor). Final continuation pages return only remaining groups/dependencies.

## Pinned sessions, no hidden work

The trusted application obtains a v2 pin using
`factory.pin(point=point, graph_profile_fingerprint=profile.fingerprint)` and
places that pin in its finite `ScopeGrant`. `through_commit=None` explicitly
captures latest; `through_commit=0` captures an empty prefix. Supplying an
invented pin, missing horizon, wrong database, changed profile/point/release or
unmatched native provenance fails. `open(scope)` never replaces a supplied pin
with latest. Pin capture is native authenticated work, not a zero-cost operation
or authorization. Existing serialized invented pins require explicit recapture;
no graph data is rewritten or old pin silently interpreted.

The session owns `current_read_view(capture_provenance=False)` and a temporal
view inside it. Native temporal provenance authenticates the commit prefix;
unrelated mutable projections are not used as evidence. History ID discovery,
version selection and neutral commit audit reads use this same MVCC snapshot.
Deleted current edges therefore remain discoverable at old pins. Reopening the
same pin after later writes or database restart yields the same temporal prefix.
Closing releases both native scopes and invalidates borrowed readers on every
exit path. Reuse amortizes native authentication/decode work. Readers do not
repair indexes; readiness is checked before opening the snapshot, not against
later live index changes during a pinned read.

### Optional horizon filter for repeated full-scope reads

```python
with factory.open(scope) as session:
    enabled = session.reader.prepare_horizon_filter()
    results = [session.reader.read(request) for request in requests]
```

Use this on a trusted, pinned Gestalt session when many reads share a selective
cutoff. Preparation costs an audited history scan and a native index comparison
per kind. It verifies the exact sequence of versions through the commit pin,
including backfills and tombstones. Only then do subsequent discovery scans
pass the inclusive knowledge cutoff to GestaltDB. Synirmos still checks each
candidate, authorizes records and selects the winner. Targeted histories keep
their logical-ID index. GestaltDB can materialize matching locators; measure
the workload before enabling this for broad cutoffs. One-shot reads default to
the single-pass path.

If an unstamped legacy version is found, preparation returns `False` and reads
keep using audited history. A disagreement raises `ReadIntegrityError`. Prepare
or rebuild legacy temporal indexes for horizon queries explicitly as an owner
before opting in. Index preparation does not stamp old history. Pin, continuation
and storage formats are unchanged. Executable checks: `tests/test_one_pass_reads.py`.

Native authentication/materialization cannot enforce hard candidate, read-byte,
RSS or deadline caps here. The adapter advertises those capabilities as **false**
and refuses requested physical ceilings **before** opening a session, rather
than hydrate data then claim a bound. Physical usage is **unknown (`None`)**, not
zero. Output caps remain enforced, but are not physical-work guarantees.
Reference retrieval admits and reuses one complete context, preserves unknown
measurements and checks output usage. It is not an indexed larger-corpus reader.

## Extension boundary

`EmptyContextProvider` proves truncation differs from empty.
`InMemoryContextProvider` freezes full payload identity and selects a temporal
winner **before** query/evidence filtering. Its order is valid start, justified
horizon, observation time. Unlike native history it has no commit ordering, so
conflicting equal-time versions fail explicitly rather than choose a name/hash.
Candidate limits admit the entire known corpus before selection; errors report
zero candidates examined. Byte/RSS/deadline guarantees are not advertised and
are refused when requested. Unknown read bytes remain `None`.

Continuations bind the request/scope/pin, provider, complete selected payloads,
gap state and a bounded group offset. Reusing a version ID with changed data
cannot reuse its cursor. Graph-provider receipts additionally bind the selector
and borrowed reader identities; selector-wrapped cursors cannot be transferred
to a differently configured provider. Old provider cursors require an explicit
restart, not reinterpretation under the new grouping/receipt rules.

## Temporal evidence mapping

`EvidenceMapper` persists caller-verified `EvidenceRecord`s as ordinary neutral
`Evidence` nodes through `evidence_profile()` and the existing writer. Use its
`context(run_id=..., operation_id=...)` and `project(record)` in a bounded batch.
Evidence IDs must already be qualified, stable logical identities; they are not
source paths. Retry keys bind evidence ID and supplied evidence version; changed
payloads under the same version conflict. Native history retains each support's
scope, original `SourceSpan`, properties and publication provenance.

The graph reader resolves referenced evidence IDs through the same native pin,
neutral audit and source-horizon policy. Exposure receipts use authenticated
native version IDs, not the caller's incidental version label. Evidence nodes
are not also emitted as domain entities. Wrong evidence mappings fail integrity
checks. Missing/invisible/future/retracted evidence removes dependent entities
and then dependent edges, with explicit TRUNCATED/gap status (not COMPLETE/empty
and not invented evidence). Invisible evidence payloads do not leak into gaps.

The mapping does no acquisition or model/source-byte verification: it accepts
trusted application records and never authorizes approval. The
[publication composer](RESOLUTION.md) verifies extraction bytes/review;
[runtime shared recovery](RUNTIME_COMPOSITION.md) remains #16 work.

Evidence: `tests/test_context.py`, `tests/test_context_paging.py`,
`tests/test_read_sessions.py` and `tests/test_knowledge_contracts.py`.

## Citation time for reviewed historical claims

Domain records and their endpoints use `ReadPoint.valid_time`. A reviewed
record is not eligible until `info_horizon` reaches both source availability
and its recorded review. Referenced `EvidenceRecord` versions are selected at
the information cutoff, including their own half-open availability interval,
with the same grant and commit prefix. This lets an earlier-valid flashback
cite a later-captured quote without treating the quote as a story-world fact.
Unauthorized or unavailable dependencies are omitted with a coverage gap.

Previously published records without `reviewed_at` do not acquire an invented
review date. They remain readable with their recorded timing; replaying an old
publication into an existing store with newly supplied review provenance may
conflict on its immutable retry key. Do not overwrite the old version.

## Cited point reasoning

With an open `KnowledgeStore.session(...)` using an explicit ontology activation,
pass the original bytes keyed by immutable revision ID:

```python
reasoning = session.reasoning(frozen_reads={revision_id: original_bytes})
result = reasoning.evaluate(predicate="onto:employs")
```

`result.observed` and `result.inferred` are separate. Each inference can return
the rules used, the leaf record versions, and byte-verified quotes. Check
`result.complete` and the gap lists before treating the evidence as complete.
Missing/invalid bytes never produce a verified quote; budget exhaustion throws
an explicit error instead of returning an incomplete logical closure. This is
positive point-Horn reasoning, not a signed, modal, or range query. It does
not modify storage. The reasoning session must not outlive its reader.

The exact ontology activation can be newer than the story date, provided it
was visible by `info_horizon` and is in the pinned commit prefix and grant.
Only explicitly selected ontology records can use that clock for policy reads.
Run `uv run --locked pytest -q tests/test_point_reasoning.py` for the offline
LMDB example.

### Published RulePacks

`RulePack` adds bounded positive Horn rules to the exact ontology activation
declared by the pack. Create rules with `RuleAtom` and explicit `RuleVariable`
terms (plain strings are entity constants). A trusted host calls
`store.publish_rule_pack(pack, policy=write_policy)` and passes the returned ID
as `rule_pack_id=` to `store.session(...)`. The default RulePack source is
`reasoning:rule-packs`; include its source and `RulePackMapper.collection_id`
in the grant. This operation is explicit publication by the trusted host, not
approval of a model-supplied pack.

The exact ID participates in the snapshot pin. The reader authenticates the
artifact at the information cutoff and the same commit prefix; a missing,
ungranted, or mismatched pack fails rather than running newer rules. Results
include the verified pack fingerprint and the executable program digest.
Existing packless pins remain valid. See `tests/test_rule_pack.py` for an
offline replay with a newer pack published after the original snapshot.

### Typed and world-qualified inputs

Author an `OntologyProperty` with `datatype=DatatypeProperty(kind="integer")`
to admit scalar attributes. Its ontology ID is the attribute key. Entity
owners are declared through `domains`; edge owners are explicit in
`relation_predicates`. `string`, `integer`, `float`, `boolean`, and ISO 8601
`datetime` with an offset are supported; string enumeration and edge owners
are manifest policy. Imports check that the XSD range and manifest agree.
Datatype properties are not binary object predicates. Publication stores
attributes under the `attributes` namespace, not in reserved record fields.

Relations may carry `epistemic_world`, `holder_agent_id`, and `polarity`.
The default `world` has no holder. A holder needs a distinct world and does
not authorize access or create a modal accessibility link. Positive reference
and indexed retrieval exclude denials and non-default worlds. Rebuild the
default hybrid sidecar (recipe v4) to filter qualified edges before fanout;
hydration also checks the pinned record.

### Four-valued and modal point queries

```python
from synirmos.core.reasoning import EpistemicQuery, GroundFact

fact = GroundFact(subject=ada_id, predicate="onto:works_for", object=acme_id)
objective = reasoning.evaluate_epistemic(EpistemicQuery(fact=fact))
belief = reasoning.evaluate_epistemic(
    EpistemicQuery(fact=fact, operator="BELIEVES", agent="alice")
)
```

Direct atom status is `supported`, `refuted`, `both`, or `unknown`. An
incomplete input returns `status=None` with a gap; it does not assert absence.
Modal queries support one `BELIEVES`, `KNOWS`, `POSSIBLE`, or `NECESSARY`
operator over a ground atom. Belief and knowledge use that agent's held claims.
A trusted host publishes an explicit `WorldAccessibility` with
`store.publish_world_accessibility(link, timing=timing, policy=write_policy)`.
The default source is `reasoning:world-access`; the link source and collection
must also be granted. A missing link does not authorize access and evaluates
to `unknown`. The response identifies audited accessibility versions and
cites observed claim supports, not RulePack-derived facts. This adapter does
not expose range modal queries or nested modal formulas.

### Finite event windows

A trusted host can issue a range-capable pin using `event_end=` on
`store.session(...)` or `GestaltReadSessionFactory.pin(...)`. The authorized
window is `[known_at.valid_time, event_end)` with one fixed information cutoff
and commit prefix. The end is part of the pin identity. Ordinary point reads
still use the original point; a point-only pin cannot authorize a range, and
an explicit range cannot be widened by the consumer. See
`tests/test_range_reads.py` for the audited segment and citation conformance
checks.

Call `reasoning.evaluate_range(predicate="inferred:review_needed")` to evaluate
the authorized window, or supply a narrower half-open `ValidInterval` with
`window=`. The response separates observed positive and negative supports
from inferred positive conclusions. Each row identifies its valid segment,
and each inferred row carries one bounded proof with exact version IDs and
byte-verified quotes or explicit gaps. The default world is `world`; pass
`world=` and optionally `holder_agent_id=` to restrict the range to a belief
context. No cross-world or modal inference is implicit.

Signed packs mark a premise with `RuleAtom(..., denied=True)`. It requires an
admitted explicit denial; a missing claim cannot satisfy it. Attribute values
project as typed literals under their declared ontology predicate (with the
entity or relationship record ID as subject). `RuleLiteral` is distinct from
a plain entity string, and `RuleComparison` in `HornRule.where` provides
kind-strict scalar comparisons. Call `reasoning.evaluate_signed_point(predicate=
"inferred:review_needed")` at the pinned event instant, or `evaluate_range()`
over a finite window. Both support the same typed and denied premises. The
signed point call takes optional `world` and `holder_agent_id`, requires no
event end, and reports `SignedPointResult` with observed supports, inferred
proofs and explicit gaps. It uses as-asserted identities. `evaluate()` keeps
its positive-only contract. Hosts implementing `ReasoningSession` must add
`evaluate_signed_point`; stored rules and graph data require no migration.
Run `uv run --locked pytest tests/test_range_reasoning.py -k signed_point`
to compare the start and exclusive end of a denial with its range proof.

`RangeAdmissionLimits` caps scanned neutral history versions, segments and
winner memberships. The native engine applies `PointReasoningLimits` to each
segment, and output and quote bytes are bounded across the call. None of these
counters is a hard wall-time or RSS guarantee. The offline example in
`tests/test_range_reasoning.py` exercises a typed comparison, an explicit
denial, a later retraction, and replay of the earlier cited result.
