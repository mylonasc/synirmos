# Standalone and composed document runs

Document `DOCUMENT_OBSERVED` events and standalone/combined composition reuse
the capture/parse/chunk/mapping/writer/reader pieces. Shared recovery for composed
runs is deferred in [#16](https://github.com/mylonasc/synirmos/issues/16), under
Technical debt #73. Run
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
mutable files. Job envelopes are versioned; unsupported versions are rejected.
Durable job files do not provide general document execution or shared-ledger
recovery. Python docstring projection is opt-in (below).

## Explicit bounded-page continuation

`run_standalone(source, config, continuation=None)` processes one source page,
not the whole selection regardless of budget. `DocumentRun.continuation`,
`gaps` and computed `status` make omitted pages explicit; a truncated capture
returns `document-run-truncated` rather than successful-looking completeness.
Resume by passing that token with the **same frozen source/configuration**.

Run-v2 tokens wrap the source's immutable manifest/selection/limit token and
bind parsing settings/library identity, chunker artifact, byte limits and the
run format. Changed source data, selection, settings or limits are rejected;
exact frozen restart/retry produces the same page/artifacts. `config_fingerprint`
is retained on the result. Empty explicit selections are COMPLETE.

This repairs page omission, not cumulative job execution/budget persistence.
Each invocation still uses its declared page allowance. Runtime must persist a
shared ledger/continuation before resuming and own graph/journal replay; that
work is deferred in #16. Mapping and result tuples remain bounded by page settings, not
streaming/RSS/time guarantees or general D2/D5 acceptance.

## Pure repository document-view projections

`sources/projections.py` maps already-captured objects to stable `TextDocument`
identities with `OriginReference` bindings: commit messages, work-item bodies
(`None` when absent) and repository paths at a captured commit. Projection is
pure — no I/O, network, fetch or clock reads. Content bytes and observation
timing travel through the explicit capture path (`TextDocumentSource`), never
through those identity helpers.

### Python docstrings (#36)

`docstrings_from_content(snapshot, content, data=blob, source_instance=instance,
timing=timing, limits=limits)` takes one trusted `SnapshotContent` and matching
`ParsedContent` from `ContentExtractor`. Reparse frozen blobs with
`repository-content-v3` to obtain source offsets. Prior previews are cleaned
and truncated and cannot establish original quotes. Job envelopes stay at v2.

The helper checks the snapshot binding and blob SHA-256. It returns a bounded
tuple of `CapturedDocument` values, ready for `TextDocumentSource` and
`run_standalone` (see the D5 notebook). Use one repository-qualified source
instance per access boundary and the corresponding `DocumentMapper` collection.
Timing is explicit: observation time is the information horizon, even for a
historical commit. Capture different commits in separate manifests.

Keys are `docstring:<path>:<qualified name>:<definition line>` (`<module>:1`
for the module). Moving a definition changes its key. Origin binds the snapshot
and commit; `native_revision` is the blob OID. Add the start from
`origin.field = docstring:bytes:<start>:<end>` to a chunk or evidence span to
recover its half-open blob range. Retain the frozen revision and original blob.
Quotes exclude delimiters but preserve escapes, indentation and line endings.
Missing and empty docstrings yield no capture. Syntax errors, truncated symbol
lists, adjacent concatenated literals and count or aggregate byte overflows
fail the projection rather than returning partial evidence.

## Local jobs and journal persistence

Document job **v2** is a breaking envelope/storage change. Only five typed
fields are accepted: integer `envelope_version=2`, nonblank `job_id` and
`subject_id` (at most 1024 characters), and `parser_fingerprint` /
`config_fingerprint` in `sha256:<64 lowercase hex>` form. IDs are opaque:
the filename is the SHA-256 of the UTF-8 job ID, not the ID itself. Reads
validate the whole envelope and requested identity, with a 64 KiB admission cap.
Use `job_path` for diagnostics; do not reconstruct filenames from raw IDs.

The root's ancestors are a trusted application-owned location. Root/jobs/file
symlinks are refused; operations stay anchored to opened directory descriptors.
An exclusive random temporary file is flushed/fsynced, then published with an
atomic no-overwrite hard link. Equal concurrent submissions are idempotent;
different payloads conflict. Directory fsync precedes success. I/O failure is
explicit; retry reads/validates any already-published job. Old v1 files are
neither read as v2 nor changed/deleted. To migrate, explicitly validate/rebuild
the five fields from a trusted original submission and submit v2 to a fresh
directory. Do not automatically follow/import raw v1 job-ID paths. This format
does **not** integrate jobs with execution or a persisted budget ledger.

Journal append calls flush/fsync before committing deduplication state.
An I/O, iterable or cancellation failure truncates only that call's bytes and
fsyncs the rollback; the same events can be retried. Failed rollback poisons
the handle: inspect the file before explicitly reopening. Crash-truncated final
records fail validation; no automatic tail repair/discard is attempted. Gaps
remain observations (not deduplicated across successful calls).

This remains a trusted local single-writer journal, not a multi-process
transaction protocol. An advisory lock excludes cooperating concurrent appends;
device/inode/size/mtime/ctime continuity rejects intervening replacement,
truncation and same-size rewrites without full-log rereads. It does not defend
against a malicious actor mutating an application-owned file concurrently or
provide atomicity with the graph. Reopen validates the complete JSONL log once.

## Verification and recovery limits

Tests: `tests/test_document_run.py`, `tests/test_document_run_paging.py`,
`tests/test_document_jobs.py`, `tests/test_journal_failures.py`,
`tests/test_source_projections.py` and `tests/test_orchestration.py`.
Next: persist shared ledger/continuation across composed runs and failures;
prove restart and duplicate delivery cannot reset spending or duplicate results.
