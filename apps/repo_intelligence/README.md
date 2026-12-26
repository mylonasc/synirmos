# Repository Intelligence

A standalone React app for the [Synirmos repo demo](../../examples/onto_kg/REPO_DEMO.md).
It opens one existing Git snapshot: search code or docs, inspect typed graph links,
and check the original pinned source. No model service, package installation from
the indexed repository, or changes to KG Studio are needed.

## Run it

Use Node.js 22, npm and `uv`. From the Synirmos repository root:

```bash
npm --prefix apps/repo_intelligence/frontend ci
npm --prefix apps/repo_intelligence/frontend run build

# Use a directory produced by repo_demo build; see the walkthrough to create one.
snapshot=/path/to/your/snapshot
uv run --locked --extra rag python -m apps.repo_intelligence.server "$snapshot"
```

Open **http://127.0.0.1:8780**. The app only listens on loopback. It cannot clone
repos, select another snapshot, run Cypher, edit files, or rebuild the index from
the browser. Keep the clone used to build the snapshot: source reads use its Git
objects, not checked-out files. To change commits, stop the server and start it
with another snapshot directory. Stop it with Ctrl+C.

### Try the walkthrough

1. **Model docs → code** loads the model-reference heading. In **Graph**, pick
   `DOCUMENTS tf_gnns.models.gcn`. Click the citation under **Evidence** to read
   the original Sphinx directive or open it on GitHub.
2. Use the arrow beside a graph link to make its connected file the graph focus.
   Filter by `DEFINES` to inspect the symbols in that file.
3. **Find GCN normalization** searches for `inverse_sqrt`. Click a `code-body`
   result to open the original numbered source lines. The commit badge stays the
   same throughout.

### Develop and test

Keep the backend running on port 8780. `npm --prefix apps/repo_intelligence/frontend run dev`
opens the Vite development client on http://127.0.0.1:5180; it proxies only API
requests. The app imports Studio's SVG renderer and layout from the sibling
source tree; it doesn't need a separate Studio install or server.

```bash
npm --prefix apps/repo_intelligence/frontend test
uv run --locked --extra rag python -m pytest apps/repo_intelligence/tests -q
```
