# D3 scoped context readers

**D3/#14 correctness repairs are in progress, not complete acceptance.** Empty,
in-memory and graph-backed providers share the context port. `GestaltScopedReader`
now borrows authenticated native history from an owned MVCC session. Run
`examples/onto_kg/notebooks/D3_context_providers.ipynb` offline (disposable
LMDB only, no agent/model/network).

## Scope before ranking

Providers filter by `GraphScope.includes` before any text/predicate ranking:
source instance, collection, approval and `ReadPoint` (valid time plus
information horizon). Empty scope means none, never an implicit wildcard.
Staged (`proposed`) records are excluded by default approval sets. Future
observations stay invisible even with an old valid time; the older visible
version wins by `(valid.start, info_horizon, commit, ordinal)`. A retraction wins
only when its own authenticated neutral audit timing/visibility is eligible at
the requested point. Later corrections/reassertions may establish a new winner.
Malformed/unmanaged history fails explicitly; it is not an implicit retraction.
Endpoints must be visible and delivered; referenced evidence must also be visible
and delivered. Dependency/evidence paging remains an active repair (R4/R5).

## Pinned sessions, no hidden work

**Breaking reader/pin v2:** the trusted application obtains a pin using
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

Native authentication/materialization cannot enforce hard candidate, read-byte,
RSS or deadline caps here. The adapter advertises those capabilities as **false**
and refuses requested physical ceilings **before** opening a session, rather
than hydrate data then claim a bound. Physical usage is **unknown (`None`)**, not
zero. Output caps remain enforced, but are not physical-work guarantees.
Retrieval adds usage from every call, preserves unknown measurements and checks
cumulative output usage; its whole-scope traversal inefficiency remains active.

## Extension boundary

`EmptyContextProvider` proves truncation differs from empty.
`InMemoryContextProvider` still needs temporal-winner/cursor/dependency repair
before it is a parity oracle. Graph evidence loading is still required D3
acceptance, not an optional D4 extension: visible evidence-backed records now
raise explicit `UnsupportedReadError` rather than silently returning COMPLETE /
empty. This blocks evidence-backed use until R4 is repaired. Provider receipt
identity (R25) and validated cited retrieval remain active requirements too.
