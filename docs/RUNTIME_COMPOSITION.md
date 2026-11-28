# D5 run composition

Initial D5/#16 checkpoint: single-writer journal append state, document
`DOCUMENT_OBSERVED` events and thin standalone/combined run composition over the
existing capture/parse/chunk/mapping/writer/reader pieces. No new engine, Git
rewrites or provider transports. Run
`examples/onto_kg/notebooks/D5_standalone_and_composed.ipynb` offline
(disposable stores only; no agent, model or network).

## What composes

`run_standalone(source, config)` freezes capture, parses, chunks and returns
revisions/parsed/chunks/gaps without a database. `mapping_items(run, mapper,
data)` projects neutral writes; callers pack with the concrete writer's
`encoded_payload_bytes` and explicit policy, preserving native sizing.
`document_revision_events(revisions)` emits retry-stable journal events from
revision identity/horizons, never repository IDs or DB clocks. Combined runs
write document and repository projections into one store under separate
collections/policies, preserving original PR/commit identities and horizons.

Restart duplicates replay idempotently: mapping intents fingerprint complete
neutral payloads, so exact replay adds no commits; frozen sources never reopen
mutable files. Old v1 graph/record/sink paths are already removed; new
envelopes are versioned and never reinterpret old jobs. Full worker/job
versioning and docstring-specific mappings remain active D5 work, not silent
debt.
