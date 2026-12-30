# Synirmos architecture explorer

The [overview](assets/architecture-overview.svg) shows the model-free path from parsers into the KnowledgeBase workspace, whose GraphDB is backed by GestaltDB. The [detailed diagram](assets/architecture-detailed.svg) adds validation, opt-in review, separate TBox and ABox search, and the read-only feedback loop. Sources, parsers, and candidate extractors are shown outside the workspace because they supply inputs rather than owning graph state.

## Run locally

Use Node.js 22 LTS or newer. From the repository root:

```sh
cd docs/diagraming
npm ci
npm run dev
```

Open the URL printed by Vite. Switch between **Overview** and **Detailed**, click a card for its description and source link, or play the tour to highlight each path. The **Theme** menu switches between Tokyo Night (default) and Daylight. Motion defaults to the system preference and can be toggled in the toolbar. Use the canvas controls to zoom or fit the view.

`npm run build` creates a standalone static app under `dist/`; use `npm run preview` to try the build locally. The explorer does not run Python, models, or a database.

## Edit the diagrams

Both React Flow and the README SVGs use [`src/diagram.mjs`](src/diagram.mjs):

- **`stages`** defines shared card titles, optional implementation labels, legend categories, descriptions, API names and source paths.
- **`placements`** lists `[stageId, x, y, width, height, overrides?]` for each view. Use `overrides` for view-specific wording.
- **`group`** defines the KnowledgeBase boundary as `[x, y, width, height]` plus the IDs of its member cards. All coordinates in the definition are relative to the full canvas.
- **`edges`** lists `[edgeId, sourceId, sourcePort, targetId, targetPort, options?]`. Set `optional: true` for dashed paths; use `via: [[x, y], …]` for bends and `label: [copy, x, y]` for a caption. See [`src/geometry.mjs`](src/geometry.mjs) for ports.
- **`steps`** lists `[title, description, highlightedNodeIds, animatedEdgeIds]` for each view’s tour.

To customize colors, edit or add a preset in [`src/themes.mjs`](src/themes.mjs). Presets share the same card categories and arrow styles, and new presets appear in the Theme menu. `defaultTheme` chooses the initial explorer palette and the palette used for both static SVGs.

After editing, regenerate the SVGs and commit them with the source changes:

```sh
npm run export
npm test
npm run export -- --check
npm run build
```
