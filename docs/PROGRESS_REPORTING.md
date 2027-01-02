# Progress reporting for ingestion and indexing

Long-running synchronous `KnowledgeBase` operations accept an optional
`on_progress: ProgressCallback | None = None` callback that emits immutable,
JSON-serializable `ProgressUpdate` snapshots (with `.to_dict()` and `.fraction`).
No UI library (`tqdm`, `rich`), checkpoint directory, or background thread is
required.

## Supported methods

| Method | `operation` | Phases emitted | Cancellation |
| --- | --- | --- | --- |
| `kb.ingest_many(..., total=..., on_progress=..., cancel_event=...)` | `"ingest_many"` | `started`, per-item `skipped` or `parsing` → (`extracting`…) → `committing` → `item_completed`, then `completed` / `cancelled` / `failed` | `cancel_event` |
| `kb.ingest(..., on_progress=..., cancel_event=...)` | `"ingest"` | `started`, optional `parsing`, optional `extracting`…, `committing`, then `completed` / `cancelled` / `failed` | `cancel_event` |
| `kb.ingest_text(..., on_progress=..., cancel_event=...)` | `"ingest_text"` | `started`, optional `extracting`…, `committing`, then `completed` / `cancelled` / `failed` | `cancel_event` |
| `kb.replace_text(..., on_progress=...)` | `"replace_text"` | `started`, optional `committing`, then `completed` / `failed` | — |
| `kb.sync_index(..., on_progress=...)` | `"sync_index"` | `started`, `preparing`, `embedding` (per embed batch), `indexing`, then `completed` / `failed` | — |
| `kb.sync_ontology_index(..., on_progress=...)` | `"sync_ontology_index"` | `started`, `preparing`, `embedding` (when rebuilt), `indexing`, then `completed` / `failed` | — |

In `kb.ingest_many(sources, ...)`, `total_items` is inferred automatically when
`sources` implements `collections.abc.Sized`, overridden when `total=` is passed,
and `None` for streaming iterators/generators.

## Relationship to `resumable.IngestProgress`

Synirmos exposes two complementary progress models:

- **`ProgressUpdate` (`synirmos.ProgressUpdate`)**: synchronous `KnowledgeBase`
  ingestion and index synchronization (`ingest_many`, `ingest`, `ingest_text`,
  `replace_text`, `sync_index`, `sync_ontology_index`). Reports item identity
  (`item_index`, `source_key`, `revision_id`, `media_type`, `parser_name`,
  `language`), stream counters (`completed_items`, `skipped_items`,
  `processed_items`, `total_items`), nested passage counters
  (`completed_passages`, `total_passages`), cumulative graph counts (`entities`,
  `relationships`, `passages`, `supports`, `diagnostics_count`, `rejected_count`),
  and timing (`elapsed_ms`, `item_elapsed_ms`).
- **`IngestProgress` (`synirmos.IngestProgress`)**: durable, checkpointed
  background runs managed by `IngestHandle` (`ingest_batches_async`,
  `ingest_docling_async`, `ingest_docling_resumable`). Tracks `run_id`, batch
  reuse, cached passages, Docling conversion reuse, and extraction config.

A callback was chosen as the primary abstraction over a generator so existing
return types (`IngestManyReport`, `StructureReport`, `IngestReport`,
generation ID) stay backwards compatible, intra-document passage updates do not
require hybrid yield/return protocols, and bounded parallel preparation (#270)
can emit updates without changing the public API.

## Behavioral guarantees

- **Zero overhead when omitted**: when `on_progress=None`, no `ProgressUpdate`
  objects or progress closures are constructed.
- **Lock hygiene**: `on_progress` is never invoked while holding
  `KnowledgeBase._write_lock`, so callbacks may safely inspect workspace state,
  perform concurrent reads, or update UIs without deadlock.
- **Callback errors**: matching `IngestHandle._emit`, ordinary `Exception`
  subclasses raised inside `on_progress` are logged at debug level and suppressed
  so a broken pipe or closed UI socket cannot abort a commit. `BaseException`
  (such as `KeyboardInterrupt`) still propagates.
- **Cooperative cancellation**: pass a `threading.Event` via `cancel_event=` to
  `ingest_many`, `ingest`, or `ingest_text`. When set, Synirmos raises
  `IngestCancelledError` at the next item, passage, or pre-commit boundary,
  emitting a terminal `phase="cancelled"` update with the committed prefix.
- **Parallel preparation (`workers > 1`, #270 S3)**: in sequential runs
  (`workers=1`), events are strictly ordered per item. With `workers > 1`,
  `parsing` and independent `extracting` events may interleave across distinct
  `item_index` values while `committing` and `item_completed` remain in input
  order. `on_progress` invocations are serialized across worker and writer
  threads without ever holding `KnowledgeBase._write_lock`.

## Example: repository code + docs ingestion

```python
from synirmos import KnowledgeBase, Ontology, ProgressUpdate
from synirmos.embeddings.hash import HashEmbeddings

def show_progress(u: ProgressUpdate) -> None:
    if u.operation == "ingest_many" and u.phase in {"item_completed", "skipped", "completed"}:
        pct = f"{u.fraction * 100:5.1f}%" if u.fraction is not None else "   ?%"
        print(f"[{pct}] {u.phase:<14} {u.source_key or ''} ({u.entities} entities)")
    elif u.operation == "sync_index" and u.phase in {"embedding", "indexing", "completed"}:
        print(f"[sync] {u.phase}: {u.processed_items}/{u.total_items} — {u.message}")

with KnowledgeBase.open("./repo-kb", ontology=Ontology.structural(), embeddings=HashEmbeddings()) as kb:
    report = kb.ingest_many(captured_repo_files, on_progress=show_progress)
    generation = kb.sync_index(on_progress=show_progress)
```

For a complete Git repository CLI that forwards `on_progress` through file
ingestion and hybrid indexing, see [examples/onto_kg/repo_demo.py](../examples/onto_kg/repo_demo.py)
(`--progress`).
