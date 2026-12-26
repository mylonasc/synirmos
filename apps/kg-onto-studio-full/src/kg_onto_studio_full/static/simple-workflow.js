// Simplified local workflow tab backed directly by synirmos.KnowledgeBase,
// Ontology, Pipeline, and RetrievalContext — no publication or review ceremony.

import {buildClassPalette, mountGraphSourcesViz} from "./graph-viz.js?v=4";
import {connectWorkflow, SIMPLE_WORKFLOW_EDGES} from "./workflow-map.js?v=6";

const $ = (id) => document.getElementById(id);
const enc = encodeURIComponent;

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function tip(node, text) {
  if (text) {
    node.dataset.tip = text;
    node.setAttribute("aria-description", text);
  }
  return node;
}

function parseMetadataInput(raw) {
  const trimmed = (raw || "").trim();
  if (!trimmed) return null;
  if (trimmed.startsWith("{")) {
    const parsed = JSON.parse(trimmed);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new Error('Metadata JSON must be an object, e.g. {"project": "Apollo"}');
    }
    return parsed;
  }
  const out = {};
  for (const part of trimmed.split(",")) {
    const piece = part.trim();
    if (!piece) continue;
    const eq = piece.indexOf("=");
    if (eq <= 0) {
      throw new Error(`Invalid metadata entry "${piece}" — use key=value or JSON object`);
    }
    const key = piece.slice(0, eq).trim();
    const val = piece.slice(eq + 1).trim();
    if (!key) throw new Error("Metadata key cannot be empty");
    out[key] = val;
  }
  return Object.keys(out).length ? out : null;
}

function formatCellValue(value) {
  if (value == null) return el("span", "—", "simple-cell-null");
  if (Array.isArray(value)) {
    const wrap = el("span");
    value.forEach((item, idx) => {
      if (idx > 0) wrap.append(document.createTextNode(" "));
      wrap.append(el("span", String(item), "viz-type-pill"));
    });
    return wrap;
  }
  if (typeof value === "object") {
    return el("code", JSON.stringify(value));
  }
  return document.createTextNode(String(value));
}

export function initSimpleWorkflow({api, run, openModels}) {
  let simpleState = null;
  let currentMode = "governed";
  let activeSimplePane = "simple-ontology";
  let loadedOnce = false;
  let cameFromSimpleToModels = false;
  const simpleSourceCache = new Map();

  const governedNav = document.querySelector("nav.workflow:not(#simple-workflow-nav)");
  const simpleNav = $("simple-workflow-nav");
  const simpleMap = $("simple-workflow-map");
  const governedReleaseLabel = $("release")?.closest("label");
  const governedFullReset = $("full-reset");
  const headerSubtitle = $("header-subtitle");
  const modelsReturnBar = $("models-return-simple");
  const simplePane = $("simple-workspace");
  const modeButtons = [...document.querySelectorAll(".mode-tab[data-mode]")];
  const mapButtons = [...document.querySelectorAll("#simple-workflow-map [data-simple-pane]")];

  const GOVERNED_SUBTITLE = "From ontology and source evidence to a reviewed, queryable graph.";
  const SIMPLE_SUBTITLE =
    "Direct local KnowledgeBase: inline ontology, ingestion, incremental hybrid search, and reasoning.";

  const SUBPANES = {
    "simple-ontology": "simple-pane-ontology",
    "simple-ingest": "simple-pane-ingest",
    "simple-explore": "simple-pane-explore",
    "simple-cypher": "simple-pane-cypher",
  };

  if (simpleMap) {
    connectWorkflow(simpleMap, SIMPLE_WORKFLOW_EDGES, "simple-workflow-edges", "simple-workflow-tip");
  }

  async function fetchSimpleSource(id) {
    if (simpleSourceCache.has(id)) return simpleSourceCache.get(id);
    const doc = await api(`/simple/sources/${enc(id)}`);
    simpleSourceCache.set(id, doc);
    return doc;
  }

  function updateConsentVisibility() {
    const selected = $("simple-engine")?.value || "demo";
    const isLlm = selected.startsWith("llm:");
    const box = $("simple-llm-consent-row");
    if (box) box.hidden = !isLlm;
    const checkbox = $("simple-llm-consent");
    if (checkbox) {
      checkbox.required = isLlm;
      if (!isLlm) checkbox.checked = false;
    }
  }

  function applySuggestedQuery(presetQuery) {
    if (!presetQuery) return;
    $("simple-query").value = presetQuery.query ?? "";
    $("simple-filters").value = presetQuery.filters ?? "";
    $("simple-entity-types").value = presetQuery.entity_types ?? "";
    $("simple-reasoning").checked = Boolean(presetQuery.reasoning);
  }

  function renderOntologyVisual(ontology) {
    const box = $("simple-ontology-visual");
    box.replaceChildren();
    const entities = ontology?.entities || {};
    const relations = ontology?.relations || {};
    const entityNames = Object.keys(entities);
    const relationNames = Object.keys(relations);

    if (!entityNames.length && !relationNames.length) {
      box.append(
        el(
          "small",
          "Schema-less mode: documents, sections, and passages are stored without constraining domain classes or relations.",
        ),
      );
      return;
    }

    const palette = buildClassPalette({
      classes: entityNames.map((name) => ({id: name, name, definition: ""})),
    });

    const classRow = el("div", null, "simple-schema-row");
    classRow.append(el("span", "Entity classes", "viz-legend-title"));
    for (const name of entityNames) {
      const spec = entities[name] || {};
      const cls = palette.byId.get(name);
      const chip = el("span", null, "viz-chip");
      const dot = el("span", null, "viz-swatch-circle");
      if (cls?.color) dot.style.background = cls.color;
      chip.append(dot, el("strong", name));
      if (Array.isArray(spec.parents) && spec.parents.length) {
        chip.append(el("small", `⊑ ${spec.parents.join(", ")}`));
      }
      classRow.append(chip);
    }
    box.append(classRow);

    if (relationNames.length) {
      const relRow = el("div", null, "simple-schema-row");
      relRow.append(el("span", "Relations", "viz-legend-title"));
      const pairedInverses = new Set();
      for (const name of relationNames) {
        if (pairedInverses.has(name)) continue;
        const spec = relations[name] || {};
        const pill = el("span", null, "simple-rel-pill");
        const dom = spec.domain || "*";
        const rng = spec.range || "*";
        pill.append(document.createTextNode(`${dom} —[`));
        pill.append(el("strong", name));
        if (spec.inverse_of && relations[spec.inverse_of]) {
          pairedInverses.add(spec.inverse_of);
          pill.append(el("span", ` ↔ ${spec.inverse_of}`, "simple-rel-inverse"));
        }
        pill.append(document.createTextNode(`]→ ${rng}`));
        relRow.append(pill);
      }
      box.append(relRow);
    }
  }

  function updateWorkflowMapStatus(state) {
    const entities = Object.keys(state.ontology?.entities || {}).length;
    const relations = Object.keys(state.ontology?.relations || {}).length;
    const docs = (state.documents || []).length;
    const graph = state.graph || {entity_count: 0, relation_count: 0};
    const idx = state.index || {};

    $("simple-map-ontology").textContent =
      entities || relations ? `${entities} classes · ${relations} rels` : "Schema-less";
    $("simple-map-ingest").textContent = `${docs} ingested`;
    $("simple-map-explore").textContent = `${graph.entity_count} entities · ${graph.relation_count} rels`;
    if (!idx.rag_available) {
      $("simple-map-index").textContent = "Install --extra indexed";
    } else if (idx.ready) {
      $("simple-map-index").textContent = `Ready · commit ${idx.indexed_commit ?? "—"}`;
    } else if (idx.stale) {
      $("simple-map-index").textContent = `Stale (${idx.indexed_commit}→${idx.graph_commit})`;
    } else {
      $("simple-map-index").textContent = "Not synced";
    }
  }

  async function renderGraphViz() {
    const host = $("simple-graph-viz");
    host.replaceChildren();
    if (!simpleState) return;
    const graphData = await api("/simple/graph");
    const hasContent =
      (graphData.entities?.length ?? 0) > 0 || (graphData.structure?.nodes?.length ?? 0) > 0;
    if (!hasContent) {
      const empty = el("div", null, "simple-empty-viz");
      empty.append(
        el(
          "p",
          "No documents or proposed facts in the simplified KnowledgeBase yet. Load a sample note or run the Apollo + Hermes walkthrough in step 2.",
        ),
      );
      const goBtn = tip(
        el("button", "Go to 2 · Ingest →", "primary"),
        "Open step 2 to ingest sample notes or custom text into the local KnowledgeBase.",
      );
      goBtn.type = "button";
      goBtn.addEventListener("click", () => setSimplePane("simple-ingest"));
      empty.append(goBtn);
      host.append(empty);
      return;
    }
    host.append(
      mountGraphSourcesViz({
        graph: graphData,
        sources: graphData.sources || [],
        fetchSource: fetchSimpleSource,
      }),
    );
  }

  function renderIndexControls(state) {
    const graph = state.graph || {entity_count: 0, relation_count: 0};
    const idx = state.index || {};
    $("simple-entity-count").textContent = `${graph.entity_count} domain entities`;
    $("simple-relation-count").textContent = `${graph.relation_count} domain relations`;
    $("simple-doc-count").textContent = `${(state.documents || []).length} ingested`;

    const badge = $("simple-index-badge");
    if (!idx.rag_available) {
      badge.textContent = "Index: install --extra indexed";
    } else if (idx.ready) {
      badge.textContent = `Index: ready (commit ${idx.indexed_commit ?? "—"})`;
    } else if (idx.stale) {
      badge.textContent = `Index: stale (indexed ${idx.indexed_commit} vs graph ${idx.graph_commit})`;
    } else {
      badge.textContent = "Index: not synced yet";
      if ($("simple-sync-report")) $("simple-sync-report").textContent = "";
    }
    $("simple-sync-index").disabled = !idx.rag_available;

    const modeSelect = $("simple-retrieve-mode");
    const indexedReady = Boolean(idx.rag_available && idx.ready);
    for (const opt of modeSelect.options) {
      if (opt.value !== "graph") {
        opt.disabled = !indexedReady;
      }
    }
    if (!indexedReady && modeSelect.value !== "graph") {
      modeSelect.value = "graph";
    }
    const modeHint = $("simple-mode-hint");
    if (modeHint) {
      modeHint.hidden = indexedReady || !idx.rag_available;
    }
  }

  function renderQueryChips(state) {
    const row = $("simple-query-chips");
    row.replaceChildren();
    const presetObj = state.presets?.[state.preset];
    const queries = presetObj?.suggested_queries || [];
    if (!queries.length) return;
    row.append(el("span", "Quick queries", "viz-legend-title"));
    for (const q of queries) {
      const btn = tip(
        el("button", q.label, "simple-query-chip"),
        `Fill retrieval query "${q.query}"${q.filters ? ` with filters ${q.filters}` : ""}${q.entity_types ? ` and entity type ${q.entity_types}` : ""}.`,
      );
      btn.type = "button";
      btn.addEventListener("click", () => applySuggestedQuery(q));
      row.append(btn);
    }
  }

  function renderDocuments(state) {
    const docs = state.documents || [];
    const list = $("simple-docs-list");
    const replaceSelect = $("simple-replacing");
    const prevReplace = replaceSelect.value;
    replaceSelect.replaceChildren(new Option("New document (do not replace)", ""));
    list.replaceChildren();
    if (!docs.length) {
      list.append(el("p", "No documents ingested yet."));
      return;
    }
    for (const doc of [...docs].reverse()) {
      if (!doc.replaced_by && doc.source_kind !== "pdf") {
        replaceSelect.add(new Option(`${doc.key} · ${doc.revision_id.slice(0, 12)}…`, doc.revision_id));
      }
      const item = el("article", null, "card simple-doc-card");
      const title = `${doc.key} (${doc.source_kind})${doc.replaced_by ? " · superseded" : ""}`;
      item.append(el("h4", title));
      const metaTags = Object.entries(doc.metadata || {})
        .map(([k, v]) => `${k}=${v}`)
        .join(", ");
      item.append(
        el(
          "small",
          [
            `rev ${doc.revision_id.slice(0, 14)}…`,
            `${doc.chunks} passage(s)`,
            `extractor: ${doc.engine}`,
            metaTags && `metadata: ${metaTags}`,
          ]
            .filter(Boolean)
            .join(" · "),
        ),
      );
      if (doc.preview) item.append(el("p", doc.preview, "simple-doc-preview"));
      const actions = el("div", null, "simple-doc-actions");
      if (!doc.replaced_by && doc.source_kind !== "pdf") {
        const btn = tip(
          el("button", "Prepare replacement"),
          "Pre-fill the ingest form to atomically replace this exact document revision via kb.replace_text().",
        );
        btn.type = "button";
        btn.addEventListener("click", () => {
          $("simple-key").value = doc.key;
          $("simple-replacing").value = doc.revision_id;
          if (metaTags) $("simple-metadata").value = metaTags;
          $("simple-text").focus();
        });
        actions.append(btn);
      }
      const inspectBtn = tip(
        el("button", "Inspect in graph"),
        "Open step 3 to view this document's extracted entities, relations, and highlighted byte spans in the Graph + Sources visualizer.",
      );
      inspectBtn.type = "button";
      inspectBtn.addEventListener("click", () => setSimplePane("simple-explore"));
      actions.append(inspectBtn);
      item.append(actions);
      list.append(item);
    }
    if ([...replaceSelect.options].some((o) => o.value === prevReplace)) {
      replaceSelect.value = prevReplace;
    }
  }

  function renderSamples(state) {
    const sampleRoot = $("simple-samples");
    sampleRoot.replaceChildren();
    const samples = state.samples || [];
    const groups = [
      ["architecture", "Architecture"],
      ["research", "Research"],
    ];

    for (const [presetId, label] of groups) {
      const items = samples.filter((s) => s.preset === presetId);
      if (!items.length) continue;
      const row = el("div", null, "simple-sample-group");
      row.append(el("span", label, "simple-sample-group-label"));
      for (const sample of items) {
        const btn = tip(
          el("button", sample.title),
          `Fill the ingest form with "${sample.title}" (automatically activates the "${presetId}" ontology preset if needed).`,
        );
        btn.type = "button";
        btn.addEventListener("click", () => {
          run(async () => {
            let switchedNote = "";
            if (simpleState && simpleState.preset !== sample.preset && simpleState.presets?.[sample.preset]) {
              const targetPreset = simpleState.presets[sample.preset];
              await api("/simple/ontology", {ontology: targetPreset.ontology, preset: sample.preset});
              await loadSimpleState({renderViz: false});
              if (targetPreset.suggested_queries?.length) {
                applySuggestedQuery(targetPreset.suggested_queries[0]);
              }
              switchedNote = ` (switched active ontology to "${targetPreset.label}")`;
            }
            $("simple-key").value = sample.key;
            $("simple-media-type").value = sample.media_type;
            $("simple-metadata").value = Object.entries(sample.metadata || {})
              .map(([k, v]) => `${k}=${v}`)
              .join(", ");
            $("simple-text").value = sample.text;
            const activeMatch = (simpleState?.documents || []).find(
              (d) => d.key === sample.key && !d.replaced_by && d.source_kind !== "pdf",
            );
            $("simple-replacing").value =
              activeMatch && sample.replaces_key === sample.key ? activeMatch.revision_id : "";
            return `Loaded "${sample.title}" into the ingest editor${switchedNote}. Click Ingest now to write it.`;
          });
        });
        row.append(btn);
      }
      if (presetId === "architecture") {
        const demoBtn = tip(
          el("button", "Run Apollo + Hermes demo (3 notes)", "primary"),
          "Applies the Service architecture ontology, ingests Gateway auth, Billing service (Apollo), and Hermes telemetry notes, syncs the hybrid index when available, and opens the Graph + Sources explorer.",
        );
        demoBtn.type = "button";
        demoBtn.addEventListener("click", () => {
          run(async () => {
            const archPreset = simpleState?.presets?.architecture;
            if (archPreset && simpleState?.preset !== "architecture") {
              await api("/simple/ontology", {ontology: archPreset.ontology, preset: "architecture"});
            }
            const existingKeys = new Set(
              (simpleState?.documents || []).filter((d) => !d.replaced_by).map((d) => d.key),
            );
            const batchIds = ["gateway-auth", "billing-service", "hermes-telemetry"];
            let ingestedCount = 0;
            for (const sid of batchIds) {
              const s = (simpleState?.samples || []).find((x) => x.id === sid);
              if (!s || existingKeys.has(s.key)) continue;
              await api("/simple/ingest", {
                key: s.key,
                text: s.text,
                media_type: s.media_type,
                metadata: s.metadata,
                engine: "demo",
                context_mode: "none",
                consent: false,
              });
              ingestedCount += 1;
            }
            let syncMsg = "";
            if (simpleState?.index?.rag_available) {
              const synced = await api("/simple/sync-index", {});
              $("simple-sync-report").textContent =
                `Last sync (${synced.mode}): ${synced.embedded} embedded · ${synced.reused} reused · ${synced.total} rows`;
              syncMsg = ` and synced hybrid index (${synced.embedded} embedded, ${synced.reused} reused)`;
            }
            await loadSimpleState({renderViz: false});
            if (archPreset?.suggested_queries?.length) {
              applySuggestedQuery(archPreset.suggested_queries[0]);
            }
            await setSimplePane("simple-explore");
            return ingestedCount
              ? `Ingested ${ingestedCount} Apollo/Hermes service note(s)${syncMsg}. Explore the connected graph or try Gateway replacement note next.`
              : `Apollo/Hermes notes already ingested${syncMsg}. Opened Graph + Sources explorer.`;
          });
        });
        row.append(demoBtn);
      }
      sampleRoot.append(row);
    }
  }

  function renderSimpleState(state) {
    simpleState = state;
    $("simple-ontology-json").value = JSON.stringify(state.ontology, null, 2);
    const presetLabel = state.presets?.[state.preset]?.label || state.preset;
    const presetDesc = state.presets?.[state.preset]?.description || "";
    $("simple-ontology-status").textContent = [
      `Active: ${presetLabel} (${Object.keys(state.ontology.entities || {}).length} classes, ${Object.keys(state.ontology.relations || {}).length} relations)`,
      presetDesc,
    ]
      .filter(Boolean)
      .join(" — ");

    renderOntologyVisual(state.ontology);
    updateWorkflowMapStatus(state);

    // Presets
    const presetRow = $("simple-ontology-presets");
    presetRow.replaceChildren();
    for (const [id, preset] of Object.entries(state.presets || {})) {
      const btn = tip(
        el("button", preset.label),
        `Apply the "${preset.label}" ontology dictionary directly via Ontology.from_dict (${preset.description}).`,
      );
      btn.type = "button";
      if (state.preset === id) btn.classList.add("primary");
      btn.addEventListener("click", () =>
        run(async () => {
          await api("/simple/ontology", {ontology: preset.ontology, preset: id});
          await loadSimpleState({renderViz: activeSimplePane === "simple-explore"});
          if (preset.suggested_queries?.length) {
            applySuggestedQuery(preset.suggested_queries[0]);
          }
          return `Applied "${preset.label}" ontology directly (no release publication required).`;
        }),
      );
      presetRow.append(btn);
    }

    renderSamples(state);

    // Engines
    const engineSelect = $("simple-engine");
    const prevEngine = engineSelect.value;
    engineSelect.replaceChildren();
    for (const choice of state.engines || []) {
      engineSelect.add(new Option(choice.label, choice.id));
    }
    if ([...engineSelect.options].some((o) => o.value === prevEngine)) {
      engineSelect.value = prevEngine;
    }
    updateConsentVisibility();

    // Cypher quick buttons
    const cypherRow = $("simple-cypher-presets");
    cypherRow.replaceChildren();
    for (const preset of state.cypher_presets || []) {
      const btn = tip(
        el("button", preset.label),
        `Load Cypher query preset "${preset.label}" into the editor below.`,
      );
      btn.type = "button";
      btn.addEventListener("click", () => {
        $("simple-cypher-query").value = preset.query;
      });
      cypherRow.append(btn);
    }
    if (!$("simple-cypher-query").value && state.cypher_presets?.length) {
      $("simple-cypher-query").value = state.cypher_presets[0].query;
    }
    if (!$("simple-docling-url").value && state.default_docling_url) {
      $("simple-docling-url").value = state.default_docling_url;
    }

    renderDocuments(state);
    renderIndexControls(state);
    renderQueryChips(state);
  }

  async function loadSimpleState({renderViz = true} = {}) {
    const data = await api("/simple/state");
    renderSimpleState(data);
    loadedOnce = true;
    if (renderViz && activeSimplePane === "simple-explore") {
      await renderGraphViz();
    }
    return data;
  }

  async function setSimplePane(paneId) {
    if (paneId === "simple-models") {
      cameFromSimpleToModels = true;
      if (modelsReturnBar) modelsReturnBar.hidden = false;
      setMode("governed", {keepReturnBar: true});
      openModels();
      modelsReturnBar?.scrollIntoView({behavior: "smooth", block: "nearest"});
      return;
    }
    let highlightSync = false;
    if (paneId === "simple-index") {
      paneId = "simple-explore";
      highlightSync = true;
    }
    if (!SUBPANES[paneId]) return;
    activeSimplePane = paneId;
    for (const btn of mapButtons) {
      const target = btn.dataset.simplePane;
      if (target === paneId) {
        btn.setAttribute("aria-current", "step");
      } else {
        btn.removeAttribute("aria-current");
      }
    }
    for (const [key, domId] of Object.entries(SUBPANES)) {
      const elPane = $(domId);
      if (elPane) elPane.hidden = key !== paneId;
    }
    if (paneId === "simple-explore") {
      await renderGraphViz();
      if (highlightSync) {
        const strip = $("simple-index-strip");
        if (strip) {
          strip.classList.add("simple-sync-highlight");
          strip.scrollIntoView({behavior: "smooth", block: "nearest"});
          setTimeout(() => strip.classList.remove("simple-sync-highlight"), 1400);
        }
      }
    }
  }

  function setMode(mode, {keepReturnBar = false} = {}) {
    currentMode = mode;
    for (const btn of modeButtons) {
      btn.setAttribute("aria-selected", btn.dataset.mode === mode ? "true" : "false");
    }
    const isSimple = mode === "simple";
    if (governedNav) governedNav.hidden = isSimple;
    if (simpleNav) simpleNav.hidden = !isSimple;
    if (governedReleaseLabel) governedReleaseLabel.hidden = isSimple;
    if (governedFullReset) governedFullReset.hidden = isSimple;
    if (headerSubtitle) {
      headerSubtitle.textContent = isSimple ? SIMPLE_SUBTITLE : GOVERNED_SUBTITLE;
    }
    if (!keepReturnBar) {
      cameFromSimpleToModels = false;
      if (modelsReturnBar) modelsReturnBar.hidden = true;
    }
    for (const pane of document.querySelectorAll("main > section.pane")) {
      if (pane.id === "simple-workspace") {
        pane.hidden = !isSimple;
      } else if (isSimple) {
        pane.hidden = true;
      }
    }
    if (!isSimple) {
      const currentTab =
        document.querySelector("nav.workflow:not(#simple-workflow-nav) [data-pane][aria-current]") ||
        document.querySelector('[data-pane="ontology"]');
      const activeId = currentTab?.dataset?.pane || "ontology";
      for (const pane of document.querySelectorAll("main > section.pane")) {
        if (pane.id !== "simple-workspace") pane.hidden = pane.id !== activeId;
      }
    } else if (!loadedOnce) {
      run(async () => {
        await loadSimpleState({renderViz: false});
        await setSimplePane(activeSimplePane);
        return "Simplified KnowledgeBase ready — no release publication or review steps required.";
      });
    } else {
      run(async () => {
        await loadSimpleState({renderViz: true});
        return "Simplified KnowledgeBase refreshed.";
      });
    }
  }

  for (const btn of modeButtons) {
    btn.addEventListener("click", () => setMode(btn.dataset.mode));
  }

  for (const btn of mapButtons) {
    btn.addEventListener("click", () => {
      if (btn.dataset.simplePane === "simple-models") {
        setSimplePane("simple-models");
        return;
      }
      run(async () => {
        await setSimplePane(btn.dataset.simplePane);
        return null;
      });
    });
  }

  $("simple-open-models")?.addEventListener("click", () => setSimplePane("simple-models"));
  $("models-back-simple")?.addEventListener("click", () => {
    if (cameFromSimpleToModels) {
      setMode("simple");
    }
  });
  $("simple-goto-ingest")?.addEventListener("click", () => setSimplePane("simple-ingest"));
  $("simple-goto-explore")?.addEventListener("click", () => {
    run(async () => {
      await setSimplePane("simple-explore");
      return null;
    });
  });

  $("simple-engine")?.addEventListener("change", updateConsentVisibility);

  $("simple-ontology-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    run(async () => {
      const parsed = JSON.parse($("simple-ontology-json").value || "{}");
      const res = await api("/simple/ontology", {ontology: parsed, preset: "custom"});
      await loadSimpleState({renderViz: false});
      return `Ontology applied directly (${res.entity_types.length} classes, ${res.relation_types.length} relations).`;
    });
  });

  $("simple-text-file")?.addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const text = await file.text();
    $("simple-key").value = file.name.replace(/\.[^.]+$/, "") || file.name;
    $("simple-media-type").value = file.name.endsWith(".md") ? "text/markdown" : "text/plain";
    $("simple-text").value = text;
  });

  function showIngestFeedback(message) {
    const box = $("simple-ingest-feedback");
    if (!box) return;
    box.replaceChildren(el("span", message));
    const btn = tip(
      el("button", "Open 3 · Graph & retrieve →", "primary"),
      "Inspect the newly ingested entities, relations, and byte-span highlights in the interactive Graph + Sources visualizer.",
    );
    btn.type = "button";
    btn.addEventListener("click", () => {
      run(async () => {
        await setSimplePane("simple-explore");
        return null;
      });
    });
    box.append(btn);
    box.hidden = false;
  }

  $("simple-ingest-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    run(async () => {
      const replacing = $("simple-replacing").value || null;
      const payload = {
        key: $("simple-key").value.trim(),
        text: $("simple-text").value,
        media_type: $("simple-media-type").value,
        metadata: parseMetadataInput($("simple-metadata").value),
        engine: $("simple-engine").value,
        context_mode: $("simple-context-mode").value,
        consent: Boolean($("simple-llm-consent")?.checked),
      };
      let res;
      if (replacing) {
        res = await api("/simple/replace", {...payload, replacing});
      } else {
        res = await api("/simple/ingest", payload);
      }
      simpleSourceCache.delete(res.document.revision_id);
      await loadSimpleState({renderViz: false});
      const msg = replacing
        ? `Replaced "${payload.key}" with revision ${res.document.revision_id.slice(0, 12)}… (${res.graph.entity_count} domain entities, ${res.graph.relation_count} domain relations).`
        : `Ingested "${payload.key}" (${res.document.chunks} passage(s), ${res.graph.entity_count} domain entities, ${res.graph.relation_count} domain relations).`;
      showIngestFeedback(msg);
      return msg;
    });
  });

  $("simple-docling-check")?.addEventListener("click", () => {
    run(async () => {
      const url = $("simple-docling-url").value.trim();
      const res = await api("/simple/docling-check", {docling_url: url});
      $("simple-docling-status").textContent = res.available
        ? `Connected to docling-serve at ${res.url}`
        : `Not reachable at ${res.url} — run: docker run -p 5001:5001 ghcr.io/docling-project/docling-serve-cpu`;
      return res.available ? "docling-serve is healthy." : "docling-serve is not reachable.";
    });
  });

  $("simple-pdf-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    run(async () => {
      const file = $("simple-pdf-file").files?.[0];
      if (!file) throw new Error("Choose a local PDF file first.");
      const form = new FormData();
      form.append("file", file, file.name);
      form.append("key", $("simple-pdf-key").value.trim() || file.name);
      const parsedMeta = parseMetadataInput($("simple-metadata").value);
      if (parsedMeta) form.append("metadata", JSON.stringify(parsedMeta));
      form.append("docling_url", $("simple-docling-url").value.trim());
      form.append("engine", $("simple-engine").value);
      form.append("context_mode", $("simple-context-mode").value);
      form.append("consent", String(Boolean($("simple-llm-consent")?.checked)));
      const resp = await fetch("/api/simple/ingest-pdf", {
        method: "POST",
        body: form,
      });
      const res = await resp.json().catch(() => ({detail: resp.statusText}));
      if (!resp.ok) {
        throw new Error(res.detail || `PDF upload failed (${resp.status})`);
      }
      await loadSimpleState({renderViz: false});
      const reuseNote = res.conversion_reused ? ", conversion reused" : "";
      const msg = `Converted & ingested PDF "${file.name}" (${res.batches} batch(es), ${res.entities} entities, ${res.passages} passages${reuseNote}).`;
      showIngestFeedback(msg);
      return msg;
    });
  });

  $("simple-sync-index")?.addEventListener("click", () => {
    run(async () => {
      const res = await api("/simple/sync-index", {});
      $("simple-sync-report").textContent =
        `Last sync (${res.mode}): ${res.embedded} embedded · ${res.reused} reused · ${res.total} rows`;
      await loadSimpleState({renderViz: false});
      return `Index synced (${res.mode}): ${res.embedded} embedded, ${res.reused} reused, ${res.total} indexed rows.`;
    });
  });

  function renderCitationsForIds(citationIds, citationById, revToKey) {
    const out = [];
    for (const cid of citationIds || []) {
      const cite = citationById.get(cid);
      if (!cite) continue;
      const box = el("div");
      if (cite.quote) box.append(el("blockquote", cite.quote));
      const parts = [];
      if (cite.span?.revision_id) {
        const docKey = revToKey.get(cite.span.revision_id);
        parts.push(docKey ? `doc: ${docKey}` : `rev ${cite.span.revision_id.slice(0, 14)}…`);
        if (cite.span.start != null && cite.span.end != null) {
          parts.push(`UTF-8 bytes ${cite.span.start}–${cite.span.end}`);
        }
      } else if (cite.locator) {
        parts.push(cite.locator);
      } else {
        parts.push(cid.slice(0, 28));
      }
      if (cite.text_origin) parts.push(cite.text_origin);
      box.append(el("small", parts.filter(Boolean).join(" · ")));
      out.push(box);
    }
    return out;
  }

  function renderRetrieveResult(res) {
    const out = $("simple-retrieve-view");
    out.replaceChildren();
    const ctx = res.context || {};
    const diag = ctx.diagnostics || {};
    const citations = ctx.citations || [];
    const citationById = new Map(citations.map((c) => [c.evidence_id, c]));
    const revToKey = new Map((simpleState?.documents || []).map((d) => [d.revision_id, d.key]));

    const inferences = ctx.inferences || [];
    const relations = ctx.relations || [];
    const entities = ctx.entities || [];
    const passages = ctx.passages || [];
    const nameById = new Map(
      entities.map((e) => [e.id, e.name || e.properties?.key || e.properties?.title || e.id]),
    );

    const wrapper = el("article", null, "card search-card");
    const header = el("div", null, "search-header");
    header.append(
      el("h4", `Retrieval · ${ctx.mode ?? "graph"} · ${ctx.status ?? "complete"}`),
      el("small", `~${diag.estimated_tokens ?? 0} tokens · ${citations.length} citation(s)`),
    );

    // Deduplicate identical passage texts (Document Chunk + Note Chunk).
    const dedupedPassages = [];
    const seenPassages = new Set();
    for (const p of passages) {
      const text = (p.text || "").trim();
      const docKey = p.locator || p.metadata?.key || revToKey.get(p.metadata?.revision_id) || "";
      const key = text;
      if (seenPassages.has(key)) continue;
      seenPassages.add(key);
      dedupedPassages.push({passage: p, docKey, text});
    }

    const stats = el(
      "p",
      `${inferences.length} inferred · ${relations.length} relations · ${entities.length} entities · ${dedupedPassages.length} passage(s)`,
      "search-meta-line",
    );
    wrapper.append(header, stats);

    // Build structured items in priority order: inferred -> relations -> entities -> passages.
    const items = [];
    for (const inf of inferences) {
      const src = nameById.get(inf.source_id) || inf.source_id;
      const tgt = nameById.get(inf.target_id) || inf.target_id;
      items.push({
        kind: "derived",
        kindLabel: "Inferred",
        title: `${src} —[${inf.predicate}]→ ${tgt}`,
        hop: inf.derivation ? `inferred: ${inf.derivation}` : "Inferred",
        subtitle: inf.why || "Bounded ontology inference",
        citationIds: inf.citation_ids || [],
        quote: null,
      });
    }
    const orderedRelations = [
      ...relations.filter((r) => r.predicate !== "MENTIONS"),
      ...relations.filter((r) => r.predicate === "MENTIONS"),
    ];
    for (const rel of orderedRelations) {
      const src = nameById.get(rel.source_id) || rel.source_id;
      const tgt = nameById.get(rel.target_id) || rel.target_id;
      items.push({
        kind: "relation",
        kindLabel: rel.predicate === "MENTIONS" ? "Mentions" : "Relation",
        title: `${src} —[${rel.predicate}]→ ${tgt}`,
        hop: rel.hop != null ? `${rel.hop}-hop` : (rel.status || "proposed"),
        subtitle: [rel.status, rel.why].filter(Boolean).join(" · "),
        citationIds: rel.citation_ids || [],
        quote: null,
      });
    }
    for (const ent of entities) {
      const labelTxt = (ent.labels || []).join(":");
      items.push({
        kind: "entity",
        kindLabel: "Entity",
        title: `${ent.name || ent.id}${labelTxt ? ` (${labelTxt})` : ""}`,
        hop: ent.why?.includes("seed") ? "Direct" : (ent.status || "proposed"),
        subtitle: [labelTxt, ent.status, ent.why].filter(Boolean).join(" · "),
        citationIds: ent.citation_ids || [],
        quote: null,
      });
    }
    for (const {passage: p, docKey, text} of dedupedPassages) {
      items.push({
        kind: "chunk",
        kindLabel: "Passage",
        title: docKey ? `${docKey} · ${text.slice(0, 90)}` : text.slice(0, 100),
        hop: p.status || "proposed",
        subtitle: [docKey && `document: ${docKey}`, p.why].filter(Boolean).join(" · "),
        citationIds: p.citation_ids || [],
        quote: text,
      });
    }

    if (items.length) {
      const counts = {all: items.length, derived: 0, relation: 0, entity: 0, chunk: 0};
      for (const item of items) counts[item.kind] = (counts[item.kind] ?? 0) + 1;

      const filters = el("div", null, "search-filters");
      const listBox = el("div", null, "search-results-list");
      listBox.setAttribute("role", "region");
      listBox.setAttribute("aria-label", "Retrieved context items");

      const rows = items.map((item, idx) => {
        const row = el("details", null, "search-item");
        row.dataset.kind = item.kind;
        if (item.kind === "derived") row.open = true;
        const summary = el("summary", null, "search-item-summary");
        summary.append(
          el("span", `#${idx + 1}`, "search-rank"),
          el("span", item.kindLabel, `search-kind search-kind-${item.kind}`),
          el("span", item.title, "search-title"),
          el("span", item.hop, "search-hop"),
        );
        const body = el("div", null, "search-item-body");
        if (item.subtitle) {
          const meta = el("div", null, "search-item-meta");
          meta.append(el("span", item.subtitle));
          body.append(meta);
        }
        if (item.quote) body.append(el("blockquote", item.quote));
        const citeNodes = renderCitationsForIds(item.citationIds, citationById, revToKey);
        if (citeNodes.length) {
          body.append(...citeNodes);
        } else if (!item.quote) {
          body.append(el("small", "No separate span citation attached."));
        }
        row.append(summary, body);
        return row;
      });
      listBox.append(...rows);

      const filterDefs = [
        ["all", "All"],
        ["derived", "Inferred"],
        ["relation", "Relations"],
        ["entity", "Entities"],
        ["chunk", "Passages"],
      ];
      for (const [key, label] of filterDefs) {
        if (key !== "all" && !counts[key]) continue;
        const btn = tip(
          el("button", `${label} (${counts[key]})`, "search-filter-btn"),
          key === "all"
            ? "Show all retrieved inferences, relations, entities, and passages."
            : `Filter retrieved context to only ${label.toLowerCase()}.`,
        );
        btn.type = "button";
        btn.setAttribute("aria-pressed", key === "all" ? "true" : "false");
        btn.addEventListener("click", () => {
          for (const sibling of filters.querySelectorAll("button")) {
            sibling.setAttribute("aria-pressed", sibling === btn ? "true" : "false");
          }
          for (const r of rows) r.hidden = key !== "all" && r.dataset.kind !== key;
        });
        filters.append(btn);
      }
      wrapper.append(filters, listBox);
    } else {
      wrapper.append(
        el("p", "No matching entities, relations, or passages found for this query and filter set.", "search-empty"),
      );
    }

    const footer = el("div", null, "search-footer-details");
    const mdDetails = el("details");
    mdDetails.append(el("summary", "LLM prompt Markdown (answer.to_markdown())"));
    const copyBtn = tip(
      el("button", "Copy Markdown"),
      "Copy the formatted RetrievalContext Markdown prompt block to your clipboard.",
    );
    copyBtn.type = "button";
    copyBtn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(res.markdown || "");
        copyBtn.textContent = "Copied!";
        setTimeout(() => {
          copyBtn.textContent = "Copy Markdown";
        }, 1200);
      } catch {
        copyBtn.textContent = "Copy failed";
      }
    });
    mdDetails.append(copyBtn, el("pre", res.markdown || "(empty context)"));

    const rawDetails = el("details");
    rawDetails.append(
      el("summary", "Structured RetrievalContext JSON"),
      el("pre", JSON.stringify(ctx, null, 2)),
    );
    footer.append(mdDetails, rawDetails);
    wrapper.append(footer);
    out.append(wrapper);
  }

  $("simple-retrieve-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    run(async () => {
      const entityTypesRaw = $("simple-entity-types").value.trim();
      const entityTypes = entityTypesRaw
        ? entityTypesRaw
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean)
        : null;
      const res = await api("/simple/retrieve", {
        query: $("simple-query").value.trim(),
        mode: $("simple-retrieve-mode").value,
        filters: parseMetadataInput($("simple-filters").value),
        entity_types: entityTypes,
        reasoning: $("simple-reasoning").checked,
        max_tokens: Number($("simple-max-tokens").value || 1200),
      });
      renderRetrieveResult(res);
      const ctx = res.context || {};
      return `Retrieved ${(ctx.passages || []).length} passage(s), ${(ctx.entities || []).length} entity(ies), ${(ctx.inferences || []).length} inferred fact(s).`;
    });
  });

  function renderCypherResult(res) {
    const out = $("simple-cypher-view");
    out.replaceChildren();
    const box = el("article", null, "card");
    box.append(el("h4", `Cypher result (${res.count} row(s))`));
    if (!res.rows.length) {
      box.append(el("p", "No rows returned."));
    } else {
      const cols =
        res.columns && res.columns.length ? res.columns : Object.keys(res.rows[0] || {});
      const wrap = el("div", null, "simple-table-wrap");
      const table = el("table", null, "simple-table");
      const thead = document.createElement("thead");
      const headRow = document.createElement("tr");
      for (const col of cols) headRow.append(el("th", col));
      thead.append(headRow);
      table.append(thead);

      const tbody = document.createElement("tbody");
      for (const row of res.rows) {
        const tr = document.createElement("tr");
        for (const col of cols) {
          const td = document.createElement("td");
          td.append(formatCellValue(row[col]));
          tr.append(td);
        }
        tbody.append(tr);
      }
      table.append(tbody);
      wrap.append(table);
      box.append(wrap);

      const rawDetails = el("details");
      rawDetails.append(
        el("summary", "Raw JSON rows"),
        el("pre", JSON.stringify(res.rows, null, 2)),
      );
      box.append(rawDetails);
    }
    out.append(box);
  }

  $("simple-cypher-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    run(async () => {
      const res = await api("/simple/cypher", {query: $("simple-cypher-query").value.trim()});
      renderCypherResult(res);
      return `Cypher query returned ${res.count} row(s).`;
    });
  });

  $("simple-reset")?.addEventListener("click", () => {
    const ok = window.confirm(
      "Reset simplified KB: delete all locally ingested documents, proposed facts, and LanceDB index files in simple_kb?\n\nThe Full governed workspace and configured LLM providers will be kept.",
    );
    if (!ok) return;
    run(async () => {
      await api("/simple/reset", {});
      simpleSourceCache.clear();
      $("simple-retrieve-view").replaceChildren();
      $("simple-cypher-view").replaceChildren();
      $("simple-sync-report").textContent = "";
      const fb = $("simple-ingest-feedback");
      if (fb) fb.hidden = true;
      await loadSimpleState({renderViz: true});
      return "Simplified KnowledgeBase cleared (governed workspace untouched).";
    });
  });

  return {
    refreshIfActive: async () => {
      if (currentMode === "simple" || loadedOnce) {
        await loadSimpleState({renderViz: activeSimplePane === "simple-explore"});
      }
    },
    clearViews: () => {
      simpleSourceCache.clear();
      $("simple-retrieve-view")?.replaceChildren();
      $("simple-cypher-view")?.replaceChildren();
      $("simple-graph-viz")?.replaceChildren();
      if ($("simple-sync-report")) $("simple-sync-report").textContent = "";
    },
  };
}
