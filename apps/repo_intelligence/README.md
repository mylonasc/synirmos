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

## Enable Agentic QA

Build a new snapshot to get docs-to-symbol links, then start the app with a
tool-capable chat model. Set `OPENAI_API_KEY` in the server's environment first:

```bash
repo=/path/to/tf_gnns/clone
snapshot=/path/to/new-snapshot
uv run --locked --extra rag --extra openai python -m examples.onto_kg.repo_demo \
  build "$repo" "$snapshot" --embedding-model text-embedding-3-small
uv run --locked --extra rag --extra openai python -m apps.repo_intelligence.server \
  "$snapshot" --chat-model gpt-4o-mini
```

Open **Agentic QA** and try “Where is `GraphNetMLP` defined, and which docs
describe how to use it?” The side panel shows tool arguments, structured
results, Cypher and bound parameters, source citations, and any subgraphs.
The trace appears with the answer; it does not expose model reasoning.

- `OPENAI_BASE_URL` changes the API endpoint. `REPO_CHAT_BASE_URL` and
  `REPO_EMBEDDING_BASE_URL` can override it independently, with optional
  `REPO_CHAT_API_KEY` and `REPO_EMBEDDING_API_KEY`. Leave credentials on the
  server; they are not written to the snapshot or sent to the browser.
- Without `--embedding-model`, the snapshot uses local hash vectors alongside
  BM25 (good for offline testing, not a semantic embedding model). The same
  embedding model, endpoint and optional `--embedding-dimensions` used at build
  time must be available for hybrid search. Browse-only mode remains offline.
- Building with hosted embeddings sends indexed text to that provider. QA
  sends the question and the tool excerpts it uses to the chat provider. Use a
  provider appropriate for your repository. Starting without `--chat-model`
  (and without `REPO_CHAT_MODEL`) leaves QA off.

## End-to-end browser walkthrough

`e2e_workflow.py` drives a real browser through the whole workflow: filtered
docs search, the `DOCUMENTS` graph, a pinned source reader, then an Agentic QA
question with a cited answer, structured tool trace and docs-to-symbol
subgraph. It starts its own server, asserts the hybrid tool mode and bound
Cypher parameters, and stores screenshots plus a `manifest.md` (answer, Cypher,
tool summary) in the shots directory:

```bash
uv run --locked --extra rag --extra openai --with playwright \
  python apps/repo_intelligence/e2e_workflow.py "$snapshot" \
  --chat-model gpt-4.1-mini --shots-dir /tmp/opencode/repo-intelligence-e2e
```

The snapshot must be built with `--embedding-model text-embedding-3-small` (the
small default embedding model); the script exits with a rebuild hint otherwise.
Because this exercises the hosted models, it needs `OPENAI_API_KEY` and is not
part of CI. A failing run stores `failure.png` beside the other shots.

### Develop and test

Keep the backend running on port 8780. `npm --prefix apps/repo_intelligence/frontend run dev`
opens the Vite development client on http://127.0.0.1:5180; it proxies only API
requests. The app imports Studio's SVG renderer and layout from the sibling
source tree; it doesn't need a separate Studio install or server.

```bash
npm --prefix apps/repo_intelligence/frontend test
uv run --locked --extra rag python -m pytest apps/repo_intelligence/tests -q
```
