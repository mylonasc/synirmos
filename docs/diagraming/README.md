# Synirmos architecture explorer

The [overview](assets/architecture-overview.svg) shows the model-free path from parsers to GestaltDB. The [detailed diagram](assets/architecture-detailed.svg) adds validation, opt-in review, separate TBox and ABox search, and the read-only feedback loop.

## Run locally

Use Node.js 22 LTS or newer. From the repository root:

```sh
cd docs/diagraming
npm ci
npm run dev
```

Open the URL printed by Vite. Switch between **Overview** and **Detailed**, click a card for its description and source link, or play the tour to highlight each path. Motion defaults to the system preference and can be toggled in the toolbar. Use the canvas controls to zoom or fit the view.

`npm run build` creates a standalone static app under `dist/`; use `npm run preview` to try the build locally. The explorer does not run Python, models, or a database.

## Edit the diagrams

Both React Flow and the README SVGs use [`src/diagram.mjs`](src/diagram.mjs):

- **`stages`** defines shared card titles, short display lines, pop-up descriptions, API names and source paths.
- **`placements`** lists `[stageId, x, y, width, height, overrides?]` for each view. Use `overrides` for view-specific wording.
- **`edges`** lists `[edgeId, sourceId, sourcePort, targetId, targetPort, options?]`. Set `optional: true` for dashed paths; use `via: [[x, y], …]` for bends and `label: [copy, x, y]` for a caption. See [`src/geometry.mjs`](src/geometry.mjs) for ports and colors.
- **`steps`** lists `[title, description, highlightedNodeIds, animatedEdgeIds]` for each view’s tour.

After editing, regenerate the SVGs and commit them with the source changes:

```sh
npm run export
npm test
npm run export -- --check
npm run build
```
