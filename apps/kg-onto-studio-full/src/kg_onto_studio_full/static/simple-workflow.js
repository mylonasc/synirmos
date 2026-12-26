// Simplified local workflow tab backed directly by synirmos.KnowledgeBase,
// Ontology, Pipeline, and RetrievalContext — no publication or review ceremony.

const $ = (id) => document.getElementById(id);

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function parseMetadataInput(raw) {
  const trimmed = (raw || "").trim();
  if (!trimmed) return null;
  if (trimmed.startsWith("{")) {
    const parsed = JSON.parse(trimmed);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new Error("Metadata JSON must be an object, e.g. {\"project\": \"Apollo\"}");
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

function arrayBufferToBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

export function initSimpleWorkflow({api, run, openModels}) {
  let simpleState = null;
  let currentMode = "governed";
  let loadedOnce = false;

  const governedNav = document.querySelector("nav.workflow");
  const governedReleaseLabel = $("release")?.closest("label");
  const simplePane = $("simple-workspace");
  const modeButtons = [...document.querySelectorAll(".mode-tab[data-mode]")];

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

  function renderGraphAndIndex(state) {
    const graph = state.graph || {entity_count: 0, relation_count: 0, entities: [], relations: []};
    const idx = state.index || {};
    $("simple-entity-count").textContent = `${graph.entity_count} entities`;
    $("simple-relation-count").textContent = `${graph.relation_count} relations`;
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

    const preview = $("simple-graph-preview");
    preview.replaceChildren();
    if (!graph.entities.length && !graph.relations.length) {
      preview.append(el("p", "No facts in the simplified KnowledgeBase yet. Click a sample note above and press Ingest now."));
      return;
    }
    const relList = el("details");
    relList.open = graph.relations.length > 0;
    relList.append(
      el("summary", `Graph preview (${graph.entities.length} nodes · ${graph.relations.length} edges shown)`),
    );
    if (graph.relations.length) {
      const pre = el(
        "pre",
        graph.relations.map((r) => `${r.source ?? "?"}  -[${r.predicate}]->  ${r.target ?? "?"}`).join("\n"),
      );
      relList.append(pre);
    } else {
      relList.append(
        el(
          "pre",
          graph.entities.map((e) => `${(e.labels || []).join(":")} · ${e.name ?? e.id}`).join("\n"),
        ),
      );
    }
    preview.append(relList);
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
      const metaTags = Object.entries(doc.metadata || {}).map(([k, v]) => `${k}=${v}`).join(", ");
      item.append(
        el(
          "small",
          [
            `rev ${doc.revision_id.slice(0, 14)}…`,
            `${doc.chunks} passage(s)`,
            `extractor: ${doc.engine}`,
            metaTags && `metadata: ${metaTags}`,
          ].filter(Boolean).join(" · "),
        ),
      );
      if (doc.preview) item.append(el("p", doc.preview, "simple-doc-preview"));
      if (!doc.replaced_by && doc.source_kind !== "pdf") {
        const btn = el("button", "Prepare replacement");
        btn.type = "button";
        btn.addEventListener("click", () => {
          $("simple-key").value = doc.key;
          $("simple-replacing").value = doc.revision_id;
          if (metaTags) $("simple-metadata").value = metaTags;
          $("simple-text").focus();
        });
        item.append(btn);
      }
      list.append(item);
    }
    if ([...replaceSelect.options].some((o) => o.value === prevReplace)) {
      replaceSelect.value = prevReplace;
    }
  }

  function renderSimpleState(state) {
    simpleState = state;
    $("simple-ontology-json").value = JSON.stringify(state.ontology, null, 2);
    $("simple-ontology-status").textContent = `Active preset: ${state.preset} (${Object.keys(state.ontology.entities || {}).length} classes, ${Object.keys(state.ontology.relations || {}).length} relations)`;

    // Presets
    const presetRow = $("simple-ontology-presets");
    presetRow.replaceChildren();
    for (const [id, preset] of Object.entries(state.presets || {})) {
      const btn = el("button", preset.label);
      btn.type = "button";
      if (state.preset === id) btn.classList.add("primary");
      btn.addEventListener("click", () => run(async () => {
        await api("/simple/ontology", {ontology: preset.ontology, preset: id});
        await loadSimpleState();
        return `Applied "${preset.label}" ontology directly (no release publication required).`;
      }));
      presetRow.append(btn);
    }

    // Sample notes
    const sampleRow = $("simple-samples");
    sampleRow.replaceChildren();
    for (const sample of state.samples || []) {
      const btn = el("button", sample.title);
      btn.type = "button";
      btn.addEventListener("click", () => {
        $("simple-key").value = sample.key;
        $("simple-media-type").value = sample.media_type;
        $("simple-metadata").value = Object.entries(sample.metadata || {})
          .map(([k, v]) => `${k}=${v}`)
          .join(", ");
        $("simple-text").value = sample.text;
        // If replacing an active doc with the same key, pre-select it for convenience.
        const activeMatch = (simpleState?.documents || []).find(
          (d) => d.key === sample.key && !d.replaced_by && d.source_kind !== "pdf",
        );
        $("simple-replacing").value = activeMatch && sample.id === "gateway-vault" ? activeMatch.revision_id : "";
      });
      sampleRow.append(btn);
    }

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
      const btn = el("button", preset.label);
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
    renderGraphAndIndex(state);
  }

  async function loadSimpleState() {
    const data = await api("/simple/state");
    renderSimpleState(data);
    loadedOnce = true;
    return data;
  }

  function setMode(mode) {
    currentMode = mode;
    for (const btn of modeButtons) {
      btn.setAttribute("aria-selected", btn.dataset.mode === mode ? "true" : "false");
    }
    const isSimple = mode === "simple";
    if (governedNav) governedNav.hidden = isSimple;
    if (governedReleaseLabel) governedReleaseLabel.hidden = isSimple;
    for (const pane of document.querySelectorAll("main > section.pane")) {
      if (pane.id === "simple-workspace") {
        pane.hidden = !isSimple;
      } else if (isSimple) {
        pane.hidden = true;
      }
    }
    if (!isSimple) {
      const currentTab = document.querySelector("[data-pane][aria-current]") || document.querySelector('[data-pane="ontology"]');
      const activeId = currentTab?.dataset?.pane || "ontology";
      for (const pane of document.querySelectorAll("main > section.pane")) {
        if (pane.id !== "simple-workspace") pane.hidden = pane.id !== activeId;
      }
    } else if (!loadedOnce) {
      run(async () => {
        await loadSimpleState();
        return "Simplified KnowledgeBase ready — no release publication or review steps required.";
      });
    } else {
      run(async () => {
        await loadSimpleState();
        return "Simplified KnowledgeBase refreshed.";
      });
    }
  }

  for (const btn of modeButtons) {
    btn.addEventListener("click", () => setMode(btn.dataset.mode));
  }

  $("simple-open-models")?.addEventListener("click", () => {
    setMode("governed");
    openModels();
  });

  $("simple-engine")?.addEventListener("change", updateConsentVisibility);

  $("simple-ontology-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    run(async () => {
      const parsed = JSON.parse($("simple-ontology-json").value || "{}");
      const res = await api("/simple/ontology", {ontology: parsed, preset: "custom"});
      await loadSimpleState();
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
      await loadSimpleState();
      return replacing
        ? `Replaced "${payload.key}" with revision ${res.document.revision_id.slice(0, 12)}… (${res.graph.entity_count} entities, ${res.graph.relation_count} relations).`
        : `Ingested "${payload.key}" (${res.document.chunks} passage(s), ${res.graph.entity_count} entities, ${res.graph.relation_count} relations).`;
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
      const buffer = await file.arrayBuffer();
      const res = await api("/simple/ingest-pdf", {
        filename: file.name,
        content_base64: arrayBufferToBase64(buffer),
        key: $("simple-pdf-key").value.trim() || file.name,
        metadata: parseMetadataInput($("simple-metadata").value),
        docling_url: $("simple-docling-url").value.trim(),
        engine: $("simple-engine").value,
        context_mode: $("simple-context-mode").value,
        consent: Boolean($("simple-llm-consent")?.checked),
      });
      await loadSimpleState();
      return `Converted & ingested PDF "${file.name}" (${res.entities} entities, ${res.passages} passages).`;
    });
  });

  $("simple-sync-index")?.addEventListener("click", () => {
    run(async () => {
      const res = await api("/simple/sync-index", {});
      await loadSimpleState();
      return `Index synced (${res.mode}): ${res.embedded} embedded, ${res.reused} reused, ${res.total} indexed rows.`;
    });
  });

  $("simple-retrieve-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    run(async () => {
      const entityTypesRaw = $("simple-entity-types").value.trim();
      const entityTypes = entityTypesRaw
        ? entityTypesRaw.split(",").map((s) => s.trim()).filter(Boolean)
        : null;
      const res = await api("/simple/retrieve", {
        query: $("simple-query").value.trim(),
        mode: $("simple-retrieve-mode").value,
        filters: parseMetadataInput($("simple-filters").value),
        entity_types: entityTypes,
        reasoning: $("simple-reasoning").checked,
        max_tokens: Number($("simple-max-tokens").value || 1200),
      });
      const out = $("simple-retrieve-view");
      out.replaceChildren();
      const ctx = res.context || {};
      const diag = ctx.diagnostics || {};
      const header = el("article", null, "card");
      header.append(
        el(
          "h4",
          `Retrieval (${ctx.mode} · ${ctx.status}) — ${(ctx.entities || []).length} entities, ${(ctx.relations || []).length} relations, ${(ctx.inferences || []).length} inferred, ${(ctx.passages || []).length} passages`,
        ),
        el("small", `~${diag.estimated_tokens ?? 0} tokens · ${(ctx.citations || []).length} citation(s)`),
        el("pre", res.markdown || "(empty context)"),
      );
      const rawDetails = el("details");
      rawDetails.append(el("summary", "Structured RetrievalContext JSON"), el("pre", JSON.stringify(ctx, null, 2)));
      header.append(rawDetails);
      out.append(header);
      return `Retrieved ${(ctx.passages || []).length} passage(s), ${(ctx.entities || []).length} entity(ies), ${(ctx.inferences || []).length} inferred fact(s).`;
    });
  });

  $("simple-cypher-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    run(async () => {
      const res = await api("/simple/cypher", {query: $("simple-cypher-query").value.trim()});
      const out = $("simple-cypher-view");
      out.replaceChildren();
      const box = el("article", null, "card");
      box.append(el("h4", `Cypher result (${res.count} row(s))`));
      if (!res.rows.length) {
        box.append(el("p", "No rows returned."));
      } else {
        box.append(el("pre", JSON.stringify(res.rows, null, 2)));
      }
      out.append(box);
      return `Cypher query returned ${res.count} row(s).`;
    });
  });

  $("simple-reset")?.addEventListener("click", () => {
    run(async () => {
      await api("/simple/reset", {});
      $("simple-retrieve-view").replaceChildren();
      $("simple-cypher-view").replaceChildren();
      await loadSimpleState();
      return "Simplified KnowledgeBase cleared (governed workspace untouched).";
    });
  });

  return {
    refreshIfActive: async () => {
      if (currentMode === "simple" || loadedOnce) {
        await loadSimpleState();
      }
    },
    clearViews: () => {
      $("simple-retrieve-view")?.replaceChildren();
      $("simple-cypher-view")?.replaceChildren();
    },
  };
}
