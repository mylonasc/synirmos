import {buildClassPalette, mountGraphSourcesViz} from "./graph-viz.js?v=4";
import {initSimpleWorkflow} from "./simple-workflow.js?v=2";
import {turtleEditor} from "./turtle-editor.js";
import {connectWorkflow} from "./workflow-map.js?v=6";

const $ = (id) => document.getElementById(id);
const draftInput = $("turtle-draft");
const setTurtle = turtleEditor(draftInput, $("turtle-highlight"));
connectWorkflow($("workflow-map"));
const enc = encodeURIComponent;
const sourceCache = new Map();
let state;
let active = "ontology";
let busy = false;
let originalSourceText = null;

async function fetchSourceCached(id) {
  if (sourceCache.has(id)) return sourceCache.get(id);
  const doc = await api(`/sources/${enc(id)}`);
  sourceCache.set(id, doc);
  return doc;
}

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

function initTutorialTooltips() {
  const box = $("tutorial-tooltip");
  if (!box) return;
  let timer = null;
  let anchor = null;

  const hide = () => {
    if (timer) {
      clearTimeout(timer);
      timer = null;
    }
    anchor = null;
    box.hidden = true;
  };

  const position = (target) => {
    const rect = target.getBoundingClientRect();
    box.hidden = false;
    const tipRect = box.getBoundingClientRect();
    const pad = 10;
    let top = rect.top - tipRect.height - 8;
    if (top < pad) top = rect.bottom + 8;
    let left = rect.left + (rect.width - tipRect.width) / 2;
    left = Math.max(pad, Math.min(window.innerWidth - tipRect.width - pad, left));
    box.style.top = `${Math.round(top)}px`;
    box.style.left = `${Math.round(left)}px`;
  };

  const schedule = (target, delay) => {
    const text = target?.dataset?.tip;
    if (!text) return;
    if (timer) clearTimeout(timer);
    anchor = target;
    timer = setTimeout(() => {
      if (anchor !== target) return;
      box.textContent = text;
      position(target);
    }, delay);
  };

  document.addEventListener("pointerover", (event) => {
    const target = event.target?.closest?.("[data-tip]");
    if (target && target !== anchor) schedule(target, 200);
  });
  document.addEventListener("pointerout", (event) => {
    if (!anchor) return;
    const next = event.relatedTarget?.closest?.("[data-tip]");
    if (next !== anchor) hide();
  });
  document.addEventListener("focusin", (event) => {
    const target = event.target?.closest?.("[data-tip]");
    if (target) schedule(target, 120);
  });
  document.addEventListener("focusout", hide);
  document.addEventListener("pointerdown", hide);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") hide();
  });
  window.addEventListener("scroll", hide, true);
}

initTutorialTooltips();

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
  const text = await response.text();
  let data;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    // A server fault outside the mapped error handlers must not surface as a
    // JSON SyntaxError in the browser (Refs #119).
    data = { detail: `Server returned a non-JSON response (${response.status})` };
  }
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
    if ($("log-auto")?.checked) {
      loadLogs({quiet: true});
    }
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

function configuredProviders() {
  return state?.models?.providers ?? [];
}

function findProvider(id) {
  return configuredProviders().find((item) => item.id === id) ?? null;
}

function chatProviders() {
  const caps = state?.models?.capabilities ?? {};
  return configuredProviders().filter((item) => item.supports_chat && item.chat_model && caps[item.kind]);
}

function embeddingProviders() {
  const caps = state?.models?.capabilities ?? {};
  return configuredProviders().filter((item) => item.supports_embeddings && caps[item.kind]);
}

function recipeLabel(row) {
  const recipe = row.recipe;
  const strategy = recipe?.vector_search === "ann" ? "IVF_FLAT" : "Exact cosine";
  const modelLabel = recipe?.provider && recipe.provider !== "hash"
    ? (recipe.provider_name ? `${recipe.provider_name} · ${recipe.model}` : recipe.model)
    : "hash fixture";
  return `${strategy} · ${modelLabel} · ${recipe?.dimension ?? 32}D`;
}

function updateSearchMode() {
  const mode = $("search-mode").value;
  const row = indexRows(pin()).find((item) => item.generation === $("generation").value);
  const needsConsent = Boolean(row?.recipe?.provider && row.recipe.provider !== "hash" && ["vector", "hybrid"].includes(mode));
  $("generation-control").hidden = mode === "reference";
  $("hybrid-depth").hidden = mode !== "hybrid";
  $("query-consent").hidden = !needsConsent;
  if (needsConsent) {
    const label = row.recipe.provider_name || `the ${row.recipe.provider} embedding server`;
    $("query-consent-label").textContent = `Send this query to ${label}`;
  }
  const consent = $("search").elements.namedItem("consent");
  consent.required = needsConsent;
  consent.checked = false;
}

function setIndexControls(preferred) {
  const rows = indexRows(pin());
  options("generation", rows.map((row) => [row.generation, `${recipeLabel(row)} · ${row.generation.slice(-8)}`]), null, preferred);
  options("search-mode", [["reference", "Exact phrase · reference"], ...(rows.length && state.index_available
    ? [["lexical", "LanceDB · BM25"], ["vector", "LanceDB · vector"], ["hybrid", "LanceDB · BM25 + vector (RRF)"]] : [])]);
  $("index-status").textContent = rows.length
    ? `${rows.length} index generation(s) for this snapshot`
    : pin()
      ? "No index built for this snapshot yet"
      : state.pins.length
        ? `Viewing current graph · ${state.pins.length} saved snapshot(s) (${state.indexes.length} index generation(s)) — choose a Read point to run LanceDB search`
        : "No snapshot saved yet — open Index settings to snapshot & index the current graph";
  $("status-index").textContent = state.index_available ? "LanceDB available" : "Optional extra";
  $("index-setup").textContent = !state.index_available
    ? 'Install the indexed extra, then restart: uv sync --locked --extra indexed.'
    : !state.releases.length
      ? "Publish an ontology release before saving a snapshot and building an index."
      : state.pins.length
        ? ""
        : "No snapshot saved yet — clicking Build will save a snapshot of the current approved graph and index it automatically.";
  const embeddingChoices = [
    ["hash", "Offline hash fixture (not semantic)"],
    ...embeddingProviders().map((item) => [
      `provider:${item.id}`,
      `${item.name} (${item.kind}${item.embedding_model ? ` · ${item.embedding_model}` : ""})`,
    ]),
    ["ollama", "Local Ollama (loopback port)"],
  ];
  options("embedding-provider", embeddingChoices);
  const legacyOption = [...$("embedding-provider").options].find((opt) => opt.value === "ollama");
  if (legacyOption) legacyOption.disabled = !state.models.capabilities.ollama;
  updateIndexBuild();
  updateSearchMode();
}

function updateIndexBuild() {
  const selectedProvider = $("embedding-provider").value;
  const isHash = selectedProvider === "hash";
  const isLegacyOllama = selectedProvider === "ollama";
  const configured = selectedProvider.startsWith("provider:") ? findProvider(selectedProvider.slice(9)) : null;
  const fields = $("embedding-provider-fields");
  fields.hidden = isHash;
  fields.disabled = isHash;
  const portRow = $("embedding-port-row");
  const portInput = $("index-build").elements.namedItem("port");
  portRow.hidden = !isLegacyOllama;
  portInput.disabled = !isLegacyOllama;
  portInput.required = isLegacyOllama;
  const modelInput = $("index-build").elements.namedItem("model");
  const dimInput = $("index-build").elements.namedItem("dimension");
  if (isHash) {
    dimInput.placeholder = "32";
    if (!dimInput.value) dimInput.value = "32";
  } else {
    dimInput.placeholder = "Auto (model native)";
    if (dimInput.value === "32") dimInput.value = "";
  }
  if (configured) {
    $("embedding-provider-legend").textContent = `${configured.name} (${configured.kind} · ${configured.base_url})`;
    $("index-consent-label").textContent = `Send the approved snapshot's indexed text to ${configured.name} (${configured.base_url})`;
    if (configured.embedding_model && !modelInput.value) modelInput.value = configured.embedding_model;
  } else if (isLegacyOllama) {
    $("embedding-provider-legend").textContent = "Local Ollama embeddings · CPU";
    $("index-consent-label").textContent = "Send the approved snapshot's indexed text to my local Ollama server";
  }
  $("index-build").elements.namedItem("consent").checked = false;
  const target = $("index-pin").value;
  $("build-index").disabled = !state.index_available || !target;
  const pinRows = target && target !== "__current__" ? indexRows(target) : [];
  $("index-view").replaceChildren(...pinRows.map((row) => card(recipeLabel(row), el("code", row.generation), details("Saved recipe", row.recipe ?? {provider: "hash", dimension: 32, vector_search: "exact"}))));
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
    rules: state.rulepacks.length ? `${state.rulepacks.length} pack(s)` : "No rule packs",
    models: configuredProviders().length ? `${configuredProviders().length} LLM provider(s)` : "Backends & LLM",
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
  options("job-source", sources, sources.length ? null : "No captured sources", prefer.source);
  options("induction-source", sources, sources.length ? null : "No captured sources", prefer.source);
  options("pin", state.pins.map((p) => [p.id, p.label]), "Current graph", prefer.pin);
  options("rule-pack", state.rulepacks.map((p) => [p.id, `${p.version} · ${p.rules.length} rules · ${p.release_version}`]), "Publish a pack first", prefer.pack);
  options("rule-pin", state.pins.map((p) => [p.id, p.label]), "Current graph", prefer.pin);
  const indexPinOptions = [
    ...state.pins.map((p) => [p.id, p.label]),
    ...(state.releases.length ? [["__current__", "Current graph (save snapshot & build)"]] : []),
  ];
  const preferredIndexPin = prefer.pin || pin() || state.pins[0]?.id || (state.releases.length ? "__current__" : "");
  options("index-pin", indexPinOptions, indexPinOptions.length ? null : "Publish a release first", preferredIndexPin);
  setIndexControls(prefer.generation);
  options("induction", state.induction.map((row) => [row.id, `${row.release_id ? "Released" : "Pending"} · ${row.id.slice(-8)}`]), null, prefer.induction);
  options("staged", [...state.proposals].reverse().map((p) => [p.id, `${sourceLabel(p.source_id)} · ${p.published ? "published" : (p.reviews.at(-1)?.status ?? "staged")} · ${p.id.slice(-8)}`]), null, prefer.proposal);
  $("samples").replaceChildren();
  for (const [sample, title] of Object.entries(state.samples)) {
    const button = tip(
      el("button", title),
      sample === "hound"
        ? "Captures the bundled pinned public-domain novel as 15 immutable chapter sources (Markdown, each within the capture budget), parses each into Document → Section → Chunk with exact byte spans, and loads Chapter 1 into the editor."
        : `Captures the bundled "${title}" sample as an immutable UTF-8 source revision, parses its document structure (Document → Section → Chunk), and loads it into the editor.`,
    );
    button.addEventListener("click", () => run(async () => {
      const source = await api(`/samples/${enc(sample)}`, {});
      const first = source.chapters ? await fetchSourceCached(source.chapters[0].id) : source;
      fillSourceDraft(first);
      await refresh({source: first.id, sourceRecord: first});
      if (source.chapters) return `${source.title}: captured ${source.chapters.length} chapter sources with byte-aligned chunks; loaded "${first.title}". Pick any chapter with the Captured source picker.`;
      return `Source ready: ${source.title}.`;
    }));
    $("samples").append(button);
  }
  updateChunks(Boolean(prefer.source));
  updateJobControls(Boolean(prefer.source));
  updateInductionChunks(Boolean(prefer.source));
  renderJobs(state.jobs);
  if (state.jobs?.live) pollJobs();
  showModelSettings();
  showWorkflowStatus();
  if (active === "sources" && prefer.sourceRecord) drawSource(prefer.sourceRecord);
  else await render();
}

const JOB_BUDGET_LIMIT = 65;
const LIVE_JOB_STATUSES = ["queued", "running", "stopping", "blocked", "aborting"];
let jobTimer = null;

function engineOptions(source) {
  const {capabilities, settings} = state.models;
  const configuredChat = chatProviders().map((item) => [
    `llm:${item.id}`,
    `JERE · ${item.name} (${item.kind} · ${item.chat_model})`,
  ]);
  return [
    ...(source?.sample && Object.hasOwn(state.samples, source.sample) ? [["jere", "JERE · scripted sample"]] : []),
    ...(capabilities.gliner ? [["gliner", "GLiNER2.5 · real CPU model"]] : []),
    ...(capabilities["gliner-relex"] ? [["gliner-relex", "GLiNER-Relex · real CPU model"]] : []),
    ...configuredChat,
    ...(capabilities.ollama && settings.ollama_model ? [["ollama", `JERE · local Ollama (${settings.ollama_model})`]] : []),
    ["lexical", "Lexical fixture"],
  ];
}

function unavailableChatProviderHints() {
  const caps = state?.models?.capabilities ?? {};
  const notes = [];
  for (const item of configuredProviders()) {
    if (!item.supports_chat) continue;
    if (!caps[item.kind]) {
      notes.push(`${item.name} is hidden because the ${item.kind} adapter is not installed (run: uv sync --extra ${item.kind}).`);
    } else if (!item.chat_model) {
      notes.push(`${item.name} is hidden because no chat model ID is set in Model settings.`);
    }
  }
  return notes;
}

function updateProposerHint() {
  const hint = $("proposer-hint");
  if (!hint) return;
  const notes = unavailableChatProviderHints();
  hint.hidden = !notes.length;
  hint.textContent = notes.join(" ");
}

function updateChunks(reset = false) {
  const source = state.sources.find((s) => s.id === $("extract-source").value);
  options("chunk", Array.from({length: source?.chunks ?? 0}, (_, i) => [String(i), passageLabel(source, i)]), null, reset ? "0" : undefined);
  options("engine", engineOptions(source), null, reset ? "" : undefined);
  updateProposerHint();
  if (reset) {
    $("share-passage").checked = false;
    $("share-context").checked = true;
  }
  updateModelConsent();
  updateSingleAutoApproveLabel();
}

function updateSingleAutoApproveLabel() {
  const auto = Boolean($("single-auto-approve")?.checked);
  const btn = $("stage-single");
  if (btn) btn.textContent = auto ? "Extract & publish passage" : "Stage proposal";
}

function updateModelConsent() {
  const selected = $("engine").value;
  const isLive = selected === "ollama" || selected.startsWith("llm:");
  $("extraction-consent").hidden = !isLive;
  $("share-passage").required = isLive;
  if (selected.startsWith("llm:")) {
    const provider = findProvider(selected.slice(4));
    $("share-passage-label").textContent = provider
      ? `Send this passage to ${provider.name} (${provider.base_url})`
      : "Send this passage to the selected LLM provider";
  } else if (selected === "ollama") {
    $("share-passage-label").textContent = "Send this passage to my local Ollama server";
  }
}

function jobEngineChoice() {
  const selected = $("job-engine").value;
  const isConfigured = selected.startsWith("llm:");
  return {
    engine: isConfigured ? "llm" : selected,
    provider_id: isConfigured ? selected.slice(4) : null,
    live: selected === "ollama" || isConfigured,
  };
}

function updateJobControls(reset = false) {
  const source = state.sources.find((s) => s.id === $("job-source").value);
  options("job-engine", engineOptions(source), null, reset ? "" : undefined);
  if (reset) {
    $("share-job").checked = false;
    $("share-job-context").checked = true;
  }
  updateJobConsent();
  const auto = Boolean($("job-auto-approve")?.checked);
  const passages = Math.min(source?.chunks ?? 0, JOB_BUDGET_LIMIT);
  if (reset || !$("job-budget").value || Number($("job-budget").value) > passages) $("job-budget").value = String(passages || 1);
  $("start-job").disabled = !passages;
  $("start-job").textContent = auto ? "Extract & publish every passage (job)" : "Stage every passage (job)";
  $("job-status").textContent = !passages
    ? "Capture a source to process all of its passages as a resumable job."
    : auto
      ? `The job processes ${source.chunks} passage(s) in reading order, at most ${Number($("job-budget").value)} per run, auto-approving and publishing each passage so later passages automatically receive progressive graph context. Stop and Resume work between passages.`
      : `The job stages ${source.chunks} passage(s) as separate proposals, at most ${Number($("job-budget").value)} per run. Nothing is approved or published until each proposal is reviewed; a stopped run resumes from the passages that have no staged proposal yet.`;
}

function updateJobConsent() {
  const selected = $("job-engine").value;
  const live = selected === "ollama" || selected.startsWith("llm:");
  $("job-consent").hidden = !live;
  $("share-job").required = live;
  const label = $("share-job-label");
  if (label) {
    if (selected.startsWith("llm:")) {
      const provider = findProvider(selected.slice(4));
      label.textContent = provider
        ? `Send every listed passage to ${provider.name} (${provider.base_url})`
        : "Send every listed passage to the selected LLM provider";
    } else if (selected === "ollama") {
      label.textContent = "Send every listed passage to my local Ollama server";
    }
  }
}

function proposerModelHint(report) {
  // Distinguish "the model abstained per-label" from "the gates dropped
  // candidates" (Refs #119/#149): relations_seen=0 with zero drop counters
  // means label shape or thresholds, not the pipeline, produced no edges.
  if (!report || report.abstained || typeof report.entities_seen !== "number") return "";
  if (report.entities_seen > 0 && report.relations_seen === 0) {
    const drops = (report.dropped_off_schema ?? 0) + (report.dropped_low_confidence ?? 0)
      + (report.dropped_dangling ?? 0) + (report.dropped_distant_sentence ?? 0)
      + (report.dropped_schema_mismatch ?? 0);
    if (!drops) {
      return " · the model proposed no raw relations — relation labels/thresholds, not pipeline gates, are the bottleneck";
    }
  }
  return "";
}

function passageResultCard(source, row) {
  const index = row.chunk ?? row.chunk_index ?? 0;
  if (!row.id) {
    return card(`${passageLabel(source, index)} · nothing staged`,
      el("p", row.report?.reason || "No candidates"),
      ...(row.failed ? [el("small", "The proposer failed on this passage. Earlier passages stay saved; resume retries this gap.")] : []));
  }
  if (row.recovered || !row.subject_span) {
    return card(`${passageLabel(source, index)} · proposal …${row.id.slice(-8)}`,
      el("p", "Reused the proposal already staged for this passage (stop/restart recovery; nothing was extracted twice)."));
  }
  const proposals = row.report?.linking?.proposals ?? [];
  const linkedCount = proposals.filter((item) => item.status === "linked" || item.status === "preserved").length;
  const ambiguousCount = proposals.filter((item) => item.status === "ambiguous").length;
  const linkInfo = proposals.length
    ? ` · ${linkedCount} linked${ambiguousCount ? ` · ${ambiguousCount} ambiguous` : ""}`
    : "";
  const statusLabel = row.published ? "published" : (row.reviews?.at(-1)?.status ?? "awaiting review");
  return card(`${passageLabel(source, index)} · proposal …${row.id.slice(-8)}`,
    el("p", `${row.entities.length} admitted entities · ${row.relations.length} admitted relations${linkInfo} · ${row.gaps.length} validation gaps · ${statusLabel}${proposerModelHint(row.report)}`),
    el("small", `Subject bytes ${row.subject_span.start}–${row.subject_span.end} (end exclusive)`));
}

function jobActivity(job) {
  const item = job.tasks?.find((task) => task.chunk === job.current_chunk);
  const stage = item?.progress?.stage?.replaceAll("-", " ");
  const attempt = item?.progress?.attempt_index;
  const started = Date.parse(item?.started_at ?? "");
  const elapsed = Number.isFinite(started) ? ` · ${Math.max(0, Math.floor((Date.now() - started) / 1000))}s elapsed` : "";
  return stage ? `${stage}${attempt ? ` · attempt ${attempt}/${item.progress.attempt_limit}` : ""}${elapsed}` : job.status;
}

function renderJobs(payload, preferred) {
  const jobs = payload?.jobs ?? state.jobs?.jobs ?? [];
  const live = jobs.filter((row) => LIVE_JOB_STATUSES.includes(row.status));
  const selected = preferred ?? $("recent-job").value;
  options("recent-job", jobs.map((row) => [row.id, `${row.source_title} · ${row.status} · ${row.id.slice(-8)}`]),
    jobs.length ? null : "No extraction jobs", jobs.some((row) => row.id === selected) ? selected : live[0]?.id);
  const job = jobs.find((row) => row.id === $("recent-job").value);
  $("recent-job").disabled = !jobs.length;
  const controllable = job && !job.legacy;
  $("stop-job").hidden = !controllable || !["queued", "running", "blocked"].includes(job.status);
  $("abort-job").hidden = !controllable || ["completed", "aborted", "aborting"].includes(job.status);
  $("abort-passage").hidden = !controllable || job.current_chunk == null
    || job.tasks?.find((task) => task.chunk === job.current_chunk)?.status !== "running";
  $("resume-job").hidden = !controllable || !["stopped", "failed"].includes(job.status);
  $("active-jobs").replaceChildren(...(live.length ? [
    el("p", `${live.filter((row) => row.current_chunk != null).length} / ${(payload ?? state.jobs)?.workers ?? 2} worker slots active`),
    ...live.map((row) => el("small", `${row.source_title} · …${row.id.slice(-8)} · ${row.processed}/${row.total} · ${jobActivity(row)}`)),
  ] : []));
  if (!job) {
    $("job-view").replaceChildren();
    return;
  }
  const source = state.sources.find((row) => row.id === job.source_id)
    ?? {id: job.source_id, title: job.source_title || "Removed source", chunks: job.total};
  const progress = el("progress");
  progress.max = String(job.total);
  progress.value = String(job.processed);
  progress.setAttribute("aria-label", `Extraction job progress: ${job.processed} of ${job.total} passages processed`);
  const counts = [`${job.processed} of ${job.total} passages processed`, `${job.staged} staged`];
  if (job.auto_approve) counts.push(`${job.published} published`);
  if (job.empty) counts.push(`${job.empty} without candidates`);
  if (job.failed) counts.push(`${job.failed} failed`);
  const provider = job.provider_id ? findProvider(job.provider_id)?.name ?? job.provider_id : null;
  const children = [
    progress,
    el("p", `${job.status.toUpperCase()} · ${counts.join(" · ")}`),
    ...(job.current_chunk == null ? [] : [el("p", `In flight: ${passageLabel(source, job.current_chunk)} · ${jobActivity(job)}`)]),
    el("small", `${job.engine}${provider ? ` · ${provider}` : ""} · ${job.auto_approve ? "auto-approve & publish in reading order" : "staged for explicit review"} · budget ${job.budget} passage(s) per run${job.consent_target ? ` · consent for ${job.consent_target} recorded ${job.consent_at}` : ""}`),
    ...(job.note ? [el("p", job.note)] : []),
    ...(job.error ? [el("p", `Run error: ${job.error}`)] : []),
    ...(job.pending?.length
      ? [el("small", `Not yet processed: ${job.pending.slice(0, 12).map((i) => `#${i + 1}`).join(", ")}${job.pending.length > 12 ? ` … (+${job.pending.length - 12} more)` : ""}`)]
      : []),
    ...(job.tasks ?? []).filter((task) => task.status === "blocked").slice(0, 8).map((task) =>
      el("small", `Passage ${task.chunk + 1} blocked: ${task.dependencies.filter((dep) => dep.state !== "succeeded" || (dep.requires_output && !dep.output_ref)).map((dep) => `…${dep.job_id.slice(-8)} ${dep.task_id} (${dep.state})`).join(", ")}`)),
    ...job.results.map((row) => passageResultCard(source, row)),
  ];
  $("job-view").replaceChildren(card(`Extraction job …${job.id.slice(-8)} · ${sourceLabel(job.source_id)}`, ...children));
}

async function paintJobs(preferred) {
  const payload = await api("/jobs");
  state.jobs = payload;
  renderJobs(payload, preferred);
  return payload;
}

function pollJobs() {
  if (jobTimer) return;
  jobTimer = setInterval(() => {
    paintJobs().then((payload) => {
      if (!payload.live) {
        clearInterval(jobTimer);
        jobTimer = null;
        refresh().catch(() => notice("Job finished, but the workspace view is busy; refresh shortly.", true));
      }
    }).catch(() => {});
  }, 1500);
}

function updateInductionChunks(reset = false) {
  const source = state.sources.find((s) => s.id === $("induction-source").value);
  const previous = reset ? [] : [...$("induction-chunks").selectedOptions].map((opt) => opt.value);
  options("induction-chunks", Array.from({length: source?.chunks ?? 0}, (_, i) => [String(i), passageLabel(source, i)]), null, "");
  for (const opt of $("induction-chunks").options) opt.selected = previous.length ? previous.includes(opt.value) : opt.value === "0";
  if (reset) $("share-induction").checked = false;
  const providerChoices = [
    ...chatProviders().map((item) => [`llm:${item.id}`, `${item.name} (${item.kind} · ${item.chat_model})`]),
    ...(state.models.capabilities.ollama && state.models.settings.ollama_model
      ? [["ollama", `Local Ollama (${state.models.settings.ollama_model})`]]
      : []),
  ];
  options("induction-provider", providerChoices, providerChoices.length ? null : "Configure a chat LLM provider in Model settings");
  updateInductionProviderState();
}

function updateInductionProviderState() {
  const source = state.sources.find((s) => s.id === $("induction-source").value);
  const selected = $("induction-provider").value;
  const enabled = Boolean(selected);
  $("suggest-live").disabled = !(enabled && source);
  if (selected.startsWith("llm:")) {
    const provider = findProvider(selected.slice(4));
    const label = provider ? `${provider.name} (${provider.base_url})` : "the selected LLM provider";
    $("share-induction-label").textContent = `Send these passages and the ontology vocabulary to ${label}`;
    $("suggest-live").textContent = provider ? `Suggest terms with ${provider.name}` : "Suggest terms with LLM";
  } else if (selected === "ollama") {
    $("share-induction-label").textContent = "Send these passages and the ontology vocabulary to my local Ollama server";
    $("suggest-live").textContent = "Suggest terms with Ollama";
  } else {
    $("share-induction-label").textContent = "Send these passages and the ontology vocabulary to the selected LLM provider";
    $("suggest-live").textContent = "Suggest terms with LLM";
  }
  $("induction-setup").textContent = enabled
    ? ""
    : "Configure a chat-capable LLM provider (OpenAI-compatible or Ollama) in Model settings to suggest terms from your own sources.";
}

function toggleProviderFormFields() {
  const kind = $("provider-kind").value;
  const form = $("provider-form");
  for (const node of form.querySelectorAll("[data-provider-kind]")) {
    const show = node.dataset.providerKind === kind;
    node.hidden = !show;
    for (const input of node.querySelectorAll("input, select")) input.disabled = !show;
  }
  form.elements.namedItem("base_url").placeholder = kind === "ollama"
    ? "http://127.0.0.1:11434"
    : "http://127.0.0.1:8080/v1 or https://api.openai.com/v1";
}

function showFetchedProviderModels(label, models) {
  const datalist = $("provider-models");
  datalist.replaceChildren(...models.map((m) => new Option(m.name, m.name)));
  options(
    "provider-model-picker",
    models.map((m) => [
      m.name,
      m.capabilities?.length ? `${m.name} (${m.capabilities.join(", ")})` : m.name,
    ]),
  );
  $("provider-fetched-models").hidden = !models.length;
  $("model-view").replaceChildren(details(`Models advertised by ${label}`, models));
  $("model-view").firstChild.open = true;
}

function resetProviderForm() {
  const form = $("provider-form");
  form.reset();
  form.elements.namedItem("id").readOnly = false;
  form.elements.namedItem("kind").value = "openai";
  form.elements.namedItem("timeout").value = "90";
  form.elements.namedItem("max_retries").value = "0";
  form.elements.namedItem("num_gpu").value = "0";
  form.elements.namedItem("keep_alive").value = "0";
  form.elements.namedItem("supports_chat").checked = true;
  form.elements.namedItem("supports_embeddings").checked = false;
  form.elements.namedItem("check_embedding_ctx_length").checked = false;
  form.elements.namedItem("api_key").placeholder = "Optional; leave blank to keep saved key";
  $("clear-api-key-row").hidden = true;
  $("provider-fetched-models").hidden = true;
  form.elements.namedItem("clear_api_key").checked = false;
  $("provider-form-title").textContent = "Add or update an LLM provider";
  toggleProviderFormFields();
}

function populateProviderForm(profile) {
  const form = $("provider-form");
  form.elements.namedItem("id").value = profile.id;
  form.elements.namedItem("id").readOnly = true;
  form.elements.namedItem("name").value = profile.name;
  form.elements.namedItem("kind").value = profile.kind;
  toggleProviderFormFields();
  form.elements.namedItem("base_url").value = profile.base_url;
  form.elements.namedItem("api_key").value = "";
  form.elements.namedItem("api_key").placeholder = profile.api_key_source === "environment"
    ? "Using OPENAI_API_KEY from environment; enter a key to override"
    : "Optional; leave blank to keep saved key";
  form.elements.namedItem("organization").value = profile.organization ?? "";
  form.elements.namedItem("chat_model").value = profile.chat_model ?? "";
  form.elements.namedItem("embedding_model").value = profile.embedding_model ?? "";
  form.elements.namedItem("timeout").value = String(profile.timeout ?? 90);
  form.elements.namedItem("max_retries").value = String(profile.max_retries ?? 0);
  form.elements.namedItem("num_gpu").value = profile.num_gpu == null ? "" : String(profile.num_gpu);
  form.elements.namedItem("keep_alive").value = profile.keep_alive == null ? "" : String(profile.keep_alive);
  form.elements.namedItem("supports_chat").checked = Boolean(profile.supports_chat);
  form.elements.namedItem("supports_embeddings").checked = Boolean(profile.supports_embeddings);
  form.elements.namedItem("check_embedding_ctx_length").checked = Boolean(profile.check_embedding_ctx_length);
  $("clear-api-key-row").hidden = profile.api_key_source !== "saved";
  form.elements.namedItem("clear_api_key").checked = false;
  $("provider-form-title").textContent = `Edit provider · ${profile.name}`;
  form.elements.namedItem("name").focus();
}

function renderProviders() {
  const caps = state.models.capabilities;
  $("provider-adapters-status").textContent = [
    `OpenAI-compatible adapter: ${caps.openai ? "installed" : "not installed (uv sync --extra openai)"}`,
    `Ollama adapter: ${caps.ollama ? "installed" : "not installed (uv sync --extra ollama)"}`,
  ].join(" · ");
  const list = $("provider-list");
  const providers = configuredProviders();
  if (!providers.length) {
    list.replaceChildren(el("p", "No named LLM providers configured yet. Add an OpenAI-compatible provider (such as local Strata) or Ollama below."));
    return;
  }
  list.replaceChildren(...providers.map((item) => {
    const keyBadge = item.api_key_source === "environment"
      ? ["API key from env (OPENAI_API_KEY)"]
      : item.has_api_key ? ["API key saved"] : [];
    const badges = [
      item.kind,
      ...(item.supports_chat ? ["chat"] : []),
      ...(item.supports_embeddings ? ["embeddings"] : []),
      ...keyBadge,
      ...(!caps[item.kind] ? [`missing ${item.kind} extra`] : []),
    ];
    const actions = el("div", null, "toolbar");
    const edit = tip(el("button", "Edit"), `Loads ${item.name}'s settings into the form below so you can change its URL, models, or API key.`);
    edit.type = "button";
    edit.addEventListener("click", () => populateProviderForm(item));
    const listModels = tip(el("button", "List models"), `Queries ${item.name}'s model catalog API (GET /models or GET /api/tags) without running inference.`);
    listModels.type = "button";
    listModels.addEventListener("click", () => run(async () => {
      const {models} = await api(`/models/providers/${enc(item.id)}/catalog`, {});
      showFetchedProviderModels(item.name, models);
      return `${models.length} model(s) listed from ${item.name}. No inference ran.`;
    }));
    const remove = tip(el("button", "Delete"), `Removes ${item.name} and its saved secret from this workspace.`);
    remove.type = "button";
    remove.addEventListener("click", () => run(async () => {
      await api(`/models/providers/${enc(item.id)}/delete`, {});
      if ($("provider-form").elements.namedItem("id").value === item.id) resetProviderForm();
      await refresh();
      return `Removed provider ${item.name}.`;
    }));
    actions.append(edit, listModels, remove);
    return card(
      `${item.name} (${item.id})`,
      el("code", item.base_url),
      el("small", badges.join(" · ")),
      el("p", `Chat: ${item.chat_model || "—"} · Embeddings: ${item.embedding_model || "—"}`),
      actions,
    );
  }));
}

function showModelSettings() {
  const {settings, capabilities, fields} = state.models;
  renderProviders();
  toggleProviderFormFields();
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
  const edit = tip(
    el("button", "Copy release into draft"),
    "Loads this release's verified Turtle and companion policy JSON into the editor so you can author a superseding immutable release.",
  );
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
      const extract = tip(
        el("button", "Select this passage for extraction"),
        "Opens 3 · Extract & review pre-targeted at this exact chunk's UTF-8 byte span.",
      );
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
  const linkingReport = p.report?.linking;
  const linkTargets = p.report?.link_targets ?? [];
  const targetById = new Map(linkTargets.map((item) => [item.entity_id, item]));
  const linkProposalByKey = new Map(
    (linkingReport?.proposals ?? []).map((item) => [item.local_key, item]),
  );
  const linkedTotal = p.entities.filter((item) => item.reuse_entity_id).length;
  const ambiguousTotal = (linkingReport?.proposals ?? []).filter(
    (item) => item.status === "ambiguous" && !p.entities.find((e) => e.local_key === item.local_key)?.reuse_entity_id,
  ).length;
  const linkSummary = linkingReport
    ? ` · ${linkedTotal} linked · ${ambiguousTotal} ambiguous · ${Math.max(0, p.entities.length - linkedTotal - ambiguousTotal)} new`
    : "";
  const passage = p.chunk_index == null ? null : `Chunk ${p.chunk_index + 1}`;
  output.append(card([sourceLabel(p.source_id), passage, chapterForSpan(p.subject_span), p.published ? "published" : status].filter(Boolean).join(" · "),
    el("blockquote", p.subject_text), stamp(p.snapshot),
    el("p", `${p.entities.length} admitted entities · ${p.relations.length} admitted relations · ${p.gaps.length} validation gaps${linkSummary}${proposerModelHint(p.report)}`),
    details("Proposer report and scoped context", p.report), details("Review history", p.reviews)));
  const candidates = new Map(p.entities.map((item) => [item.local_key, item.name]));
  const pickedEntities = new Map();
  const pickedRelations = new Map();
  const linkSelects = new Map();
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
  for (const item of p.entities) {
    const lp = linkProposalByKey.get(item.local_key);
    const currentTarget = item.reuse_entity_id ?? "";
    const targetInfo = currentTarget ? targetById.get(currentTarget) : null;
    const linkRow = el("div", null, "link-proposal-row");
    const badgeStatus = currentTarget
      ? (lp?.status === "preserved" ? "preserved" : "linked")
      : (lp?.status === "ambiguous" ? "ambiguous" : "new");
    const badgeLabel = currentTarget
      ? `Linked → ${targetInfo?.name || currentTarget}`
      : lp?.status === "ambiguous"
        ? `Ambiguous (${lp.candidates?.length ?? 0} candidates)`
        : "New entity";
    linkRow.append(el("span", badgeLabel, `link-pill link-pill-${badgeStatus}`));
    if (lp?.rationale) {
      const conf = lp.confidence ? ` · ${Math.round(lp.confidence * 100)}% (${lp.strategy})` : "";
      linkRow.append(el("small", `${lp.rationale}${conf}`));
    }
    const cardChildren = [linkRow, ...item.evidence.map(evidence)];
    if (status !== "approved" && (linkTargets.length || (lp?.candidates?.length ?? 0) || currentTarget)) {
      const linkLabel = el("label", "Canonical entity link", "link-select-label");
      const select = el("select");
      select.add(new Option("Create new canonical entity", ""));
      const added = new Set();
      for (const cand of lp?.candidates ?? []) {
        if (added.has(cand.entity_id)) continue;
        added.add(cand.entity_id);
        select.add(
          new Option(
            `Suggested (${Math.round(cand.score * 100)}%): ${cand.name} [${cand.class_id}] — ${cand.rationale}`,
            cand.entity_id,
          ),
        );
      }
      if (currentTarget && !added.has(currentTarget)) {
        added.add(currentTarget);
        select.add(new Option(`Existing: ${targetInfo?.name || currentTarget}`, currentTarget));
      }
      for (const target of linkTargets) {
        if (added.has(target.entity_id)) continue;
        if (target.class_id !== item.class_id) continue;
        added.add(target.entity_id);
        const aliasHint = target.aliases?.length > 1 ? ` (aliases: ${target.aliases.join(", ")})` : "";
        select.add(new Option(`Existing: ${target.name} [${target.class_id}]${aliasHint}`, target.entity_id));
      }
      select.value = currentTarget;
      linkSelects.set(item.local_key, {select, initial: currentTarget});
      linkLabel.append(select);
      cardChildren.push(linkLabel);
    }
    cardChildren.push(keep(item.local_key, pickedEntities));
    output.append(card(`${item.name} · ${item.class_id}${currentTarget ? " · linked" : ""}`, ...cardChildren));
  }
  for (const item of p.relations) output.append(card(`${candidates.get(item.subject_key)} → ${item.predicate_id} → ${candidates.get(item.object_key)}`, ...item.evidence.map(evidence), keep(item.local_key, pickedRelations)));
  if (p.gaps.length) output.append(details("Why proposals were not admitted", p.gaps));
  if (status !== "approved") {
    const form = el("form", null, "toolbar");
    const label = el("label", "Review rationale");
    const reason = el("input");
    reason.required = true;
    reason.maxLength = 1000;
    label.append(reason);
    const saveLinksBtn = tip(
      el("button", "Apply link changes"),
      "Applies your canonical-entity link overrides via apply_link_proposals() with verified exposure receipts before approval.",
    );
    saveLinksBtn.type = "button";
    saveLinksBtn.hidden = !linkSelects.size;
    saveLinksBtn.addEventListener("click", () => {
      const overrides = {};
      for (const [key, {select, initial}] of linkSelects) {
        if (select.value !== initial) overrides[key] = select.value || null;
      }
      if (!Object.keys(overrides).length) {
        notice("No entity link changes to apply.");
        return;
      }
      run(async () => {
        const updated = await api(`/proposals/${enc(p.id)}/links`, {links: overrides});
        await refresh({proposal: updated.id});
        return `Updated ${Object.keys(overrides).length} entity link(s). Review and approve to publish.`;
      });
    });
    const approve = tip(
      el("button", "Approve candidates"),
      "Records an auditable ReviewDecision(APPROVED) in the staging journal (staging.jsonl). Nothing is written to the graph until you publish.",
    );
    const reject = tip(
      el("button", "Reject proposal"),
      "Records an auditable ReviewDecision(REJECTED) in the staging journal. Rejected candidates are never written to the graph.",
    );
    reject.value = "rejected";
    approve.value = "approved";
    if (status === "rejected") reject.disabled = true;
    form.append(label, saveLinksBtn, approve, reject);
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
          const overrides = {};
          for (const [key, {select, initial}] of linkSelects) {
            if (select.value !== initial) overrides[key] = select.value || null;
          }
          if (Object.keys(overrides).length) {
            id = (await api(`/proposals/${enc(id)}/links`, {links: overrides})).id;
          }
          const chosen = (mapping) => [...mapping].filter(([, box]) => box.checked && !box.disabled).map(([key]) => key);
          const entity_keys = chosen(pickedEntities), relation_keys = chosen(pickedRelations);
          if (entity_keys.length !== p.entities.length || relation_keys.length !== p.relations.length) {
            id = (await api(`/proposals/${enc(id)}/selection`, {entity_keys, relation_keys})).id;
          }
        }
        await api(`/proposals/${enc(id)}/review`, {status: decision, rationale: reason.value});
        await refresh({proposal: id});
        return "Review recorded. No graph write has occurred.";
      });
    });
    output.append(form);
  } else {
    const button = tip(
      el("button", p.published ? "Retry publication (idempotent)" : "Publish approved candidates", "primary"),
      "Idempotently publishes the approved entities, independent relation supports, MENTIONS edges, and byte-span evidence into GestaltDB.",
    );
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
  const label = (id) => byId.get(id)?.heading || "Unheaded section";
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
  const tipText = path.includes("/unmerge")
    ? "Appends a reversible unmerge decision for this exact ReviewedSameAs version without modifying observed supports or historical snapshots."
    : "Retracts this single independent relation support at the current valid time while preserving other supports and saved snapshots.";
  form.append(label, tip(el("button", title), tipText));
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
    const classPalette = buildClassPalette(graph);
    if (graph.entities.length || (graph.structure?.nodes?.length ?? 0)) {
      output.append(mountGraphSourcesViz({graph, sources: state.sources, fetchSource: fetchSourceCached}));
    }
    showStructure(output, graph.structure, names);
    const grid = el("div", null, "grid");
    for (const item of graph.entities) {
      const classId = item.properties.class_id;
      const cls = classPalette.byId.get(classId);
      const typeRow = el("div", null, "viz-entity-type-row");
      const badge = el("span", cls?.name ?? classId, "viz-type-pill");
      if (cls?.color) {
        badge.style.borderColor = cls.color;
        badge.style.color = cls.color;
      }
      typeRow.append(badge, el("small", classId));
      grid.append(card(nameOf(item), typeRow,
        ...item.evidence_ids.filter((id) => quotes.has(id)).map((id) => evidence(quotes.get(id)))));
    }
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
  form.append(
    label,
    tip(
      el("button", "Publish reviewed release", "primary"),
      "Publishes approved induced classes and properties as a new immutable OntologyRelease superseding the previous one without altering old snapshot pins.",
    ),
  );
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
  if (!state) return;
  if (active === "ontology") await showOntology();
  if (active === "sources") await showSource();
  if (active === "review") showProposal();
  if (active === "graph") await showGraph();
  if (active === "evolve") showEvolution();
  if (active === "maintain") await showGraph(true);
  if (active === "rules") await showRulepacks();
}

function activatePane(button) {
  active = button.dataset.pane;
  for (const tab of document.querySelectorAll("[data-pane]")) tab === button ? tab.setAttribute("aria-current", button.classList.contains("configuration") ? "true" : "step") : tab.removeAttribute("aria-current");
  for (const pane of document.querySelectorAll(".pane")) {
    if (pane.id === "simple-workspace") continue;
    pane.hidden = pane.id !== active;
  }
}

for (const button of document.querySelectorAll("[data-pane]")) {
  button.addEventListener("click", () => run(async () => {
    activatePane(button);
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
action("template-drammar", "click", async () => {
  const preset = await api("/ontology/template/drammar");
  setTurtle(preset.text);
  $("base-iri").value = preset.base_iri;
  $("version").value = preset.version_hint || "v1";
  $("policy").value = JSON.stringify(preset.manifest, null, 2);
  $("traversal").value = "";
  $("supersedes").checked = false;
  $("draft-preview").replaceChildren();
  return "Drammar narrative ontology loaded with its verified manifest. Preview the mapped JSON, then publish it as an immutable release.";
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
action("induction-provider", "change", updateInductionProviderState);
action("staged", "change", showProposal);
action("induction", "change", showEvolution);
action("single-auto-approve", "change", updateSingleAutoApproveLabel);
action("job-auto-approve", "change", () => updateJobControls(false));
action("propose", "submit", async () => {
  const selected = $("engine").value;
  const isConfigured = selected.startsWith("llm:");
  const live = selected === "ollama" || isConfigured;
  const autoApprove = Boolean($("single-auto-approve")?.checked);
  const p = await api("/proposals", {
    source_id: $("extract-source").value,
    activation: activation(),
    chunk: Number($("chunk").value),
    engine: isConfigured ? "llm" : selected,
    provider_id: isConfigured ? selected.slice(4) : null,
    consent: live && $("share-passage").checked,
    share_context: live && $("share-context").checked,
    auto_approve: autoApprove,
  });
  $("share-passage").checked = false;
  await refresh({proposal: p.id});
  if (!p.id) return `Nothing staged: ${p.report.reason || "no candidates"}.`;
  return p.published
    ? "Extracted, auto-approved, and published to the graph. Open Graph & search to inspect."
    : "Staged for human review. No candidates have been published.";
});
action("job-source", "change", () => updateJobControls(true));
action("recent-job", "change", () => renderJobs());
action("job-engine", "change", updateJobConsent);
action("start-job", "click", async () => {
  const source = state.sources.find((row) => row.id === $("job-source").value);
  if (!source) throw new Error("Choose a captured source to run an extraction job over its passages");
  const {engine, provider_id, live} = jobEngineChoice();
  const job = await api("/jobs/extract", {
    source_id: source.id,
    chunks: null,
    activation: activation(),
    engine,
    provider_id,
    consent: live && $("share-job").checked,
    share_context: live && $("share-job-context").checked,
    auto_approve: Boolean($("job-auto-approve")?.checked),
    budget: Number($("job-budget").value) || null,
  });
  $("share-job").checked = false;
  await paintJobs(job.id);
  pollJobs();
  return `Extraction job …${job.id.slice(-8)} started over ${job.total} passage(s), at most ${job.budget} per run. Follow the progress bar; Stop is honored between passages.`;
});
action("stop-job", "click", async () => {
  const current = (state.jobs?.jobs ?? []).find((row) => row.id === $("recent-job").value);
  if (!current) throw new Error("No extraction job is running");
  await api(`/jobs/${enc(current.id)}/stop`, {});
  await paintJobs();
  pollJobs();
  return "Stop requested: the in-flight passage finishes first, then the job pauses. Resume continues where it left off.";
});
action("abort-job", "click", async () => {
  const id = $("recent-job").value;
  if (!id || !window.confirm("Abort this job? Saved proposals stay. This does not confirm provider cancellation.")) return;
  await api(`/jobs/${enc(id)}/abort`, {});
  await paintJobs(id);
  pollJobs();
  return "Abort requested for the selected job.";
});
action("abort-passage", "click", async () => {
  const job = (state.jobs?.jobs ?? []).find((row) => row.id === $("recent-job").value);
  if (!job || job.current_chunk == null || !window.confirm(`Abort passage ${job.current_chunk + 1}?`)) return;
  const task = job.tasks.find((item) => item.chunk === job.current_chunk);
  await api(`/jobs/${enc(job.id)}/tasks/${enc(task.id)}/abort`, {});
  await paintJobs(job.id);
  return "Abort requested for the current passage.";
});
action("resume-job", "click", async () => {
  const paused = (state.jobs?.jobs ?? []).find((row) => row.id === $("recent-job").value);
  if (!paused) throw new Error("No stopped or failed extraction job to resume");
  const live = paused.engine === "ollama" || paused.engine === "llm";
  const consent = live && window.confirm(`Send the remaining passages of ${paused.source_title} to ${paused.consent_target}${paused.share_context ? " with approved graph context" : ""}?`);
  if (live && !consent) return "Resume cancelled. No passages were sent.";
  const job = await api(`/jobs/${enc(paused.id)}/resume`, {consent});
  await paintJobs();
  pollJobs();
  return `Resumed job …${job.id.slice(-8)}: passages that already have a staged proposal are not re-extracted; failed gaps are retried.`;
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
  if (pin()) $("index-pin").value = pin();
  setIndexControls();
  showWorkflowStatus();
  await showGraph();
});
$("open-index").addEventListener("click", () => document.querySelector('[data-pane="index-config"]').click());
$("open-models").addEventListener("click", () => document.querySelector('[data-pane="models"]').click());
$("open-index-search").addEventListener("click", () => document.querySelector('[data-pane="graph"]').click());
action("index-pin", "change", updateIndexBuild);
action("embedding-provider", "change", () => {
  const selected = $("embedding-provider").value;
  if (selected.startsWith("provider:")) {
    const provider = findProvider(selected.slice(9));
    $("index-build").elements.namedItem("model").value = provider?.embedding_model ?? "";
  }
  updateIndexBuild();
});
action("search-mode", "change", updateSearchMode);
action("generation", "change", updateSearchMode);
action("index-build", "submit", async (event) => {
  let selected = $("index-pin").value;
  const {dimension, port, consent, provider, ...data} = formData(event.target);
  $("index-build").elements.namedItem("consent").checked = false;
  if (selected === "__current__") {
    const release = activation() ? state.releases.find((r) => r.id === activation()) : state.releases[0];
    const label = `Snapshot ${state.pins.length + 1}${release ? ` (${release.version})` : ""}`;
    const saved = await api("/pins", {label, activation: activation()});
    selected = saved.id;
  }
  const parsedDimension = dimension !== "" && dimension != null ? Number(dimension) : null;
  let payload;
  if (provider.startsWith("provider:")) {
    const configured = findProvider(provider.slice(9));
    if (!configured) throw new Error("Selected embedding provider no longer exists");
    payload = {
      ...data,
      provider: configured.kind,
      provider_id: configured.id,
      ...(parsedDimension != null ? {dimension: parsedDimension} : {}),
      consent: !!consent,
    };
  } else {
    payload = {
      ...data,
      provider,
      ...(parsedDimension != null ? {dimension: parsedDimension} : {}),
      ...(port ? {port: Number(port), consent: !!consent} : {}),
    };
  }
  const row = await api(`/pins/${enc(selected)}/index`, payload);
  $("search-view").replaceChildren();
  $("reason-pin-view").replaceChildren();
  await refresh({pin: selected, generation: row.generation});
  $("search-mode").value = "hybrid";
  updateSearchMode();
  return `Snapshot index ready (${recipeLabel(row)}). Open Graph & search to compare rankings.`;
});
function formatScore(value) {
  return typeof value === "number" && Number.isFinite(value) ? value.toFixed(2) : "—";
}

function scoreTierClass(score) {
  if (typeof score !== "number") return "search-score-low";
  if (score >= 0.75) return "search-score-high";
  if (score >= 0.45) return "search-score-mid";
  return "search-score-low";
}

function renderSearchResultItem(item, index) {
  const kindLabels = {relation: "Relation", chunk: "Passage", entity: "Entity", derived: "Derived"};
  const row = el("details", null, "search-item");
  row.dataset.kind = item.kind;
  const summary = el("summary", null, "search-item-summary");
  const rank = el("span", `#${index + 1}`, "search-rank");
  const kind = el("span", kindLabels[item.kind] ?? item.kind, `search-kind search-kind-${item.kind}`);
  const title = el("span", item.title || item.record_id, "search-title");
  title.title = item.title || item.record_id;
  const hopLabel = item.kind === "derived"
    ? "Inferred"
    : item.hop === 0
      ? (item.corroborated ? "Direct ★" : "Direct")
      : `${item.hop}-hop`;
  const hop = el("span", hopLabel, "search-hop");
  const scoreBadge = el("span", formatScore(item.score), `search-score ${scoreTierClass(item.score)}`);
  scoreBadge.title = item.raw_score != null
    ? `Relevance ${item.score.toFixed(4)} (backend raw score: ${item.raw_score.toFixed(4)})`
    : `Relevance ${item.score.toFixed(4)} (${item.match_source})`;
  summary.append(rank, kind, title, hop, scoreBadge);

  const body = el("div", null, "search-item-body");
  const meta = el("div", null, "search-item-meta");
  meta.append(
    el("span", item.subtitle || item.kind),
    el("span", `Source: ${item.match_source}`),
    el("span", `ID: ${item.record_id}`),
  );
  if (item.raw_score != null) meta.append(el("span", `Raw score: ${item.raw_score.toFixed(4)}`));
  body.append(meta);
  if (item.kind === "chunk" && item.details?.text && item.details.text !== item.title) {
    body.append(el("blockquote", item.details.text));
  }
  const cites = item.citations ?? [];
  if (cites.length) {
    for (const cite of cites) body.append(evidence(cite));
  } else {
    body.append(el("small", "No separate span citation attached to this record."));
  }
  row.append(summary, body);
  return row;
}

function renderSearchResults(result) {
  const output = $("search-view");
  const wrapper = el("article", null, "card search-card");
  const header = el("div", null, "search-header");
  header.append(
    el("h3", `Search · ${result.status} · ${result.release}`),
    stamp(result.snapshot),
  );
  const modeLine = el(
    "p",
    result.generation ? `Indexed generation ${result.generation} · ${recipeLabel(result)}` : "Reference search",
    "search-meta-line",
  );
  const ranked = Array.isArray(result.ranked_results) ? result.ranked_results : [];
  const matchedExtras = [
    result.matched_entity_ids?.length ? `${result.matched_entity_ids.length} matched entities` : null,
    result.matched_relation_ids?.length ? `${result.matched_relation_ids.length} matched relations` : null,
  ].filter(Boolean);
  const matchedSummary = matchedExtras.length ? ` · ${matchedExtras.join(" · ")}` : "";
  const stats = el(
    "p",
    `${ranked.length} ranked item(s) · ${result.chunk_ids.length} matched passages${matchedSummary} · ${result.traversed.length} observed edges · ${result.derived.length} derived edges`,
    "search-meta-line",
  );
  wrapper.append(header, modeLine, stats);

  if (ranked.length) {
    const counts = {all: ranked.length, relation: 0, chunk: 0, entity: 0, derived: 0};
    for (const item of ranked) counts[item.kind] = (counts[item.kind] ?? 0) + 1;
    const filters = el("div", null, "search-filters");
    const listBox = el("div", null, "search-results-list");
    listBox.setAttribute("role", "region");
    listBox.setAttribute("aria-label", "Ranked search results");
    const rows = ranked.map((item, idx) => renderSearchResultItem(item, idx));
    listBox.append(...rows);

    const filterDefs = [
      ["all", "All"],
      ["relation", "Relations"],
      ["chunk", "Passages"],
      ["entity", "Entities"],
      ["derived", "Derived"],
    ];
    for (const [key, label] of filterDefs) {
      if (key !== "all" && !counts[key]) continue;
      const btn = tip(
        el("button", `${label} (${counts[key]})`, "search-filter-btn"),
        key === "all"
          ? "Show all ranked relations, passages, entities, and derived facts."
          : `Filter the scrollable results list to only ${label.toLowerCase()}.`,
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
  } else if (result.citations?.length) {
    const listBox = el("div", null, "search-results-list");
    for (const cite of result.citations) listBox.append(evidence(cite));
    wrapper.append(listBox);
  } else {
    wrapper.append(el("p", "No matching passages, entities, or relations found for this query.", "search-empty"));
  }

  const footer = el("div", null, "search-footer-details");
  footer.append(
    details(`Observed edges (${result.traversed.length})`, result.traversed),
    details(`Derived edges (${result.derived.length})`, result.derived),
    details(`Read status & gaps (${result.gaps.length})`, result.gaps),
  );
  wrapper.append(footer);
  output.replaceChildren(wrapper);
}

action("search", "submit", async (e) => {
  const data = formData(e.target);
  $("search").elements.namedItem("consent").checked = false;
  const result = await api("/retrieve", {query: data.query, mode: data.mode, include_inferred: !!data.include_inferred, activation: activation(), pin: pin(),
    generation: data.mode === "reference" ? null : data.generation, consent: !!data.consent,
    top_k: Number(data.top_k), max_hops: Number(data.max_hops), max_fanout: Number(data.max_fanout),
    candidate_k: data.mode === "hybrid" && data.candidate_k ? Number(data.candidate_k) : null});
  renderSearchResults(result);
});
action("induce", "click", async () => {
  const source = await api("/samples/method", {});
  const record = await api(`/induction/${enc(source.id)}`, {});
  await refresh({induction: record.id});
  return "Grounded terms staged. The active release is unchanged.";
});
action("induce-live", "submit", async () => {
  const selected = $("induction-provider").value;
  const isConfigured = selected.startsWith("llm:");
  const result = await api(`/induction/${enc($("induction-source").value)}`, {
    engine: isConfigured ? "llm" : "ollama",
    provider_id: isConfigured ? selected.slice(4) : null,
    consent: $("share-induction").checked,
    brief: $("induction-brief").value,
    chunks: [...$("induction-chunks").selectedOptions].map((opt) => Number(opt.value)),
  });
  $("share-induction").checked = false;
  if (!result.id) return `Nothing staged: ${result.reason}.`;
  await refresh({induction: result.id});
  return "Grounded terms staged from your source. The active release is unchanged.";
});
$("provider-kind").addEventListener("change", toggleProviderFormFields);
$("provider-reset").addEventListener("click", resetProviderForm);
$("provider-use-chat").addEventListener("click", () => {
  const chosen = $("provider-model-picker").value;
  if (!chosen) return;
  const form = $("provider-form");
  form.elements.namedItem("chat_model").value = chosen;
  form.elements.namedItem("supports_chat").checked = true;
  notice(`Selected ${chosen} as chat model. Save the provider to apply.`);
});
$("provider-use-embedding").addEventListener("click", () => {
  const chosen = $("provider-model-picker").value;
  if (!chosen) return;
  const form = $("provider-form");
  form.elements.namedItem("embedding_model").value = chosen;
  form.elements.namedItem("supports_embeddings").checked = true;
  notice(`Selected ${chosen} as embedding model. Save the provider to apply.`);
});
action("provider-fetch-models", "click", async () => {
  const form = $("provider-form");
  const baseUrl = form.elements.namedItem("base_url").value.trim();
  if (!baseUrl) throw new Error("Enter a Base URL before fetching models");
  const kind = form.elements.namedItem("kind").value;
  const idInput = form.elements.namedItem("id");
  const apiKey = form.elements.namedItem("api_key").value;
  const organization = form.elements.namedItem("organization").value.trim();
  const label = form.elements.namedItem("name").value.trim() || baseUrl;
  const {models} = await api("/models/providers/catalog", {
    kind,
    base_url: baseUrl,
    api_key: kind === "openai" && apiKey ? apiKey : null,
    organization: kind === "openai" && organization ? organization : null,
    provider_id: idInput.readOnly && idInput.value.trim() ? idInput.value.trim() : null,
  });
  showFetchedProviderModels(label, models);
  return `${models.length} model(s) fetched from ${label}. Choose a model above, then save the provider.`;
});
action("provider-form", "submit", async (e) => {
  const form = e.target;
  const kind = form.elements.namedItem("kind").value;
  const apiKey = form.elements.namedItem("api_key").value;
  const payload = {
    id: form.elements.namedItem("id").value.trim(),
    name: form.elements.namedItem("name").value.trim(),
    kind,
    base_url: form.elements.namedItem("base_url").value.trim(),
    chat_model: form.elements.namedItem("chat_model").value.trim(),
    embedding_model: form.elements.namedItem("embedding_model").value.trim(),
    supports_chat: form.elements.namedItem("supports_chat").checked,
    supports_embeddings: form.elements.namedItem("supports_embeddings").checked,
    timeout: Number(form.elements.namedItem("timeout").value),
    organization: kind === "openai" ? (form.elements.namedItem("organization").value.trim() || null) : null,
    max_retries: kind === "openai" ? Number(form.elements.namedItem("max_retries").value) : 0,
    check_embedding_ctx_length: kind === "openai" ? form.elements.namedItem("check_embedding_ctx_length").checked : false,
    num_gpu: kind === "ollama" && form.elements.namedItem("num_gpu").value !== "" ? Number(form.elements.namedItem("num_gpu").value) : 0,
    keep_alive: kind === "ollama" && form.elements.namedItem("keep_alive").value !== "" ? Number(form.elements.namedItem("keep_alive").value) : 0,
    api_key: kind === "openai" && apiKey ? apiKey : null,
    clear_api_key: form.elements.namedItem("clear_api_key").checked,
  };
  const saved = await api("/models/providers", payload);
  resetProviderForm();
  await refresh();
  return `Saved provider ${saved.name} (${saved.kind}). No server was contacted.`;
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

const ruleTerm = (value) => value && typeof value === "object"
  ? (value.variable !== undefined ? `?${value.variable}` : JSON.stringify(value.value))
  : value;
const ruleAtom = (atom) => `${ruleTerm(atom.subject)} ${atom.predicate} ${ruleTerm(atom.object)}`;
const ruleText = (rule) => `${ruleAtom(rule.head)}  ⇐  ${rule.body.map(ruleAtom).join("  ∧  ")}`;
function codeDetails(title, text) {
  const node = el("details");
  node.append(el("summary", title), el("pre", text));
  return node;
}

async function showRulepacks() {
  const data = await api("/rules");
  const presetView = $("preset-view");
  presetView.replaceChildren();
  for (const preset of data.presets) {
    const publish = tip(
      el("button", "Publish preset"),
      `Publishes the bundled ${preset.version} pack (${preset.rules.length} Horn rules) as an immutable RulePack bound to the working release.`,
    );
    publish.addEventListener("click", () => run(async () => {
      const pack = await api("/rules", {preset: preset.id, activation: activation()});
      await refresh({pack: pack.id});
      return `Published ${pack.version} (${pack.rules.length} rules) against release ${pack.release_version}.`;
    }));
    presetView.append(card(preset.version, el("p", preset.note),
      codeDetails(`${preset.rules.length} Horn rules`, preset.rules.map(ruleText).join("\n")), publish));
  }
  const packView = $("pack-view");
  packView.replaceChildren();
  if (!data.packs.length) {
    packView.append(el("p", "No rule packs published yet."));
    return;
  }
  for (const pack of data.packs) {
    const use = tip(
      el("button", "Select pack"),
      "Selects this pack for evaluation at the read point chosen in the form.",
    );
    use.addEventListener("click", () => {
      $("rule-pack").value = pack.id;
      $("rule-pack").focus();
    });
    packView.append(card(`${pack.version} · release ${pack.release_version}`,
      el("small", `${pack.rules.length} rules · fingerprint ${pack.fingerprint.slice(0, 16)}…${pack.preset ? ` · from preset ${pack.preset}` : " · hand-authored"}`),
      codeDetails(`${pack.rules.length} Horn rules`, pack.rules.map(ruleText).join("\n")), use));
  }
}

async function openInSources(span) {
  const select = $("source-view-select");
  if (![...select.options].some((option) => option.value === span.revision_id))
    return "The cited revision is no longer listed in the Sources reader.";
  const source = await api(`/sources/${enc(span.revision_id)}`);
  select.value = span.revision_id;
  activatePane(document.querySelector('[data-pane="sources"]'));
  drawSource(source);
  for (const box of $("source-view").querySelectorAll("details")) {
    const match = box.querySelector("summary")?.textContent.match(/bytes (\d+)–(\d+)/);
    if (match && Number(match[1]) <= span.start && span.end <= Number(match[2])) {
      box.open = true;
      box.querySelector("summary").focus({preventScroll: true});
      box.scrollIntoView({block: "center", behavior: "smooth"});
      return `Opened the source passage containing bytes ${span.start}–${span.end}.`;
    }
  }
  const full = $("source-view").querySelector("details");
  full.open = true;
  full.querySelector("summary").focus();
  return `Opened the captured revision; the citation crosses passage boundaries.`;
}

function factCard(item, name) {
  const fact = item.fact;
  const root = item.steps.find(({conclusion}) => conclusion.subject === fact.subject
    && conclusion.predicate === fact.predicate && conclusion.object === fact.object);
  const box = card(`${name(fact.subject)} → ${fact.predicate} → ${name(fact.object)}`);
  box.querySelector("h3").append(
    root ? el("span", root.rule_id.startsWith("rule-pack:") ? "Derived by rule pack" : "Native entailment",
      `badge ${root.rule_id.startsWith("rule-pack:") ? "rule" : "native"}`) : el("span", "Proof incomplete", "badge"),
  );
  box.append(el("small", `${item.steps.length} proof step(s) · ${item.leaves.length} supporting record(s)`));
  if (item.steps.length) {
    const proof = el("details");
    proof.append(el("summary", "Proof tree"),
      ...item.steps.map((step) => el("p", `${step.rule_id} proves ${ruleAtom(step.conclusion)} from ${step.premises.map(ruleAtom).join("  ∧  ")}`)));
    box.append(proof);
  }
  for (const leaf of item.leaves) {
    const leafBox = el("details");
    leafBox.append(el("summary", `Support · ${ruleAtom(leaf.fact)} · record ${leaf.record_id.slice(0, 16)}…`));
    if (leaf.citations.length) {
      for (const cite of leaf.citations) {
        const cited = evidence(cite);
        const jump = tip(
          el("button", "Open in Sources"),
          "Switches the Sources pane reader to the cited revision and expands the passage containing these exact bytes.",
        );
        jump.addEventListener("click", () => run(() => openInSources(cite.span)));
        cited.append(jump);
        leafBox.append(cited);
      }
    } else {
      leafBox.append(el("p", "No citation reachable for this support."));
    }
    box.append(leafBox);
  }
  if (item.gaps.length) box.append(details("Proof gaps", item.gaps));
  return box;
}

async function evaluateRules() {
  const pack = $("rule-pack").value;
  if (!pack) return "Publish a rule pack first.";
  const query = new URLSearchParams();
  const pin = $("rule-pin").value;
  if (pin) query.set("pin", pin);
  const predicate = $("rule-predicate").value.trim();
  if (predicate) query.set("predicate", predicate);
  if ($("rule-equality").checked) query.set("equality", "on");
  const view = $("rule-report");
  view.replaceChildren();
  const report = await api(`/rules/${enc(pack)}/evaluate?${query}`, {});
  const name = (id) => id;
  const summary = card(`Rule pack ${report.pack.version} · ${report.complete ? "complete" : "partial"}`,
    el("small", `release ${report.release} · ${report.inferred.length} derived fact(s) · ${report.uncited} without citations · ${report.gaps.length} gap(s)`),
    el("small", `snapshot ${report.snapshot.snapshot_id.slice(0, 16)}… at ${report.snapshot.point.valid_time}`));
  view.append(summary);
  if (report.equality) view.append(card("Reviewed equality", ...equalityCards(report.equality, name),
    ...(report.equality.gaps.length ? [details("Equality gaps", report.equality.gaps)] : [])));
  for (const item of report.inferred) view.append(factCard(item, name));
  if (report.gaps.length) view.append(details("Gaps", report.gaps));
  return `Evaluated ${report.pack.version}: ${report.inferred.length} derived fact(s) at ${report.snapshot.point.valid_time}.`;
}

action("rule-form", "submit", async () => {
  const rules = JSON.parse($("rule-json").value || "[]");
  const pack = await api("/rules", {version: $("rule-version").value.trim(), rules, activation: activation()});
  $("rule-version").value = "";
  $("rule-json").value = "";
  await refresh({pack: pack.id});
  return `Published ${pack.version} (${pack.rules.length} rules) against release ${pack.release_version}.`;
});
action("evaluate-rules", "submit", evaluateRules);
action("full-reset", "click", async () => {
  const ok = window.confirm(
    "Full reset: delete all extracted entities, relations, staged proposals, captured sources, saved pins, LanceDB indexes, and ontology releases from this workspace?\n\nConfigured LLM providers, saved API keys, and model settings will be kept.",
  );
  if (!ok) return "Reset cancelled.";
  await api("/workspace/reset", {confirm: true});
  sourceCache.clear();
  if (jobTimer) {
    clearInterval(jobTimer);
    jobTimer = null;
  }
  for (const id of ["draft-preview", "ontology-view", "source-view", "proposal-view", "graph-view", "search-view", "reason-pin-view", "evolution-view", "maintenance-view", "reason-view", "index-view", "job-view", "preset-view", "pack-view", "rule-report"]) {
    $(id).replaceChildren();
  }
  simpleWorkflow.clearViews();
  await refresh();
  await simpleWorkflow.refreshIfActive();
  setTurtle(state.turtle_template.text);
  $("base-iri").value = state.turtle_template.base_iri;
  $("traversal").value = state.turtle_template.traversal.join(", ");
  return "Workspace reset complete. All extracted entities, relations, and legacy records were cleared; LLM providers and model settings were kept.";
});

function formatLogTimestamp(iso) {
  if (!iso) return "";
  const idx = iso.indexOf("T");
  const timePart = idx >= 0 ? iso.slice(idx + 1) : iso;
  return timePart.replace(/\+00:00$|Z$/, "");
}

function renderLogs(data) {
  $("logs-level-badge").textContent = data.level || "INFO";
  $("logs-count-badge").textContent = `${data.total ?? data.entries.length} ${(data.total ?? data.entries.length) === 1 ? "entry" : "entries"}`;
  const levelSelect = $("log-level");
  if (levelSelect && [...levelSelect.options].some((o) => o.value === data.level)) {
    levelSelect.value = data.level;
  }
  const stageSelect = $("log-stage");
  if (stageSelect) {
    const wanted = stageSelect.value;
    const stages = data.stages || [];
    stageSelect.replaceChildren(new Option("All stages", ""));
    for (const st of stages) stageSelect.add(new Option(st, st));
    if ([...stageSelect.options].some((o) => o.value === wanted)) {
      stageSelect.value = wanted;
    }
  }
  const container = $("log-entries");
  if (!container) return;
  if (!data.entries.length) {
    container.replaceChildren(el("div", "No log entries match the current filter.", "log-empty"));
    return;
  }
  const rows = data.entries.map((entry) => {
    const row = el("div", null, `log-row log-level-${(entry.level || "INFO").toLowerCase()}`);
    row.append(
      el("span", formatLogTimestamp(entry.timestamp), "log-ts"),
      el("span", entry.level, `log-lvl log-lvl-${(entry.level || "INFO").toLowerCase()}`),
      el("span", `[${entry.stage || "general"}]`, "log-stage"),
      el("span", entry.message, "log-msg"),
    );
    const ctxEntries = Object.entries(entry.context || {}).filter(([, val]) => val !== "" && val != null);
    if (ctxEntries.length) {
      row.append(el("span", ctxEntries.map(([k, v]) => `${k}=${v}`).join(" "), "log-ctx"));
    }
    return row;
  });
  container.replaceChildren(...rows);
  container.scrollTop = container.scrollHeight;
}

async function loadLogs({quiet = false} = {}) {
  try {
    const drawer = $("logs-drawer");
    const stage = $("log-stage")?.value || "";
    const params = new URLSearchParams({limit: drawer?.open ? "250" : "1"});
    if (stage && drawer?.open) params.set("stage", stage);
    const data = await api(`/logs?${params}`);
    if (drawer?.open) {
      renderLogs(data);
    } else {
      $("logs-level-badge").textContent = data.level || "INFO";
      $("logs-count-badge").textContent = `${data.total ?? 0} ${(data.total ?? 0) === 1 ? "entry" : "entries"}`;
    }
  } catch (error) {
    if (!quiet) notice(error.message, true);
  }
}

$("logs-drawer").addEventListener("toggle", () => {
  if ($("logs-drawer").open) loadLogs({quiet: true});
});
$("log-stage").addEventListener("change", () => loadLogs({quiet: false}));
$("log-level").addEventListener("change", () => {
  const nextLevel = $("log-level").value;
  run(async () => {
    const res = await api("/logs/level", {level: nextLevel});
    await loadLogs({quiet: true});
    return `Backend log level set to ${res.level}.`;
  });
});
$("logs-refresh").addEventListener("click", () => loadLogs({quiet: false}));
$("logs-clear").addEventListener("click", () => {
  run(async () => {
    const res = await api("/logs/clear", {});
    await loadLogs({quiet: true});
    return `Cleared ${res.cleared} buffered log entries.`;
  });
});

const simpleWorkflow = initSimpleWorkflow({
  api,
  run,
  openModels: () => document.querySelector('[data-pane="models"]').click(),
});

run(async () => {
  await refresh();
  setTurtle(state.turtle_template.text);
  $("base-iri").value = state.turtle_template.base_iri;
  $("traversal").value = state.turtle_template.traversal.join(", ");
  return state.releases.length ? "Workspace restored." : "Start by publishing the observatory ontology.";
});
