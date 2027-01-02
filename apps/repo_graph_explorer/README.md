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
- `--no-index` skips building the hybrid index and uses literal search.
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
  to literal Cypher text matching and the UI says so. No index is created on read.

## Search and Cypher

**Full-text search** (default hybrid: lexical + vector, graph traversal for
related entities) returns entities and passages; clicking a passage opens the
pinned source reader with real line numbers and, for GitHub snapshots, a link
to the exact blob at that commit. Filters: label, path prefix, mode.
If the index is unavailable, label, path prefix and API `source_kind` still
apply before the limit. A passage can match the selected label through its owner
(or as `Chunk`). The fallback searches names, paths and passage text literally;
it does not provide BM25, vector ranking, or graph expansion. Use the same search
form on a snapshot built with `--no-index` to try it. Older snapshots work unchanged.

**Cypher** runs against the native GestaltDB subset (`kb.cypher` rejects write
clauses at both the app guard and the library). In the workbench, click an
example to load and run it, or edit it and press Ctrl/Cmd+Enter. A result updates
both the table and the graph; an empty or table-only result says so instead of
leaving the previous graph in place. Failed runs leave the graph unchanged.
`id(n) AS node_id` draws nodes, and `src_id / predicate / dst_id` draws edges.
Select **Inspect** in a result row to open a node in the inspector. Existing
snapshots do not need to be rebuilt for this release.

**Graph navigation.** Select a node on the canvas or in **Nodes in this view**.
Use **Highlight connected types** to spotlight a type among the visible neighbors,
or **Explore connections** to fetch direct links from the snapshot, not just the
current graph. Filter by node type, relationship, and direction; filters apply
before paging, and every page retains the selected anchor. **Expand by hops**
instead shows a bounded multi-hop traversal. **Back** restores the previous view
and selected node; **Overview** returns to the repository structure.

**Filter the plot.** In **Schema**, click a node label or relationship type to
select it; Ctrl/Cmd-click to add or remove types. **Add to selection** does the
same without a modifier. This filters the current page or Cypher plot, not the
Cypher result table. A relationship is shown only when both of its nodes remain
visible. **Filter compatible relations** selects ontology relationships that
can connect the chosen labels: one allowed domain and one allowed range must
match, including subtypes. Undeclared relationships can be selected manually.
Use **Clear plot filters** to restore the plot, or **Browse selected labels**
to start a repository-wide browse instead. No snapshot rebuild is needed.

**Share a view or hand it to an agent.** Use **Copy view link** to reopen the
browse or direct-connection scope, page, plot filters, and selected node. Serve the same
snapshot on the receiving machine; a link aimed at a different snapshot is
rejected even if it has the same Git commit. Adjust the loopback port if needed.
A Cypher projection can share a selected node's direct connections, but the URL
never includes or runs the query. Existing snapshots need no rebuild.

**Copy agent handoff** in the inspector produces versioned JSON with the
snapshot and node IDs, a view link, up to 12 direct links per direction, and the
first 40 lines of the open citation or node preview, if available. The packet
marks excerpts and link lists that were shortened. It may include repository
paths and captured source code; review it before sending it to another person or
agent. The app copies locally and does not send the packet anywhere.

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

This is the original baseline; see [#250](https://github.com/mylonasc/synirmos/issues/250)
for subsequent pinned-session and horizon-read optimizations and remaining work.

### `langchain-ollie` replay on Synirmos 0.7.4

Commit `aee744f99b1e51726f2ec045fd47dd77d06fbf24`; CPython 3.11.14, fresh LMDB,
local Git cache (no network clone), 20 Git commits, and the hybrid index enabled:

| Build stage | Synirmos 0.7.0 / GestaltDB 0.18.1 | Synirmos 0.7.4 / GestaltDB 0.18.5 |
| --- | ---: | ---: |
| Ingest 97 parsed files | 212.40 s | 61.85 s |
| Ingest Git history | 138.13 s | 32.73 s |
| Build hybrid index | 12.39 s | 5.82 s |
| Parse source files | 0.45 s | 0.41 s |
| Everything else | 2.32 s | 1.14 s |
| **Total** | **365.69 s** | **101.95 s** |

One wall-clock run per stack, not a throughput target or a dependency-only
comparison. Counts, graph census, gaps, index readiness, and all captured blob
IDs matched between runs and against the original snapshot. Git selection and
diffs took 0.06 s on the current stack, included in “everything else.” Median
file ingest on 0.7.4 rose from 0.11 s for the first 20 files to 1.27 s for the
last 20; file sizes and graph shapes also vary.
With `--commits 0 --no-index`, a second run took 63.90 s and kept the same
captured files, at the cost of history queries and hybrid search.
One matching run with `GESTALTDB_EXPERIMENTAL_TEMPORAL_CATALOG=1` took 47.67 s
with the same census, gaps, and blobs. This is an opt-in experiment, not a
recommendation to change the default.

In a separate `cProfile` replay of the full build (187.8 s with profiler
overhead), the largest ingestion costs were cumulative times in these paths:

| Path | Profiled time |
| --- | ---: |
| Write admission: look up incoming version IDs for retries | 84.55 s |
| Merge provenance supports for records already present | 38.17 s |
| Write admission: prefetch destination and endpoint histories | 13.37 s |
| Publish the temporal versions and current projection | 12.85 s |

Almost all retry-check time on 0.18.5 was spent validating canonical commit
history when an incoming version ID wasn't in the derived index (6,903 commit
visits across 117 retry-check batches). These are profiled call-tree totals,
not extra wall time to add to the table above. GestaltDB 0.18.6 addresses that
path on LMDB ([#627](https://github.com/mylonasc/gestaltdb/issues/627)).

The [fixed-size ingestion probe](../../scripts/experiments/ingest_history_probe.py)
still shows history-dependent work on 0.18.5: one new File took a median of
17.87 ms after one wide commit (267 envelope decodes) and 16.00 ms after 34
narrow commits (176 decodes). The wide **update** median was 28.93 ms with
270 decodes, matching the work count from the 0.18.5 release probe. Unlike the
repository run, each case holds the incoming batch size at one File.

Use Python 3.12 or 3.13 for repositories using Python 3.12 syntax; the Python
parser uses the running interpreter's AST. On this repository a fresh Python
3.13 run eliminated four `python-syntax` gaps and produced 256 more entities
and 38 more passages. Use the same interpreter when comparing timings.

To replay without counting clone time, point `source` at a local checkout or
bare clone containing the pinned commit. Omit `--no-index` to measure the hybrid
index; change `--commits 0` to `--commits 20` to include the history phase.

```bash
source=/path/to/langchain-ollie
output=$(mktemp -d)/snapshot
uv run --locked --extra rag python -m apps.repo_graph_explorer \
  "$source" --ref aee744f99b1e51726f2ec045fd47dd77d06fbf24 \
  --workspace "$output" --commits 0 --no-index --build-only
```

### Compare GestaltDB releases on the same checkout

On the same `langchain-ollie` commit, upgrading only GestaltDB reduced the
median build time from **99.71 s to 87.70 s (12.0%)**. This comparison used
three fresh LMDB builds per wheel, CPython 3.11.14, 20 Git commits, the hybrid
index, and no experimental catalog override. Both arms used the same Synirmos
source and local bare clone. Graph counts, parser diagnostics, index readiness,
and captured source bytes matched.

| Stage (median seconds) | 0.18.5 | 0.18.6 |
| --- | ---: | ---: |
| File ingestion | 60.56 | 48.85 |
| Git history ingestion | 32.11 | 30.16 |
| Hybrid index | 5.65 | 5.56 |
| Source parsing | 0.42 | 0.34 |
| **Total** | **99.71** | **87.70** |

Stage medians are independent and need not sum to the median build time.

In separate profiled builds, retry admission went from 6,903 strict history
visits to zero (82.58 s → 0.14 s in the retry lookup). That does not translate
directly to wall time savings: destination-history loading and auditing grew
from 13.10 s to 69.59 s, and provenance support merging still took 37.59 s on
0.18.6. These are cumulative profile times, not additional wall times. The
next target is [destination and endpoint admission (#248)](https://github.com/mylonasc/synirmos/issues/248),
not parsing or index building.

The [stage timing probe](../../scripts/experiments/repo_ingest_probe.py) builds
a fresh Explorer snapshot and emits JSON. It defaults to 20 Git commits and
the hybrid index. To compare the current locked dependency with 0.18.5 without
changing the environment, install the old wheel into a temporary overlay and
use it only for the baseline process:

```bash
source=/path/to/langchain-ollie
ref=aee744f99b1e51726f2ec045fd47dd77d06fbf24
root=$(mktemp -d)
uv sync --locked --extra rag --python 3.11
uv pip install --no-deps --target "$root/native-0185" 'gestaltdb==0.18.5'
PYTHONPATH="$root/native-0185" .venv/bin/python -m scripts.experiments.repo_ingest_probe \
  "$source" "$root/before" --ref "$ref"
.venv/bin/python -m scripts.experiments.repo_ingest_probe \
  "$source" "$root/after" --ref "$ref"
```

Use fresh output directories for each trial and `--profile /path/to/result.prof`
in separate runs for call-tree timings; profiling changes wall time.

## Develop and test

Keep the backend on 8791 and run `npm --prefix apps/repo_graph_explorer/frontend run dev`
for the Vite client on http://127.0.0.1:5191 (API requests only are proxied).
The graph canvas is Studio's `DefaultSvgGraphCanvas`, imported from the sibling
source tree via the `@studio-graph` alias — no separate Studio install.

```bash
npm --prefix apps/repo_graph_explorer/frontend test
uv run --locked --extra rag python -m pytest apps/repo_graph_explorer/tests -q
npm --prefix apps/repo_graph_explorer/frontend exec -- playwright install chromium
npm --prefix apps/repo_graph_explorer/frontend run test:e2e
```

Playwright builds the production bundle, ingests a temporary two-commit Git
fixture with and without the index, and drives real HTTP servers without mocks.
Set `EXPLORER_E2E_PORT` if ports 8797 and 8798 are busy. Traces and screenshots
are saved on failure.

### Real-repository demo

The smoke test uses a pinned public `mylonasc/tf_gnns` revision and requires GitHub
access only for ingestion. Start with a new snapshot directory:

```bash
export EXPLORER_DEMO_SNAPSHOT=/tmp/tf-gnns-explorer-86e3c0db
uv run --locked --extra rag python -m apps.repo_graph_explorer \
  https://github.com/mylonasc/tf_gnns --ref 86e3c0db83fa290d25169817423b9fd308ba058c \
  --workspace "$EXPLORER_DEMO_SNAPSHOT" --commits 0 --build-only
npm --prefix apps/repo_graph_explorer/frontend run test:e2e
uv run --locked --extra rag python -m apps.repo_graph_explorer.server "$EXPLORER_DEMO_SNAPSHOT"
```

For a manual walkthrough: open Cypher and run **Classes and their methods**, or
query `MATCH (c:Class {name: 'TfGNNsMPNN'}) RETURN id(c) AS node_id, c.path AS path`.
Use the path to distinguish the two implementations, inspect the class, choose
**Explore connections → Method → DEFINES**, and preview its pinned Python source.
The GitHub link should point to the snapshot SHA, not the branch tip.
Use **Copy agent handoff** to inspect the same commit, class, and captured
source in the copied JSON.
On the **Classes and their methods** plot, click **Class**, Ctrl/Cmd-click
**Method**, then click **Filter compatible relations**. **DEFINES** is selected
and the table still contains all rows from the query.

### Usability review

- Cypher examples previously loaded text without running, and scalar/empty
  results could be mistaken for the graph from another query. The workbench now
  exposes the result type and connects projected rows directly to inspection.
- Canvas selection previously only highlighted links already drawn, and the
  multi-hop fanout could omit neighbors. The direct-connection view enumerates
  the snapshot in pages; the on-canvas spotlight explicitly covers visible nodes.
- Inspector previews previously requested a fixed range as an exact citation,
  failing on short files or near EOF. Previews now stop at EOF; citations still
  request exact line ranges.
- The first production-browser run caught a search crash the mocked test did not:
  Synirmos returns a string for `why`, but the UI called `.join()` on it. Both the
  hybrid and fallback UI contracts now use a string.
- The index-free fallback previously ignored filters and returned ungrounded
  passages. Real HTTP and Chromium tests now verify scope, exact captured source,
  and search without an index ([#261](https://github.com/mylonasc/synirmos/issues/261)).
- For bigger repositories, profile high-degree connection reads and dense graph
  rendering before increasing page sizes.
