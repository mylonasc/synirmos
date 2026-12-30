# Repo Graph Explorer

One command ingests a Python repository — a GitHub/Git URL, a local Git
checkout, or a plain directory — into an ontology-grounded entity/relation
snapshot built with [Synirmos](../../src/synirmos), then serves a React UI for
navigable **full-text search**, **read-only Cypher**, and graph browsing. Every
result carries provenance down to the exact captured source lines.

## Run it

Use Node.js 22+, npm and `uv`. From the Synirmos repository root:

```bash
npm --prefix apps/repo_graph_explorer/frontend ci
npm --prefix apps/repo_graph_explorer/frontend run build

uv run --locked --extra rag python -m apps.repo_graph_explorer \
  https://github.com/example/widgets --workspace /tmp/widgets-snapshot
```

Open **http://127.0.0.1:8791**. The server only listens on loopback, validates
`Host`/`Origin`, and sends CSP/no-sniff headers. The same command works with a
local path; plain directories are walked from disk, Git checkouts are read from
their committed tree at `--ref` (default `HEAD`).

Useful flags:

- `--ref <sha|branch>` pin another revision; `--commits N` also ingest the last
  N commits as `Commit`/`Change` history (0 disables).
- `--build-only` stop after building; `--serve-only` / `--reuse` skip the build
  and serve the completed snapshot in `--workspace`.
- `--port`, `--clone-depth` control the server and shallow URL clones.
- The build streams timestamped progress lines — clone, listing, folder tree,
  per-file parsing, each commit, and the hybrid index sync — so long runs never
  look stuck. `--quiet` keeps only the phase summaries.

## Larger graphs and LMDB sizing

The graph is one embedded GestaltDB LMDB store. Its *map size* is a virtual
address-space reservation (not disk), so over-reserving is nearly free on 64-bit
Linux; the file only grows with the pages it actually writes. A big repository
can outrun the default, which surfaces as `lmdb.MapFullError: MDB_MAP_FULL`. The
explorer handles this two ways:

- `--graph-map-size SIZE` pre-sizes the store up front (`8G`, `512M`, or bytes;
  default 8 GiB). Readers reopen the store with the reservation the build
  actually used, which the snapshot records in `snapshot.json`.
- If the store still fills mid-build, the run **pauses and asks** before growing
  it. Answering `y` calls `env.set_mapsize`, then re-runs the exact ingest that
  failed — safe because one ingest is one write transaction, so a failed one
  left nothing partial. `--map-growth yes` grows automatically; `--map-growth no`
  stops with a clear error. Headless runs (no terminal) default to growing.

```
LMDB graph store is full at 16 MiB. Grow the map to 32 MiB and continue? [Y/n] y
[   4.1s] lmdb: map full at 16 MiB; grew graph store to 32 MiB
```

So you rarely need `--graph-map-size` at all — the default plus approved growth
handles larger graphs. Set it higher only to avoid stopping mid-build.

## What the snapshot contains

- **Structure first:** one deterministic pass over the whole file listing emits
  `Folder -[:CONTAINS]-> Folder/File` even for files that are skipped by policy
  (binary, oversized, dot-directories, LFS); skips are recorded as manifest gaps.
- **Per-file parsing:** Python symbols (`Class`/`Function`/`Method` with line
  numbers, docstring `Chunk`s, `IMPORTS` references), Markdown sections, links,
  and `FileVersion -[:OF_FILE]-> File` identity nodes with Git blob OIDs.
- **Self-contained bytes:** captured content is stored content-addressed under
  `<workspace>/blobs/`, so browsing and the source reader never need the
  original clone. `snapshot.json` pins the commit and file→blob map.
- **Hybrid index:** LanceDB BM25 + offline 32-dim hash vectors (no external
  model service). Without the `rag` extra the app still runs; search falls back
  to Cypher text matching and the UI says so.

## Search and Cypher

**Full-text search** (default hybrid: lexical + vector, graph traversal for
related entities) returns entities and passages; clicking a passage opens the
pinned source reader with real line numbers and, for GitHub snapshots, a link
to the exact blob at that commit. Filters: label, path prefix, mode.

**Cypher** runs against the native GestaltDB subset (`kb.cypher` rejects write
clauses at both the app guard and the library). The **Examples** list ships
ready-made queries with hover tooltips explaining each one; `id(n) AS node_id,
labels(n) AS node_labels` draws nodes and `src_id / predicate / dst_id` columns
draw edges into the graph panel. The **Schema** panel lists every label and
predicate in this snapshot with its ontology definition and live count.

## Ingestion timing ([#89](https://github.com/mylonasc/synirmos/issues/89))

Run `uv run python -m apps.repo_graph_explorer.trace_ingest` from the project root
for a temporary-store reproducer. Each tuple gives File counts in
successive seed commits. The timed operation writes one new or previously seen
File. Wall times are medians of three unprofiled runs. Nested cProfile times come
from a separate run; don't sum them. Generator entry and exit both count as calls.

On GestaltDB 0.18.1, a separate Synirmos checkout replay slowed from 1.3 s/file
(files 11–20) to 7.0 s/file (161–170). A 120-file profile spent 627 of 758 s
in `get_commit`, including 3.76 million payload copies. Support reads pin and
open views, each walking the commit prefix. Writer `_fresh` also reads history.

| Seed | New File (ms) | Existing File (ms) | Existing File payload copies |
|---|---:|---:|---:|
| 1 | 10 | 16 | 56 |
| 16 separate commits of 1 | 10 | 30 | 139 |
| 32 | 16 | 47 | 738 |
| 128 | 33 | 158 | 2,850 |
| 128 then 1 | 18 | 97 | 1,071 |

Holding the first and last commits at one File each, inserting 32 unrelated
two-File commits raised `get_commit` calls from 15 to 79 on an update, exactly
two extra reads per intervening commit. The new-ID control stayed at five calls.

Diagnosis verified; optimization pending. Next measure one pinned support session
and validated horizon reads that avoid copying entire commits. Check isolation,
corruption detection and replay alongside timing and copy counts.

## Develop and test

Keep the backend on 8791 and run `npm --prefix apps/repo_graph_explorer/frontend run dev`
for the Vite client on http://127.0.0.1:5191 (API requests only are proxied).
The graph canvas is Studio's `DefaultSvgGraphCanvas`, imported from the sibling
source tree via the `@studio-graph` alias — no separate Studio install.

```bash
npm --prefix apps/repo_graph_explorer/frontend test
uv run --locked --extra rag python -m pytest apps/repo_graph_explorer/tests -q
```
