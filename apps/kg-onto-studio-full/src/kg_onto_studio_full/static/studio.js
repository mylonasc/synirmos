import {turtleEditor} from "./turtle-editor.js";
import {connectWorkflow} from "./workflow-map.js?v=5";

const $ = (id) => document.getElementById(id);
const draftInput = $("turtle-draft");
const setTurtle = turtleEditor(draftInput, $("turtle-highlight"));
connectWorkflow($("workflow-map"));
const enc = encodeURIComponent;
let state;
let active = "ontology";
let busy = false;
let originalSourceText = null;

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function card(title, ...children) {
  const node = el("article", null, "card");
  node.append(el("h3", title), ...children);
  return node;
}

function details(title, data) {
  const node = el("details");
  node.append(el("summary", title), el("pre", JSON.stringify(data, null, 2)));
  return node;
}

function options(id, items, first, preferred) {
  const control = $(id);
  const wanted = preferred ?? control.value;
  control.replaceChildren();
  if (first != null) control.add(new Option(first, ""));
  for (const [value, label] of items) control.add(new Option(label, value));
  if ([...control.options].some((item) => item.value === wanted)) control.value = wanted;
}

async function api(path, body) {
  const response = await fetch(`/api${path}`, body === undefined ? {} : {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) {
    const message = Array.isArray(data.detail)
      ? data.detail.map((entry) => `${entry.loc.join(" · ")}: ${entry.msg}`).join("; ")
      : data.detail;
    throw new Error(message || `Request failed (${response.status})`);
  }
  return data;
}

function notice(text, error = false) {
  $("notice").textContent = text;
  $("notice").classList.toggle("error", error);
}

async function run(fn) {
  if (busy) return;
  busy = true;
  $("notice").setAttribute("aria-busy", "true");
  notice("Working…");
  try {
    notice(await fn() || "Ready.");
  } catch (error) {
    notice(error.message, true);
  } finally {
    busy = false;
    $("notice").removeAttribute("aria-busy");
  }
}

function action(id, event, fn) {
  $(id).addEventListener(event, (e) => {
    e.preventDefault();
    run(() => fn(e));
  });
}

function formData(form) {
  return Object.fromEntries(new FormData(form));
}

const activation = () => $("release").value || null;
const pin = () => $("pin").value || null;
function readParams(currentOnly = false) {
  const query = new URLSearchParams();
  if (!currentOnly && pin()) query.set("pin", pin());
  if (!currentOnly && activation()) query.set("activation", activation());
  return query.toString();
}

function sourceLabel(id) {
  return state.sources.find((source) => source.id === id)?.title || id;
}

function chapterForSpan(span) {
  if (!span) return null;
  const source = state.sources.find((row) => row.id === span.revision_id);
  return source?.sections?.find((section) => section.start <= span.start && span.end <= section.end)?.heading;
}

function passageLabel(source, i) {
  const section = source?.sections?.find((section) => section.id === source.passages?.[i]?.section_id);
  return `Chunk ${i + 1}${section?.heading ? ` · ${section.heading}` : ""}`;
}

function evidence(record) {
  const span = record.span;
  const quote = record.quote ?? record.properties?.quote;
  const box = el("div");
  box.append(el("blockquote", quote ?? "No quote"));
  if (span) box.append(el("small", [sourceLabel(span.revision_id), chapterForSpan(span), `UTF-8 bytes ${span.start}–${span.end} (end exclusive)`].filter(Boolean).join(" · ")));
  return box;
}

function stamp(snapshot) {
  return el("p", `Commit ${snapshot.commit_horizon ?? "—"} · valid ${snapshot.point.valid_time} · known ${snapshot.point.info_horizon}`);
}

function indexRows(id) {
  return [...new Map(state.indexes.filter((row) => row.pin === id).reverse().map((row) => [row.generation, row])).values()].reverse();
}

function recipeLabel(row) {
  const recipe = row.recipe;
  return `${recipe?.vector_search === "ann" ? "IVF_FLAT" : "Exact cosine"} · ${recipe?.provider === "ollama" ? recipe.model : "hash fixture"} · ${recipe?.dimension ?? 32}D`;
}

function updateSearchMode() {
  const mode = $("search-mode").value;
  const row = indexRows(pin()).find((item) => item.generation === $("generation").value);
  const local = row?.recipe?.provider === "ollama" && ["vector", "hybrid"].includes(mode);
  $("generation-control").hidden = mode === "reference";
  $("hybrid-depth").hidden = mode !== "hybrid";
  $("query-consent").hidden = !local;
  const consent = $("search").elements.namedItem("consent");
  consent.required = local;
  consent.checked = false;
}

function setIndexControls(preferred) {
  const rows = indexRows(pin());
  options("generation", rows.map((row) => [row.generation, `${recipeLabel(row)} · ${row.generation.slice(-8)}`]), null, preferred);
  options("search-mode", [["reference", "Exact phrase · reference"], ...(rows.length && state.index_available
    ? [["lexical", "LanceDB · BM25"], ["vector", "LanceDB · vector"], ["hybrid", "LanceDB · BM25 + vector (RRF)"]] : [])]);
  $("index-status").textContent = rows.length ? `${rows.length} index generation(s) for this snapshot` : pin()
    ? "No index built for this snapshot" : "Save a snapshot to enable LanceDB indexing";
  $("status-index").textContent = state.index_available ? "LanceDB available" : "Optional extra";
  $("index-setup").textContent = !state.index_available ? 'Install the indexed extra, then restart: uv sync --locked --extra indexed.'
    : state.pins.length ? "" : "Save a snapshot in Graph & search before building an index.";
  $("embedding-provider").options[1].disabled = !state.models.capabilities.ollama;
  updateIndexBuild();
  updateSearchMode();
}

function updateIndexBuild() {
  const local = $("embedding-provider").value === "ollama";
  $("embedding-ollama").hidden = !local;
  $("embedding-ollama").disabled = !local;
  $("index-build").elements.namedItem("consent").checked = false;
  const target = $("index-pin").value;
  $("build-index").disabled = !state.index_available || !target;
  $("index-view").replaceChildren(...indexRows(target).map((row) => card(recipeLabel(row), el("code", row.generation), details("Saved recipe", row.recipe ?? {provider: "hash", dimension: 32, vector_search: "exact"}))));
}

function showWorkflowStatus() {
  const release = activation() ? state.releases.find((r) => r.id === activation()) : state.releases[0];
  const waiting = state.proposals.filter((p) => !p.reviews.length).length;
  const approved = state.proposals.filter((p) => !p.published && p.reviews.at(-1)?.status === "approved").length;
  const published = state.proposals.filter((p) => p.published).length;
  const pendingTerms = state.induction.filter((row) => !row.release_id).length;
  const status = {
    ontology: release ? `Release ${release.version}` : "No release yet",
    sources: `${state.sources.length} captured`,
    review: [waiting && `${waiting} to review`, approved && `${approved} to publish`].filter(Boolean).join(" · ")
      || (published ? `${published} published` : release && state.sources.length ? "Ready to extract" : "Needs inputs"),
    graph: pin() ? "Saved snapshot" : release ? "Current view" : "Needs release",
    evolve: pendingTerms ? `${pendingTerms} to review` : state.induction.length ? `${state.induction.length} released` : "No suggestions yet",
    maintain: release ? "Current graph" : "Needs release",
  };
  for (const [stage, text] of Object.entries(status)) $(`status-${stage}`).textContent = text;
}

async function refresh(prefer = {}) {
  state = await api("/state");
  options("release", state.releases.map((r) => [r.id, r.version]), "Latest release", prefer.release);
  const sources = state.sources.map((s) => [s.id, s.title]);
  options("source-view-select", sources, sources.length ? null : "No captured sources", prefer.source);
  $("load-source").disabled = !sources.length;
  options("extract-source", sources, sources.length ? null : "No captured sources", prefer.source);
  options("batch-source", sources, sources.length ? null : "No captured sources", prefer.source);
  options("induction-source", sources, sources.length ? null : "No captured sources", prefer.source);
  options("pin", state.pins.map((p) => [p.id, p.label]), "Current graph", prefer.pin);
  options("index-pin", state.pins.map((p) => [p.id, p.label]), "Choose a saved snapshot", prefer.pin || pin() || undefined);
  setIndexControls(prefer.generation);
  options("induction", state.induction.map((row) => [row.id, `${row.release_id ? "Released" : "Pending"} · ${row.id.slice(-8)}`]), null, prefer.induction);
  options("staged", [...state.proposals].reverse().map((p) => [p.id, `${sourceLabel(p.source_id)} · ${p.published ? "published" : (p.reviews.at(-1)?.status ?? "staged")} · ${p.id.slice(-8)}`]), null, prefer.proposal);
  $("samples").replaceChildren();
  for (const [sample, title] of Object.entries(state.samples)) {
    const button = el("button", title);
    button.addEventListener("click", () => run(async () => {
      const source = await api(`/samples/${enc(sample)}`, {});
      fillSourceDraft(source);
      await refresh({source: source.id, sourceRecord: source});
      return `Source ready: ${source.title}.`;
    }));
    $("samples").append(button);
  }
  updateChunks(Boolean(prefer.source));
  updateBatchControls(Boolean(prefer.source));
  updateInductionChunks(Boolean(prefer.source));
  showModelSettings();
  showWorkflowStatus();
  if (active === "sources" && prefer.sourceRecord) drawSource(prefer.sourceRecord);
  else await render();
}

const BATCH_LIMIT = 8;

function engineOptions(source) {
  const {capabilities, settings} = state.models;
  return [
    ...(source?.sample ? [["jere", "JERE · scripted sample"]] : []),
    ...(capabilities.gliner ? [["gliner", "GLiNER2.5 · real CPU model"]] : []),
    ...(capabilities["gliner-relex"] ? [["gliner-relex", "GLiNER-Relex · real CPU model"]] : []),
    ...(capabilities.ollama && settings.ollama_model ? [["ollama", "JERE · local Ollama model (CPU)"]] : []),
    ["lexical", "Lexical fixture"],
  ];
}

function updateChunks(reset = false) {
  const source = state.sources.find((s) => s.id === $("extract-source").value);
  options("chunk", Array.from({length: source?.chunks ?? 0}, (_, i) => [String(i), passageLabel(source, i)]), null, reset ? "0" : undefined);
  options("engine", engineOptions(source), null, reset ? "" : undefined);
  if (reset) {
    $("share-passage").checked = false;
    $("share-context").checked = false;
  }
  updateModelConsent();
}

function updateModelConsent() {
  $("extraction-consent").hidden = $("engine").value !== "ollama";
  $("share-passage").required = $("engine").value === "ollama";
}

function updateBatchControls(reset = false) {
  const source = state.sources.find((s) => s.id === $("batch-source").value);
  options("batch-engine", engineOptions(source), null, reset ? "" : undefined);
  updateBatchConsent();
  const passages = source?.chunks ?? 0;
  $("stage-batch").disabled = !passages || passages > BATCH_LIMIT;
  $("batch-status").textContent = !passages
    ? "Capture a source to stage all of its passages in one bounded run."
    : passages > BATCH_LIMIT
      ? `This source has ${passages} passages; one run stages at most ${BATCH_LIMIT}. Stage the rest one at a time.`
      : `Stages ${passages} passage(s) as separate proposals from one read point. Nothing is approved, published or merged, and passages in one run cannot reuse each other's individuals.`;
}

function updateBatchConsent() {
  const live = $("batch-engine").value === "ollama";
  $("batch-consent").hidden = !live;
  $("share-batch").required = live;
}

function showBatchResults(run) {
  const source = state.sources.find((row) => row.id === run.source_id);
  const cards = run.results.map((row) => {
    const index = row.chunk ?? row.chunk_index ?? 0;
    if (!row.id) {
      return card(`${passageLabel(source, index)} · nothing staged`,
        el("p", row.report?.reason || "No candidates"),
        ...(row.failed ? [el("small", "The proposer failed on this passage. Earlier passages stay staged for review.")] : []));
    }
    return card(`${passageLabel(source, index)} · proposal …${row.id.slice(-8)}`,
      el("p", `${row.entities.length} admitted entities · ${row.relations.length} admitted relations · ${row.gaps.length} validation gaps · ${row.reviews.at(-1)?.status ?? "awaiting review"}`),
      el("small", `Subject bytes ${row.subject_span.start}–${row.subject_span.end} (end exclusive)`));
  });
  $("batch-view").replaceChildren(card(`Batch staging · ${sourceLabel(run.source_id)}`,
    el("p", `${run.staged} staged · ${run.empty} without candidates · ${run.failed} failed. Review and publish each proposal separately.`),
    ...cards));
}

function updateInductionChunks(reset = false) {
  const source = state.sources.find((s) => s.id === $("induction-source").value);
  const previous = reset ? [] : [...$("induction-chunks").selectedOptions].map((opt) => opt.value);
  options("induction-chunks", Array.from({length: source?.chunks ?? 0}, (_, i) => [String(i), passageLabel(source, i)]), null, "");
  for (const opt of $("induction-chunks").options) opt.selected = previous.length ? previous.includes(opt.value) : opt.value === "0";
  if (reset) $("share-induction").checked = false;
  const enabled = state.models.capabilities.ollama && state.models.settings.ollama_model;
  $("suggest-live").disabled = !(enabled && source);
  $("induction-setup").textContent = enabled ? "" : "Install and configure Ollama in Model settings to suggest terms from your own sources.";
}

function showModelSettings() {
  const {settings, capabilities, fields} = state.models;
  const form = $("model-settings");
  for (const [group, value] of Object.entries(settings)) {
    if (!fields[group]) {
      form.elements.namedItem(group).value = value;
      continue;
    }
    const container = form.querySelector(`[data-options="${group}"]`);
    container.replaceChildren(...Object.entries(fields[group]).map(([key, field]) => {
      const spec = field.anyOf?.find((item) => item.type !== "null") ?? field;
      const label = el("label", field.title);
      const control = el(spec.enum ? "select" : "input");
      control.name = `${group}.${key}`;
      if (spec.enum) {
        for (const choice of spec.enum) control.add(new Option(choice, choice));
      } else if (spec.type === "boolean") {
        control.type = "checkbox";
        control.checked = value[key];
        label.className = "check";
      } else if (["integer", "number"].includes(spec.type)) {
        control.type = "number";
        control.step = spec.type === "integer" ? "1" : "any";
        if (spec.minimum !== undefined) control.min = spec.minimum;
        if (spec.maximum !== undefined) control.max = spec.maximum;
        control.required = !field.anyOf;
      } else {
        control.required = !field.anyOf;
        control.maxLength = 141;
      }
      if (spec.type !== "boolean") control.value = value[key] ?? "";
      label.append(control);
      if (field.description) label.append(el("small", field.description));
      return label;
    }));
  }
  $("gliner-status").textContent = capabilities.gliner ? "Available · CPU" : "Not installed · uv sync --extra gliner";
  $("relex-status").textContent = capabilities["gliner-relex"] ? "Available · CPU" : "Not installed · uv sync --extra gliner-relex";
  $("ollama-status").textContent = capabilities.ollama ? "Adapter installed · CPU requests only" : "Not installed · uv sync --extra ollama";
}

async function showOntology() {
  const output = $("ontology-view");
  output.replaceChildren();
  if (!state.releases.length) return;
  const id = activation() || state.releases[0].id;
  const {release, schema, base_iri} = await api(`/ontology/${enc(id)}`);
  const links = el("div", null, "toolbar");
  for (const [kind, text] of [["ttl", "Download Turtle"], ["policy", "Download policy"], ...(state.induction.some((r) => r.release_id === id) ? [["review", "Download review audit"]] : [])]) {
    const link = el("a", text);
    link.href = `/api/ontology/${enc(id)}/artifact/${kind}`;
    links.append(link);
  }
  const grid = el("div", null, "grid");
  for (const c of release.classes) grid.append(card(c.name, el("code", c.class_id), el("p", c.definition)));
  for (const p of release.properties) grid.append(card(p.name, el("code", p.property_id), el("p", p.definition), el("small", `${p.domains.join(" | ") || "Any class"} → ${p.ranges.join(" | ") || "Any class"}${p.contextualizing ? " · traversal enabled" : ""}`)));
  const edit = el("button", "Copy release into draft");
  edit.addEventListener("click", () => run(async () => {
    const artifact = (kind) => fetch(`/api/ontology/${enc(id)}/artifact/${kind}`);
    const [doc, policy] = await Promise.all([artifact("ttl"), artifact("policy")]);
    if (!doc.ok || !policy.ok) throw new Error("Could not load the verified ontology pair");
    setTurtle(await doc.text());
    $("policy").value = JSON.stringify(await policy.json(), null, 2);
    $("base-iri").value = base_iri;
    $("traversal").value = release.properties.filter((p) => p.contextualizing).map((p) => p.property_id).join(", ");
    $("version").value = `${release.version.slice(0, 35)}-next`;
    $("release").value = id;
    showWorkflowStatus();
    $("supersedes").checked = true;
    $("draft-preview").replaceChildren();
    draftInput.focus();
    return "Turtle and its matching policy loaded into the draft. Edit independently by detaching the manifest.";
  }));
  output.append(card(`Release ${release.version}`, el("code", release.fingerprint), links, edit, details("Compiled extraction schema", schema)), grid);
}

async function showSource() {
  const id = $("source-view-select").value;
  drawSource(id ? await api(`/sources/${enc(id)}`) : null);
}

async function loadSelectedSource() {
  const select = $("source-view-select");
  if (!select.value) return;
  select.disabled = true;
  try {
    const source = await api(`/sources/${enc(select.value)}`);
    fillSourceDraft(source);
    $("extract-source").value = source.id;
    $("induction-source").value = source.id;
    updateChunks(true);
    updateInductionChunks(true);
    drawSource(source);
    return `Loaded ${source.title} into the editor. The captured revision is unchanged.`;
  } finally {
    select.disabled = false;
  }
}

function drawSource(source) {
  const output = $("source-view");
  output.replaceChildren();
  if (!source) return;
  const full = el("details");
  full.open = source.chunks.length <= 1;
  full.append(el("summary", "Full captured text"), el("blockquote", source.text));
  output.append(card(source.title, el("code", source.id), full));
  const labelById = new Map(source.passages.map((p, i) => [p.id, passageLabel(source, i)]));
  output.append(card("Parsed structure · no model used",
    ...source.chunks.map((chunk, i) => {
      const passage = source.passages[i];
      const inspect = details(`${passageLabel(source, i)} · bytes ${chunk.span.start}–${chunk.span.end}`, chunk.text);
      inspect.append(el("p", `Previous: ${labelById.get(passage.previous) ?? "—"} · Next: ${labelById.get(passage.next) ?? "—"}`));
      const extract = el("button", "Select this passage for extraction");
      extract.addEventListener("click", () => {
        $("extract-source").value = source.id;
        updateChunks(true);
        $("chunk").value = String(i);
        document.querySelector('[data-pane="review"]').click();
      });
      inspect.append(extract);
      return inspect;
    })));
}

function fillSourceDraft(source) {
  for (const key of ["title", "text", "media_type"]) $("capture").elements.namedItem(key).value = source[key];
  originalSourceText = source.text;
}

async function readFile(input, maxBytes) {
  const file = input.files[0];
  if (!file) return null;
  input.value = "";
  if (file.size > maxBytes) throw new Error(`File exceeds ${maxBytes} bytes`);
  return {name: file.name, text: new TextDecoder("utf-8", {fatal: true, ignoreBOM: true}).decode(await file.arrayBuffer())};
}

function showProposal() {
  const output = $("proposal-view");
  output.replaceChildren();
  const p = state.proposals.find((item) => item.id === $("staged").value);
  if (!p) return;
  const status = p.reviews.at(-1)?.status ?? "proposed";
  const passage = p.chunk_index == null ? null : `Chunk ${p.chunk_index + 1}`;
  output.append(card([sourceLabel(p.source_id), passage, chapterForSpan(p.subject_span), p.published ? "published" : status].filter(Boolean).join(" · "),
    el("blockquote", p.subject_text), stamp(p.snapshot),
    el("p", `${p.entities.length} admitted entities · ${p.relations.length} admitted relations · ${p.gaps.length} validation gaps`),
    details("Proposer report and scoped context", p.report), details("Review history", p.reviews)));
  const candidates = new Map(p.entities.map((item) => [item.local_key, item.name]));
  const pickedEntities = new Map();
  const pickedRelations = new Map();
  function keep(key, mapping) {
    const label = el("label", "Keep candidate", "check");
    const check = el("input");
    check.type = "checkbox";
    check.checked = true;
    mapping.set(key, check);
    label.prepend(check);
    label.hidden = status === "approved";
    return label;
  }
  for (const item of p.entities) output.append(card(`${item.name} · ${item.class_id}${item.reuse_entity_id ? " · reuses an exposed individual" : ""}`, ...item.evidence.map(evidence), keep(item.local_key, pickedEntities)));
  for (const item of p.relations) output.append(card(`${candidates.get(item.subject_key)} → ${item.predicate_id} → ${candidates.get(item.object_key)}`, ...item.evidence.map(evidence), keep(item.local_key, pickedRelations)));
  if (p.gaps.length) output.append(details("Why proposals were not admitted", p.gaps));
  if (status !== "approved") {
    const form = el("form", null, "toolbar");
    const label = el("label", "Review rationale");
    const reason = el("input");
    reason.required = true;
    reason.maxLength = 1000;
    label.append(reason);
    const approve = el("button", "Approve candidates");
    const reject = el("button", "Reject proposal");
    reject.value = "rejected";
    approve.value = "approved";
    if (status === "rejected") reject.disabled = true;
    form.append(label, approve, reject);
    for (const check of [...pickedEntities.values(), ...pickedRelations.values()]) {
      check.addEventListener("change", () => {
        for (const relation of p.relations) {
          const predicate = pickedRelations.get(relation.local_key);
          predicate.disabled = !pickedEntities.get(relation.subject_key).checked || !pickedEntities.get(relation.object_key).checked;
        }
        approve.textContent = [...pickedEntities.values(), ...pickedRelations.values()].every((box) => box.checked) ? "Approve candidates" : "Approve selected candidates";
      });
    }
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      run(async () => {
        const decision = event.submitter?.value || "approved";
        let id = p.id;
        if (decision === "approved") {
          const chosen = (mapping) => [...mapping].filter(([, box]) => box.checked && !box.disabled).map(([key]) => key);
          const entity_keys = chosen(pickedEntities), relation_keys = chosen(pickedRelations);
          if (entity_keys.length !== p.entities.length || relation_keys.length !== p.relations.length) {
            id = (await api(`/proposals/${enc(p.id)}/selection`, {entity_keys, relation_keys})).id;
          }
        }
        await api(`/proposals/${enc(id)}/review`, {status: decision, rationale: reason.value});
        await refresh({proposal: id});
        return "Review recorded. No graph write has occurred.";
      });
    });
    output.append(form);
  } else {
    const button = el("button", p.published ? "Retry publication (idempotent)" : "Publish approved candidates", "primary");
    button.disabled = !p.entities.length && !p.relations.length;
    button.addEventListener("click", () => run(async () => {
      await api(`/proposals/${enc(p.id)}/publish`, {});
      await refresh();
      return "Publication receipt recorded. Open Graph & search to inspect supports.";
    }));
    output.append(button);
  }
}

const nameOf = (entity) => entity.properties?.name || entity.entity_id;
function supportTitle(item, names) {
  return `${names.get(item.source_id) || item.source_id} → ${item.predicate_id} → ${names.get(item.target_id) || item.target_id}`;
}

function showStructure(output, structure, names) {
  const {nodes, edges, cross_chapter: crossChapter} = structure;
  if (!nodes.length) return;
  const byId = new Map(nodes.map((row) => [row.id, row]));
  const parts = new Map(edges.filter(([, predicate]) => predicate === "PART_OF").map(([from, , to]) => [from, to]));
  const documents = nodes.filter((node) => node.kind === "Document");
  const label = (id) => byId.get(id)?.heading ?? "Unheaded section";
  const captures = documents.map((doc) => {
    const chunks = nodes.filter((node) => node.kind === "Chunk" && node.revision_id === doc.revision_id).sort((a, b) => a.span_start - b.span_start);
    const chunkNames = new Map(chunks.map((chunk, index) => [chunk.id, `Chunk ${index + 1} · ${parts.get(chunk.id) === doc.id ? "Document" : label(parts.get(chunk.id))}`]));
    const list = el("ul");
    for (const chunk of chunks) {
      const next = edges.find(([from, predicate]) => from === chunk.id && predicate === "NEXT_CHUNK")?.[2];
      list.append(el("li", `${chunkNames.get(chunk.id)}${chunkNames.has(next) ? ` → next: ${chunkNames.get(next)}` : ""}`));
    }
    const panel = el("details");
    panel.append(el("summary", doc.title), list);
    return panel;
  });
  const links = el("ul");
  for (const row of crossChapter) {
    const sections = Object.keys(row.sections).map((id) => byId.get(id)).sort((a, b) => a.ordinal - b.ordinal);
    links.append(el("li", `${names.get(row.entity_id)} · ${sourceLabel(row.revision_id)}: ${sections.map((section) => section.heading).join(" ↔ ")}`));
  }
  output.append(card("Document structure and cross-chapter links",
    el("p", "Parser/chunker: PART_OF and NEXT_CHUNK. Extraction and publication: MENTIONS. Shared approved individuals link their chapter evidence; names alone do not merge identities."),
    ...captures, el("h4", "Shared individuals across chapters"),
    crossChapter.length ? links : el("p", "No shared individuals across chapters in this read.")));
}

function editVersion(title, path, item) {
  const form = el("form", null, "toolbar");
  const label = el("label", "Rationale");
  const reason = el("input");
  reason.required = true;
  reason.maxLength = 1000;
  label.append(reason);
  form.append(label, el("button", title));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    run(async () => {
      try {
        await api(path, {version_id: item.version_id, rationale: reason.value});
        return "Reviewed change appended. Saved snapshots are unchanged.";
      } finally {
        // A rejected stale target still needs the current graph and targets on screen.
        $("reason-view").replaceChildren();
        await refresh();
      }
    });
  });
  return form;
}

let decisionTargets = [];

const decisionKey = (left, right) => [left, right].sort().join("::");

function currentDecision(left, right) {
  if (!left || !right || left === right) return null;
  return decisionTargets.find((item) => {
    const decision = item.properties.decision;
    return decisionKey(decision.left_id, decision.right_id) === decisionKey(left, right);
  }) ?? null;
}

function identityGroups(decisions) {
  const parent = new Map();
  const root = (id) => {
    while (parent.get(id) !== id) id = parent.get(id);
    return id;
  };
  for (const item of decisions) {
    const {left_id: left, right_id: right} = item.properties.decision;
    for (const id of [left, right]) if (!parent.has(id)) parent.set(id, id);
    const [first, second] = [root(left), root(right)];
    if (first !== second) parent.set(first, second);
  }
  const groups = new Map();
  for (const id of parent.keys()) groups.set(root(id), [...(groups.get(root(id)) ?? []), id]);
  return [...groups.values()].filter((members) => members.length > 1);
}

function updateMergeTarget() {
  const left = $("left").value;
  const right = $("right").value;
  const target = currentDecision(left, right);
  $("merge").dataset.entity = target?.entity_id ?? "";
  $("merge").dataset.version = target?.version_id ?? "";
  $("merge-submit").textContent = target ? "Revise approved identity decision" : "Approve same identity";
  if (!left || !right) return $("merge-target").textContent = "Choose two individuals to compare them.";
  if (left === right) return $("merge-target").textContent = "Choose two different individuals; one individual is never its own duplicate.";
  if (!target) return $("merge-target").textContent = "No approved decision covers this pair. Approving creates a new decision record.";
  $("merge-target").textContent = `This pair already has an approved decision: record ${target.entity_id}, version ${target.version_id}. Approving again replaces that exact version; undo it first to separate the individuals again.`;
}

async function showGraph(maintain = false) {
  const output = $(maintain ? "maintenance-view" : "graph-view");
  output.replaceChildren();
  if (!state.releases.length) {
    output.append(el("p", "Publish an ontology release first."));
    return;
  }
  const graph = await api(`/graph?${readParams(maintain)}`);
  const names = new Map(graph.entities.map((e) => [e.entity_id, nameOf(e)]));
  const quotes = new Map(graph.evidence.map((e) => [e.evidence_id, e]));
  const statements = new Set(graph.supports.map((r) => r.properties.statement_id));
  output.append(card(`Release ${graph.release} · ${graph.status}`, stamp(graph.snapshot),
    el("p", `${graph.entities.length} individuals · ${statements.size} statements · ${graph.supports.length} independent supports`)));
  if (graph.gaps.length) output.append(details("Read gaps", graph.gaps));
  if (maintain) {
    decisionTargets = graph.identity_decisions;
    const people = graph.entities.map((e) => [e.entity_id, `${nameOf(e)} · ${e.properties.class_id} · ${e.entity_id}`]);
    options("left", people, "Choose an individual");
    options("right", people, "Choose an individual");
    updateMergeTarget();
    const groups = identityGroups(graph.identity_decisions);
    if (groups.length) output.append(card("Reviewed identity groups",
      el("p", "Approved equality decisions group these individuals for reading. Observed records and their evidence stay separate."),
      ...groups.map((members) => el("p", members.map((id) => `${names.get(id) || id} · ${id}`).join(" = ")))));
    for (const item of graph.identity_decisions) {
      const decision = item.properties.decision;
      output.append(card(`Active identity decision · ${names.get(decision.left_id) || decision.left_id} = ${names.get(decision.right_id) || decision.right_id}`,
        el("small", `Record ${item.entity_id} · version ${item.version_id}`),
        el("p", `${decision.actor_id} decided at ${decision.decided_at}: ${decision.rationale}`),
        details("Decision audit", item.properties),
        editVersion("Undo identity decision", `/identity/${enc(item.entity_id)}/unmerge`, item)));
    }
  } else {
    showStructure(output, graph.structure, names);
    const grid = el("div", null, "grid");
    for (const item of graph.entities) grid.append(card(nameOf(item), el("small", item.properties.class_id),
      ...item.evidence_ids.filter((id) => quotes.has(id)).map((id) => evidence(quotes.get(id)))));
    output.append(grid);
  }
  for (const item of graph.supports) {
    const support = card(supportTitle(item, names), el("small", `Statement …${item.properties.statement_id.slice(-10)} · Support …${item.relationship_id.slice(-10)} · ${item.properties.polarity}`),
      ...item.evidence_ids.filter((id) => quotes.has(id)).map((id) => evidence(quotes.get(id))), details("Support provenance", item));
    if (maintain) support.append(editVersion("Retract this support", `/supports/${enc(item.relationship_id)}/retract`, item));
    output.append(support);
  }
}

function showEvolution() {
  const output = $("evolution-view");
  output.replaceChildren();
  const item = state.induction.find((row) => row.id === $("induction").value);
  if (!item) return;
  const staged = item.stage.run;
  const form = el("form");
  const decisions = [];
  for (const [i, term] of staged.proposals.entries()) {
    const section = card(`${term.kind} · ${term.name}`, el("p", term.definition), ...term.evidence.map(evidence));
    if (term.kind === "property") section.append(el("small", `${term.domains.join(" | ")} → ${term.ranges.join(" | ")}`));
    if (!item.release_id) {
      const label = el("label", "Term decision");
      const select = el("select");
      select.required = true;
      for (const [value, text] of [["", "Choose"], ["approve", "Approve"], ["reject", "Reject"]]) select.add(new Option(text, value));
      label.append(select);
      const why = el("label", "Rationale");
      const reason = el("input");
      reason.required = true;
      reason.maxLength = 1000;
      why.append(reason);
      decisions.push(() => ({proposal: i, outcome: select.value, rationale: reason.value}));
      section.append(label, why);
    }
    form.append(section);
  }
  if (item.release_id) {
    output.append(form, details("Recorded term decisions", item.review));
    return;
  }
  const label = el("label", "New immutable version");
  const version = el("input");
  version.required = true;
  version.value = "v2";
  label.append(version);
  form.append(label, el("button", "Publish reviewed release", "primary"));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    run(async () => {
      const release = await api(`/induction/${enc(item.id)}/release`, {version: version.value, decisions: decisions.map((decision) => decision())});
      await refresh({release: release.id});
      return `Published ${release.version}. Rerun extraction on the Research note to compare vocabulary.`;
    });
  });
  output.append(form);
}

async function render() {
  if (active === "ontology") await showOntology();
  if (active === "sources") await showSource();
  if (active === "review") showProposal();
  if (active === "graph") await showGraph();
  if (active === "evolve") showEvolution();
  if (active === "maintain") await showGraph(true);
}

for (const button of document.querySelectorAll("[data-pane]")) {
  button.addEventListener("click", () => run(async () => {
    active = button.dataset.pane;
    for (const tab of document.querySelectorAll("[data-pane]")) tab === button ? tab.setAttribute("aria-current", button.classList.contains("configuration") ? "true" : "step") : tab.removeAttribute("aria-current");
    for (const pane of document.querySelectorAll(".pane")) pane.hidden = pane.id !== active;
    await render();
  }));
}

action("release", "change", async () => {
  $("search-view").replaceChildren();
  $("reason-pin-view").replaceChildren();
  showWorkflowStatus();
  await render();
});
function turtleDraft() {
  const traversal = $("traversal").value.trim();
  const manifestText = $("policy").value.trim();
  const manifest = manifestText ? JSON.parse(manifestText) : null;
  if (manifestText && (!manifest || typeof manifest !== "object" || Array.isArray(manifest))) throw new Error("The policy manifest must be a JSON object");
  return {text: draftInput.value, base_iri: $("base-iri").value, version: $("version").value,
    supersedes: $("supersedes").checked ? activation() || state.releases[0]?.id : null,
    manifest, traversal: traversal === "[]" ? [] : traversal ? traversal.split(",").map((id) => id.trim()).filter(Boolean) : null};
}

$("author").addEventListener("input", () => $("draft-preview").replaceChildren());
action("preview-turtle", "click", async () => {
  const draft = turtleDraft();
  const result = await api("/ontology/turtle/preview", draft);
  if (JSON.stringify(draft) !== JSON.stringify(turtleDraft())) return "Draft changed during preview. Preview it again.";
  const mapped = details("Mapped ontology JSON", result.draft);
  mapped.open = true;
  $("draft-preview").replaceChildren(card("Turtle preview", el("p", `${result.draft.classes.length} classes · ${result.draft.properties.length} properties · ${result.report.manifest_restored ? "verified manifest loaded" : "Turtle with application defaults"}`), mapped, details("Compiled extraction schema", result.schema), details("Import diagnostics", result.report)));
  return "Turtle validated. No release was published.";
});
action("turtle-file", "change", async (e) => {
  const file = await readFile(e.target, 256000);
  if (!file) return;
  setTurtle(file.text);
  $("policy").value = "";
  $("traversal").value = "";
  return `Opened ${file.name}. Set its namespace and preview the mapped schema.`;
});
action("policy-file", "change", async (e) => {
  const file = await readFile(e.target, 256000);
  if (!file) return;
  const manifest = JSON.parse(file.text);
  if (!manifest || typeof manifest.base_iri !== "string") throw new Error("This file is not a Synirmos ontology policy manifest");
  $("policy").value = JSON.stringify(manifest, null, 2);
  $("base-iri").value = manifest.base_iri;
  $("traversal").value = "";
  return "Policy loaded. Preview to check that it matches the Turtle file.";
});
action("author", "submit", async () => {
  const r = await api("/ontology/turtle", turtleDraft());
  await refresh({release: r.id});
  return `Published immutable release ${r.version}.`;
});
action("source-file", "change", async (e) => {
  const file = await readFile(e.target, 24000);
  if (!file) return;
  fillSourceDraft({title: file.name.slice(0, 240), text: file.text,
    media_type: /\.(md|markdown)$/i.test(file.name) ? "text/markdown" : "text/plain"});
  return `Opened ${file.name}. Capture it to create an immutable source revision.`;
});
action("capture", "submit", async (e) => {
  const data = formData(e.target);
  // Textareas normalize CRLF. Keep the selected file's original bytes until edited.
  const source = await api("/sources", {...data, text: originalSourceText ?? data.text});
  e.target.reset();
  originalSourceText = null;
  await refresh({source: source.id, sourceRecord: source});
  return `Captured ${source.title}.`;
});
$("capture").elements.namedItem("text").addEventListener("input", () => { originalSourceText = null; });
action("source-view-select", "change", loadSelectedSource);
action("load-source", "click", loadSelectedSource);
action("extract-source", "change", () => updateChunks(true));
action("engine", "change", updateModelConsent);
action("induction-source", "change", () => updateInductionChunks(true));
action("staged", "change", showProposal);
action("induction", "change", showEvolution);
action("propose", "submit", async () => {
  const live = $("engine").value === "ollama";
  const p = await api("/proposals", {source_id: $("extract-source").value, activation: activation(), chunk: Number($("chunk").value), engine: $("engine").value,
    consent: live && $("share-passage").checked, share_context: live && $("share-context").checked});
  $("share-passage").checked = false;
  $("share-context").checked = false;
  await refresh({proposal: p.id});
  return p.id ? "Staged for human review. No candidates have been published." : `Nothing staged: ${p.report.reason || "no candidates"}.`;
});
action("batch-source", "change", async () => {
  $("batch-view").replaceChildren();
  updateBatchControls(true);
});
action("batch-engine", "change", updateBatchConsent);
action("propose-batch", "submit", async () => {
  const source = state.sources.find((row) => row.id === $("batch-source").value);
  if (!source) throw new Error("Choose a captured source to stage its passages");
  if (source.chunks > BATCH_LIMIT) throw new Error(`One bounded run stages at most ${BATCH_LIMIT} passages`);
  const live = $("batch-engine").value === "ollama";
  const run = await api("/proposals/batch", {
    source_id: source.id,
    chunks: Array.from({length: source.chunks}, (_, i) => i),
    activation: activation(),
    engine: $("batch-engine").value,
    consent: live && $("share-batch").checked,
    share_context: live && $("share-batch-context").checked,
  });
  $("share-batch").checked = false;
  $("share-batch-context").checked = false;
  showBatchResults(run);
  await refresh({proposal: run.results.filter((row) => row.id).at(-1)?.id});
  const counts = [[run.staged, "staged"], [run.empty, "without candidates"], [run.failed, "failed"]]
    .filter(([count]) => count).map(([count, text]) => `${count} ${text}`).join(" · ");
  return `${counts}. Each proposal needs its own review and publication.`;
});
action("save-pin", "submit", async (e) => {
  const saved = await api("/pins", {...formData(e.target), activation: activation()});
  e.target.reset();
  $("search-view").replaceChildren();
  $("reason-pin-view").replaceChildren();
  await refresh({pin: saved.id});
  return `Saved snapshot: ${saved.label}.`;
});
action("pin", "change", async () => {
  $("search-view").replaceChildren();
  $("reason-pin-view").replaceChildren();
  $("index-pin").value = pin() || "";
  setIndexControls();
  showWorkflowStatus();
  await showGraph();
});
$("open-index").addEventListener("click", () => document.querySelector('[data-pane="index-config"]').click());
$("open-models").addEventListener("click", () => document.querySelector('[data-pane="models"]').click());
$("open-index-search").addEventListener("click", () => document.querySelector('[data-pane="graph"]').click());
action("index-pin", "change", updateIndexBuild);
action("embedding-provider", "change", updateIndexBuild);
action("search-mode", "change", updateSearchMode);
action("generation", "change", updateSearchMode);
action("index-build", "submit", async (event) => {
  const selected = $("index-pin").value;
  const {dimension, port, consent, ...data} = formData(event.target);
  $("index-build").elements.namedItem("consent").checked = false;
  const row = await api(`/pins/${enc(selected)}/index`, {...data, dimension: Number(dimension),
    ...(port ? {port: Number(port), consent: !!consent} : {})});
  $("search-view").replaceChildren();
  $("reason-pin-view").replaceChildren();
  await refresh({pin: selected, generation: row.generation});
  $("search-mode").value = "hybrid";
  updateSearchMode();
  return "Snapshot index ready. Open Graph & search to compare rankings.";
});
action("search", "submit", async (e) => {
  const data = formData(e.target);
  $("search").elements.namedItem("consent").checked = false;
  const result = await api("/retrieve", {query: data.query, mode: data.mode, include_inferred: !!data.include_inferred, activation: activation(), pin: pin(),
    generation: data.mode === "reference" ? null : data.generation, consent: !!data.consent,
    top_k: Number(data.top_k), max_hops: Number(data.max_hops), max_fanout: Number(data.max_fanout),
    candidate_k: data.mode === "hybrid" && data.candidate_k ? Number(data.candidate_k) : null});
  const output = $("search-view");
  output.replaceChildren(card(`Search · ${result.status} · ${result.release}`, stamp(result.snapshot),
    el("small", result.generation ? `Indexed generation ${result.generation} · ${recipeLabel(result)}` : "Reference search"),
    el("p", `${result.chunk_ids.length} matched passages · ${result.traversed.length} observed edges · ${result.derived.length} derived edges`),
    ...result.citations.map(evidence), details("Observed edges", result.traversed), details("Derived edges and supporting record IDs", result.derived), details("Read status and gaps", result.gaps)));
});
action("induce", "click", async () => {
  const source = await api("/samples/method", {});
  const record = await api(`/induction/${enc(source.id)}`, {});
  await refresh({induction: record.id});
  return "Grounded terms staged. The active release is unchanged.";
});
action("induce-live", "submit", async () => {
  const result = await api(`/induction/${enc($("induction-source").value)}`, {engine: "ollama", consent: $("share-induction").checked,
    brief: $("induction-brief").value, chunks: [...$("induction-chunks").selectedOptions].map((opt) => Number(opt.value))});
  $("share-induction").checked = false;
  if (!result.id) return `Nothing staged: ${result.reason}.`;
  await refresh({induction: result.id});
  return "Grounded terms staged from your source. The active release is unchanged.";
});
action("model-settings", "submit", async (e) => {
  const data = formData(e.target);
  const payload = {gliner_checkpoint: data.gliner_checkpoint, gliner_threshold: Number(data.gliner_threshold),
    ollama_port: Number(data.ollama_port), ollama_model: data.ollama_model};
  for (const [group, fields] of Object.entries(state.models.fields)) {
    payload[group] = Object.fromEntries(Object.entries(fields).map(([key, field]) => {
      const spec = field.anyOf?.find((item) => item.type !== "null") ?? field;
      const value = data[`${group}.${key}`];
      return [key, spec.type === "boolean" ? !!value : value === "" && field.anyOf ? null
        : ["integer", "number"].includes(spec.type) ? Number(value) : value];
    }));
  }
  await api("/models", payload);
  await refresh();
  return "Model settings saved. No model was contacted.";
});
action("model-catalog", "click", async () => {
  const {models} = await api("/models/ollama/catalog", {});
  const listed = $("ollama-models");
  listed.replaceChildren(...models.map((model) => new Option(model.name, model.name)));
  $("model-view").replaceChildren(details("Installed model metadata", models));
  $("model-view").firstChild.open = true;
  return `${models.length} installed models listed. No inference ran.`;
});
for (const id of ["left", "right"]) $(id).addEventListener("change", updateMergeTarget);
action("merge", "submit", async (e) => {
  const body = {...formData(e.target), left: $("left").value, right: $("right").value};
  if (body.left === body.right) throw new Error("Choose two different individuals for an identity decision");
  const entity = $("merge").dataset.entity, version = $("merge").dataset.version;
  if (entity) body.revision = {entity_id: entity, version_id: version};
  try {
    const result = await api("/identity/merge", body);
    e.target.elements.namedItem("rationale").value = "";
    return result.revised
      ? "Reviewed identity decision revised. The superseded version stays in history."
      : "Reviewed identity decision added. Observed records are unchanged.";
  } finally {
    // Keep the current decision targets on screen whether this succeeded or was rejected.
    $("reason-view").replaceChildren();
    await refresh();
  }
});
function list(items) {
  const node = el("ul");
  node.append(...items.map((item) => el("li", item)));
  return node;
}
function equalityCards(equality, name) {
  if (!equality) return [];
  const classes = equality.classes.map((group) =>
    card(`Identity class · ${group.members.length} individuals`, list(group.members.map(name))));
  const supports = equality.supports.map((support) => card(`Decision used by this evaluation · ${name(support.decision.left_id)} = ${name(support.decision.right_id)}`,
    el("small", `Record ${support.record_id} · version ${support.version_id}`),
    el("p", `${support.decision.actor_id} decided at ${support.decision.decided_at}: ${support.decision.rationale}`)));
  return [...classes, ...supports];
}
async function showReasoning(output, params = "") {
  // One request at a time: the demo workspace serves a single transaction.
  const result = await api(`/reason?${params}`);
  const graph = await api(`/graph?${params}`);
  const names = new Map(graph.entities.map((e) => [e.entity_id, nameOf(e)]));
  const name = (id) => `${names.get(id) || id} · ${id}`;
  $(output).replaceChildren(card(`Reasoning · ${result.complete ? "complete" : "partial"}`,
    el("p", `${result.equality?.classes.length ?? 0} reviewed equivalence classes · ${result.inferred.length} inferred facts`),
    ...equalityCards(result.equality, name),
    details("Identity classes and decisions", result.equality), details("Inferred facts and source proofs", result.inferred), details("Gaps", result.gaps)));
}
action("reason", "click", () => showReasoning("reason-view"));
action("reason-pin", "click", () => showReasoning("reason-pin-view", readParams()));

run(async () => {
  await refresh();
  setTurtle(state.turtle_template.text);
  $("base-iri").value = state.turtle_template.base_iri;
  $("traversal").value = state.turtle_template.traversal.join(", ");
  return state.releases.length ? "Workspace restored." : "Start by publishing the observatory ontology.";
});
