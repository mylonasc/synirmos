# KG Studio

Interactive inspection for Synirmos extraction strategies. Upload or paste
text (or open a bundled sample), pick a vocabulary, run an extraction strategy,
and inspect the proposed entities, relations, and document passages with
evidence spans. The studio is a review-only demo: nothing is approved or
published, and visual resolution clusters are not canonical identity.

### Layout

```text
apps/kg-studio/
  src/kg_studio/        FastAPI backend (capture, strategies, pipeline, store)
  samples/              Three fictional Markdown documents
  frontend/             React + TypeScript + Vite single-page app
  tests/                Backend API and pipeline tests
```

Backend seams reused from the library: `capture_text`, `TextParser`,
`LangChainChunker`, `ExtractionSchema`, and `propose_and_validate`. Visual
clustering in `strategies/resolution.py` is standalone display-only grouping
(it does not use `ResolutionMap` or assert canonical identity). The HTTP layer
lives in `src/kg_studio/routes.py`; `main.py` is composition only.

### Run it

```sh
cd apps/kg-studio
uv sync
(cd frontend && npm ci && npm run build)
uv run kg-studio
```

Open `http://127.0.0.1:8765`. The server serves the built UI from
`frontend/dist`. For frontend development, keep the backend running on port
8765 and start Vite separately:

```sh
cd frontend
npm ci
npm run dev      # Vite on :5173, with API calls proxied to the backend on :8765
```

Uploads are capped at 512 KiB. Exports are `GET /api/runs/{id}/export?format=`
with `json`, `markdown`, or `csv`.

### Strategies

Strategy metadata drives both the API and the React forms. Each NER strategy
exposes descriptors (`fields_for`) with slider/number/boolean/select fields;
resolution strategies are visual-only groupings.

- `heuristic` (default, offline): deterministic lexical baseline. Capitalised
  spans, dates, amounts, and quoted titles with vocabulary, suffix, and
  grammatical hints. Relations come from predicate cue phrases or
  nearest-neighbour pairing. No model, network, or GPU.
- `ollama`: sends chunk text to an Ollama `/api/chat` model and parses the
  returned JSON mentions/relations through the same validation boundary.
  Requires Ollama at `http://127.0.0.1:11434` and a pulled model.
- `gliner`: local GLiNer model. Only listed as ready when the optional
  `gliner` extra is installed (`uv sync --extra gliner`); otherwise the API
  returns the install hint.
- Resolution `none`, `exact`, `normalized`, `fuzzy`, `tfidf`: display-only
  clustering to exercise the graph and inspector. They never assert canonical
  entity identity.

Adding a strategy means adding a module under
`src/kg_studio/strategies/`, registering its descriptor in the catalog, and
implementing the `propose` seam against `ExtractionOperation`. The frontend
renders whatever fields the descriptor advertises; no UI change is needed for
new scalar fields.

### Schema presets and samples

Four starter vocabularies (`generic`, `research`, `legal`, `product`) ship in
`src/kg_studio/presets.py`. Users can edit every class and predicate ID in the
UI. Bundled samples suggest a preset on open:

| sample     | suggests |
| ---------- | -------- |
| `research` | `research` |
| `contract` | `legal` |
| `product`  | `product` |

### Annotations and runs

- Runs are `POST /api/runs` with `{document_id, config}`, polled via
  `GET /api/runs/{id}` until `succeeded`/`failed`, then
  `GET /api/runs/{id}/result`.
- Manual mention annotations must match the source exactly
  (`name === quote`) or the API returns 400. Manual relations may reference
  resolved entity IDs. Both are stored on the document and only take effect
  on the next run; the config-plus-annotation signature marks results stale.
- All runs use a fabricated review-only local scope with
  `ApprovalStatus.PROPOSED`. Chunking is read-only diagnostics: documents are
  chunked once at capture and `RunConfig.chunking` is ignored.

### Graph controls and limits

- Scroll over the graph to zoom at the pointer. Drag the background to pan,
  drag a node to pin it, or double-click a node to focus it. The force-directed
  layout can be reset; fit-to-view frames the visible graph.
- The offline heuristic can miss or mislabel mentions and relations. Clusters,
  scores, and layout are inspection aids, not reviewed decisions.
- The app has no authentication, durable store, or publication path. Keep it
  local. An Ollama run sends passage text to the configured endpoint; check
  where it points before opening private data.
