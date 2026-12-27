import { useEffect, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  Cpu,
  KeyRound,
  Loader2,
  Plus,
  RefreshCw,
  Save,
  Server,
  Sliders,
  Trash2,
} from "lucide-react";
import type {
  ModelCatalogItem,
  ProviderKind,
  ProviderProfileView,
  SimpleState,
} from "../../api/types";
import {
  useCheckDocling,
  useDeleteProvider,
  useDiscoverProviderCatalog,
  useModelsState,
  useProbeProviderCatalog,
  useSaveModelSettings,
  useSaveProvider,
} from "../../api/queries";
import { cn } from "../../lib/utils";

interface SettingsPageProps {
  state: SimpleState;
}

function modelItemName(item: ModelCatalogItem): string {
  return String(item.id ?? item.name ?? item.model ?? "");
}

function slugifyId(raw: string): string {
  const slug = raw
    .toLowerCase()
    .replace(/[^a-z0-9._-]+/g, "-")
    .replace(/^[^a-z0-9]+|[-_.]+$/g, "");
  return slug.slice(0, 60) || "provider";
}

export function SettingsPage({ state }: SettingsPageProps) {
  const modelsQuery = useModelsState();
  const saveProviderMutation = useSaveProvider();
  const deleteProviderMutation = useDeleteProvider();
  const probeCatalogMutation = useProbeProviderCatalog();
  const discoverCatalogMutation = useDiscoverProviderCatalog();
  const saveSettingsMutation = useSaveModelSettings();
  const checkDoclingMutation = useCheckDocling();

  // Provider editor form state
  const [editingId, setEditingId] = useState<string | null>(null);
  const [providerId, setProviderId] = useState("openai-custom");
  const [name, setName] = useState("OpenAI-Compatible");
  const [kind, setKind] = useState<ProviderKind>("openai");
  const [baseUrl, setBaseUrl] = useState("https://api.openai.com/v1");
  const [organization, setOrganization] = useState("");
  const [chatModel, setChatModel] = useState("gpt-4.1-mini");
  const [embeddingModel, setEmbeddingModel] = useState("text-embedding-3-small");
  const [supportsChat, setSupportsChat] = useState(true);
  const [supportsEmbeddings, setSupportsEmbeddings] = useState(false);
  const [apiKey, setApiKey] = useState("");
  const [useEnvKey, setUseEnvKey] = useState(false);
  const [clearApiKey, setClearApiKey] = useState(false);
  const [probedModels, setProbedModels] = useState<string[]>([]);

  // JERE & local extractor settings state
  const [jereMaxChars, setJereMaxChars] = useState(4000);
  const [jereTimeout, setJereTimeout] = useState(30);
  const [jereAttempts, setJereAttempts] = useState(2);
  const [jereInlineKnown, setJereInlineKnown] = useState(32);
  const [glinerThreshold, setGlinerThreshold] = useState(0.3);

  // Docling probe & toast state
  const [doclingUrl, setDoclingUrl] = useState(state.default_docling_url);
  const [doclingOk, setDoclingOk] = useState<boolean | null>(null);
  const [toast, setToast] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  useEffect(() => {
    const s = modelsQuery.data?.settings;
    if (!s) return;
    setJereMaxChars(s.jere.max_context_chars);
    setJereTimeout(s.jere.request_timeout_seconds);
    setJereAttempts(s.jere.max_attempts);
    setJereInlineKnown(s.jere.inline_known_entities);
    setGlinerThreshold(s.gliner_threshold);
  }, [modelsQuery.data?.settings]);

  function startNewProvider(nextKind: ProviderKind) {
    setEditingId(null);
    setKind(nextKind);
    setProbedModels([]);
    setApiKey("");
    setClearApiKey(false);
    if (nextKind === "ollama") {
      setProviderId("local-ollama");
      setName("Local Ollama");
      setBaseUrl("http://127.0.0.1:11434");
      setOrganization("");
      setChatModel("qwen2.5:7b");
      setEmbeddingModel("");
      setSupportsChat(true);
      setSupportsEmbeddings(false);
      setUseEnvKey(false);
    } else {
      setProviderId("openai-custom");
      setName("OpenAI-Compatible");
      setBaseUrl("https://api.openai.com/v1");
      setOrganization("");
      setChatModel("gpt-4.1-mini");
      setEmbeddingModel("text-embedding-3-small");
      setSupportsChat(true);
      setSupportsEmbeddings(true);
      setUseEnvKey(false);
    }
  }

  function loadProviderIntoForm(p: ProviderProfileView) {
    setEditingId(p.id);
    setProviderId(p.id);
    setName(p.name);
    setKind(p.kind);
    setBaseUrl(p.base_url);
    setOrganization(p.organization ?? "");
    setChatModel(p.chat_model);
    setEmbeddingModel(p.embedding_model);
    setSupportsChat(p.supports_chat);
    setSupportsEmbeddings(p.supports_embeddings);
    setUseEnvKey(p.use_env_api_key);
    setApiKey("");
    setClearApiKey(false);
    setProbedModels([]);
  }

  async function handleSaveProvider(e: React.FormEvent) {
    e.preventDefault();
    setToast(null);
    try {
      const saved = await saveProviderMutation.mutateAsync({
        id: editingId ?? slugifyId(providerId || name),
        name: name.trim(),
        kind,
        base_url: baseUrl.trim(),
        organization: organization.trim() || null,
        chat_model: chatModel.trim(),
        embedding_model: embeddingModel.trim(),
        supports_chat: supportsChat,
        supports_embeddings: supportsEmbeddings,
        use_env_api_key: kind === "openai" ? useEnvKey : false,
        api_key: apiKey.trim() || null,
        clear_api_key: clearApiKey,
      });
      setApiKey("");
      setClearApiKey(false);
      setEditingId(saved.id);
      setProviderId(saved.id);
      setToast({
        kind: "ok",
        text: `Saved provider "${saved.name}" (${saved.kind} · ${saved.chat_model || "no chat model"}).`,
      });
    } catch (err) {
      setToast({
        kind: "err",
        text: err instanceof Error ? err.message : "Failed to save provider",
      });
    }
  }

  async function handleProbeCatalog() {
    setToast(null);
    try {
      const res = await probeCatalogMutation.mutateAsync({
        kind,
        base_url: baseUrl.trim(),
        api_key: apiKey.trim() || null,
        organization: organization.trim() || null,
        provider_id: editingId,
      });
      const names = res.models.map(modelItemName).filter(Boolean);
      setProbedModels(names);
      setToast({
        kind: "ok",
        text: `Discovered ${names.length} model(s) from ${baseUrl.trim()}.`,
      });
    } catch (err) {
      setToast({
        kind: "err",
        text: err instanceof Error ? err.message : "Catalog probe failed",
      });
    }
  }

  async function handleDiscoverSaved(p: ProviderProfileView) {
    setToast(null);
    loadProviderIntoForm(p);
    try {
      const res = await discoverCatalogMutation.mutateAsync(p.id);
      const names = res.models.map(modelItemName).filter(Boolean);
      setProbedModels(names);
      setToast({
        kind: "ok",
        text: `Fetched ${names.length} model(s) for "${p.name}".`,
      });
    } catch (err) {
      setToast({
        kind: "err",
        text: err instanceof Error ? err.message : "Model discovery failed",
      });
    }
  }

  async function handleDeleteProvider(p: ProviderProfileView) {
    setToast(null);
    try {
      await deleteProviderMutation.mutateAsync(p.id);
      if (editingId === p.id) startNewProvider("openai");
      setToast({ kind: "ok", text: `Removed provider "${p.name}".` });
    } catch (err) {
      setToast({
        kind: "err",
        text: err instanceof Error ? err.message : "Failed to delete provider",
      });
    }
  }

  async function handleSaveExtractionSettings(e: React.FormEvent) {
    e.preventDefault();
    const current = modelsQuery.data?.settings;
    if (!current) return;
    setToast(null);
    try {
      await saveSettingsMutation.mutateAsync({
        ...current,
        gliner_threshold: glinerThreshold,
        jere: {
          ...current.jere,
          max_context_chars: jereMaxChars,
          request_timeout_seconds: jereTimeout,
          max_attempts: jereAttempts,
          inline_known_entities: jereInlineKnown,
        },
      });
      setToast({ kind: "ok", text: "Updated JERE & GLiNER extraction settings." });
    } catch (err) {
      setToast({
        kind: "err",
        text: err instanceof Error ? err.message : "Failed to save model settings",
      });
    }
  }

  async function handleCheckDocling() {
    setToast(null);
    try {
      const res = await checkDoclingMutation.mutateAsync(doclingUrl.trim());
      setDoclingOk(res.available);
      setToast({
        kind: res.available ? "ok" : "err",
        text: res.available
          ? `Docling Serve is online at ${res.url}.`
          : `Docling Serve is unreachable at ${res.url}.`,
      });
    } catch (err) {
      setDoclingOk(false);
      setToast({
        kind: "err",
        text: err instanceof Error ? err.message : "Docling health check failed",
      });
    }
  }

  const caps = modelsQuery.data?.capabilities;
  const providers = modelsQuery.data?.providers ?? [];

  const capList: Array<{ label: string; ok: boolean; detail: string }> = [
    { label: "OpenAI SDK", ok: Boolean(caps?.openai), detail: "langchain-openai" },
    { label: "Ollama SDK", ok: Boolean(caps?.ollama), detail: "langchain-ollama" },
    { label: "GLiNER2.5 (CPU)", ok: Boolean(caps?.gliner), detail: "local NER/RE" },
    { label: "GLiNER-Relex (CPU)", ok: Boolean(caps?.["gliner-relex"]), detail: "relation-first" },
    { label: "LanceDB Hybrid", ok: state.index.rag_available, detail: "BM25 + vector" },
  ];

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-5 pb-14">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <span className="rounded-md bg-indigo-500/15 px-2 py-0.5 text-xs font-semibold text-indigo-300 ring-1 ring-inset ring-indigo-500/30">
              Step 5
            </span>
            <h1 className="text-xl font-semibold tracking-tight text-white">
              Models, Providers &amp; Diagnostics
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Configure OpenAI-compatible and Ollama LLM providers, tune JERE/GLiNER limits, and
            verify installed local backends. API keys are write-only and never returned in responses.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => startNewProvider("openai")}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
          >
            <Plus className="h-3.5 w-3.5" />
            New OpenAI
          </button>
          <button
            type="button"
            onClick={() => startNewProvider("ollama")}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
          >
            <Plus className="h-3.5 w-3.5" />
            New Ollama
          </button>
        </div>
      </div>

      {/* Toast */}
      {toast && (
        <div
          role={toast.kind === "err" ? "alert" : "status"}
          className={cn(
            "flex items-center gap-2 rounded-xl border px-4 py-2.5 text-xs font-medium",
            toast.kind === "ok"
              ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-200"
              : "border-rose-500/40 bg-rose-500/10 text-rose-200",
          )}
        >
          {toast.kind === "ok" ? (
            <CheckCircle2 className="h-4 w-4 shrink-0" />
          ) : (
            <AlertCircle className="h-4 w-4 shrink-0" />
          )}
          <span>{toast.text}</span>
        </div>
      )}

      {/* Runtime Capabilities & Docling Health */}
      <section
        aria-label="Installed runtime capabilities"
        className="rounded-xl border border-slate-800 bg-slate-900/60 p-4"
      >
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-300">
            <Cpu className="h-4 w-4 text-indigo-400" />
            Runtime Backends &amp; Local Services
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <input
              type="url"
              value={doclingUrl}
              onChange={(e) => setDoclingUrl(e.target.value)}
              aria-label="Docling health check URL"
              className="w-52 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-200"
            />
            <button
              type="button"
              onClick={() => void handleCheckDocling()}
              disabled={checkDoclingMutation.isPending}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-40"
            >
              <Server className="h-3.5 w-3.5" />
              {checkDoclingMutation.isPending ? "Checking..." : "Check Docling"}
            </button>
            {doclingOk !== null && (
              <span
                className={cn(
                  "rounded-full border px-2 py-0.5 text-[10px] font-medium",
                  doclingOk
                    ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                    : "border-rose-500/40 bg-rose-500/10 text-rose-300",
                )}
              >
                {doclingOk ? "Docling online" : "Docling offline"}
              </span>
            )}
          </div>
        </div>

        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-5">
          {capList.map((cap) => (
            <div
              key={cap.label}
              className={cn(
                "rounded-lg border px-3 py-2 text-xs",
                cap.ok
                  ? "border-emerald-500/30 bg-emerald-500/5"
                  : "border-slate-800 bg-slate-950/60",
              )}
            >
              <div className="flex items-center justify-between gap-1">
                <span className="font-semibold text-slate-100">{cap.label}</span>
                <span
                  className={cn(
                    "h-2 w-2 rounded-full",
                    cap.ok ? "bg-emerald-400" : "bg-slate-600",
                  )}
                />
              </div>
              <p className="mt-0.5 text-[10px] text-slate-400">
                {cap.ok ? "Installed" : "Not installed"} · {cap.detail}
              </p>
            </div>
          ))}
        </div>
      </section>

      {/* Main Grid: Configured Providers + Editor Form */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        {/* Saved Providers List */}
        <section
          aria-label="Configured LLM providers"
          className="flex flex-col gap-3 rounded-xl border border-slate-800 bg-slate-900/60 p-4 lg:col-span-5"
        >
          <div className="flex items-center justify-between">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              Configured Providers ({providers.length})
            </h2>
            <span className="text-[11px] text-slate-500">
              {state.engines.length} active extractor(s)
            </span>
          </div>

          {modelsQuery.isLoading ? (
            <p className="text-xs text-slate-500">Loading provider profiles...</p>
          ) : providers.length === 0 ? (
            <div className="rounded-lg border border-dashed border-slate-800 bg-slate-950/50 p-5 text-center text-xs text-slate-500">
              No LLM providers configured yet. Add an OpenAI-compatible or Ollama profile on the
              right to enable JERE extraction.
            </div>
          ) : (
            <div className="flex flex-col gap-2.5">
              {providers.map((p) => {
                const selected = editingId === p.id;
                return (
                  <div
                    key={p.id}
                    className={cn(
                      "rounded-xl border p-3 text-xs transition",
                      selected
                        ? "border-indigo-500/60 bg-indigo-500/10"
                        : "border-slate-800 bg-slate-950/75 hover:border-slate-700",
                    )}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <button
                        type="button"
                        onClick={() => loadProviderIntoForm(p)}
                        className="min-w-0 flex-1 text-left"
                      >
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-semibold text-white">{p.name}</span>
                          <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] uppercase text-indigo-300">
                            {p.kind}
                          </span>
                          {p.has_api_key && (
                            <span className="inline-flex items-center gap-0.5 rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-300">
                              <KeyRound className="h-2.5 w-2.5" />
                              {p.api_key_source ?? "key"}
                            </span>
                          )}
                        </div>
                        <p className="mt-1 truncate font-mono text-[10px] text-slate-400">
                          {p.base_url}
                        </p>
                        <p className="mt-1 text-[11px] text-slate-300">
                          Chat: <strong>{p.chat_model || "—"}</strong>
                          {p.embedding_model ? (
                            <>
                              {" "}
                              · Embed: <strong>{p.embedding_model}</strong>
                            </>
                          ) : null}
                        </p>
                      </button>

                      <div className="flex shrink-0 items-center gap-1">
                        <button
                          type="button"
                          title="Discover live model catalog"
                          disabled={discoverCatalogMutation.isPending}
                          onClick={() => void handleDiscoverSaved(p)}
                          className="rounded border border-slate-700 bg-slate-900 p-1.5 text-slate-300 hover:bg-slate-800 hover:text-white"
                        >
                          <RefreshCw
                            className={cn(
                              "h-3.5 w-3.5",
                              discoverCatalogMutation.isPending && "animate-spin",
                            )}
                          />
                        </button>
                        <button
                          type="button"
                          title={`Delete provider ${p.name}`}
                          disabled={deleteProviderMutation.isPending}
                          onClick={() => void handleDeleteProvider(p)}
                          className="rounded border border-slate-700 bg-slate-900 p-1.5 text-slate-400 hover:border-rose-500/50 hover:text-rose-300"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </section>

        {/* Provider Form */}
        <form
          onSubmit={handleSaveProvider}
          className="flex flex-col gap-3.5 rounded-xl border border-slate-800 bg-slate-900/60 p-4 lg:col-span-7"
        >
          <div className="flex items-center justify-between">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              {editingId ? `Edit Provider: ${editingId}` : "Add Provider Profile"}
            </h2>
            <button
              type="button"
              onClick={() => void handleProbeCatalog()}
              disabled={probeCatalogMutation.isPending || !baseUrl.trim()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-2.5 py-1 text-[11px] font-medium text-indigo-200 hover:bg-indigo-500/25 disabled:opacity-40"
            >
              {probeCatalogMutation.isPending ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <RefreshCw className="h-3 w-3" />
              )}
              Probe Live Catalog
            </button>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Provider ID
              <input
                type="text"
                value={providerId}
                disabled={Boolean(editingId)}
                onChange={(e) => setProviderId(e.target.value)}
                aria-label="Provider ID"
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 disabled:opacity-60"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Display Name
              <input
                type="text"
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                aria-label="Provider name"
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Kind
              <select
                value={kind}
                onChange={(e) => setKind(e.target.value as ProviderKind)}
                aria-label="Provider kind"
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
              >
                <option value="openai">OpenAI-compatible</option>
                <option value="ollama">Ollama</option>
              </select>
            </label>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Base URL
              <input
                type="url"
                required
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                aria-label="Provider base URL"
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              API Key (write-only, leave blank to keep existing)
              <input
                type="password"
                value={apiKey}
                onChange={(e) => setApiKey(e.target.value)}
                placeholder={kind === "ollama" ? "Optional for Ollama" : "sk-..."}
                aria-label="Provider API key"
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 placeholder:text-slate-600"
              />
            </label>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Chat Model (for JERE)
              <input
                type="text"
                value={chatModel}
                onChange={(e) => setChatModel(e.target.value)}
                placeholder="gpt-4.1-mini"
                aria-label="Chat model"
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Embedding Model (optional)
              <input
                type="text"
                value={embeddingModel}
                onChange={(e) => setEmbeddingModel(e.target.value)}
                placeholder="text-embedding-3-small"
                aria-label="Embedding model"
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
              />
            </label>
          </div>

          {probedModels.length > 0 && (
            <div className="rounded-lg border border-slate-800 bg-slate-950/75 p-2.5">
              <p className="mb-1.5 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                Discovered Models ({probedModels.length}) — click to assign Chat model
              </p>
              <div className="flex max-h-24 flex-wrap gap-1.5 overflow-y-auto">
                {probedModels.slice(0, 40).map((m) => (
                  <button
                    key={m}
                    type="button"
                    onClick={() => setChatModel(m)}
                    className={cn(
                      "rounded border px-2 py-0.5 font-mono text-[10px] transition",
                      chatModel === m
                        ? "border-indigo-400 bg-indigo-500/20 text-indigo-100"
                        : "border-slate-800 bg-slate-900 text-slate-300 hover:border-slate-700",
                    )}
                  >
                    {m}
                  </button>
                ))}
              </div>
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-800 pt-3">
            <div className="flex flex-wrap items-center gap-4 text-xs text-slate-300">
              <label className="inline-flex cursor-pointer items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={supportsChat}
                  onChange={(e) => setSupportsChat(e.target.checked)}
                  className="rounded border-slate-700 bg-slate-950 accent-indigo-500"
                />
                Chat
              </label>
              <label className="inline-flex cursor-pointer items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={supportsEmbeddings}
                  onChange={(e) => setSupportsEmbeddings(e.target.checked)}
                  className="rounded border-slate-700 bg-slate-950 accent-indigo-500"
                />
                Embeddings
              </label>
              {kind === "openai" && (
                <label className="inline-flex cursor-pointer items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={useEnvKey}
                    onChange={(e) => setUseEnvKey(e.target.checked)}
                    className="rounded border-slate-700 bg-slate-950 accent-indigo-500"
                  />
                  Use OPENAI_API_KEY env
                </label>
              )}
              {editingId && (
                <label className="inline-flex cursor-pointer items-center gap-1.5 text-rose-300">
                  <input
                    type="checkbox"
                    checked={clearApiKey}
                    onChange={(e) => setClearApiKey(e.target.checked)}
                    className="rounded border-slate-700 bg-slate-950 accent-rose-500"
                  />
                  Clear saved key
                </label>
              )}
            </div>

            <button
              type="submit"
              disabled={saveProviderMutation.isPending}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-40"
            >
              {saveProviderMutation.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Save className="h-3.5 w-3.5" />
              )}
              Save Provider
            </button>
          </div>
        </form>
      </div>

      {/* Extraction Limits (JERE & GLiNER) */}
      <form
        onSubmit={handleSaveExtractionSettings}
        className="rounded-xl border border-slate-800 bg-slate-900/60 p-4"
      >
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-300">
            <Sliders className="h-4 w-4 text-cyan-400" />
            JERE &amp; GLiNER Extraction Limits
          </div>
          <button
            type="submit"
            disabled={saveSettingsMutation.isPending || !modelsQuery.data}
            className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-3 py-1 text-xs font-semibold text-indigo-200 hover:bg-indigo-500/25 disabled:opacity-40"
          >
            <Save className="h-3.5 w-3.5" />
            Save Limits
          </button>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
          <label className="flex flex-col gap-1 text-xs text-slate-400">
            JERE max passage chars
            <input
              type="number"
              min={500}
              max={24000}
              value={jereMaxChars}
              onChange={(e) => setJereMaxChars(Number(e.target.value) || 4000)}
              aria-label="JERE max passage chars"
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-slate-400">
            JERE timeout (s)
            <input
              type="number"
              min={5}
              max={300}
              value={jereTimeout}
              onChange={(e) => setJereTimeout(Number(e.target.value) || 30)}
              aria-label="JERE timeout seconds"
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-slate-400">
            JERE max attempts
            <input
              type="number"
              min={1}
              max={3}
              value={jereAttempts}
              onChange={(e) => setJereAttempts(Number(e.target.value) || 2)}
              aria-label="JERE max attempts"
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-slate-400">
            Inline known entities
            <input
              type="number"
              min={0}
              max={200}
              value={jereInlineKnown}
              onChange={(e) => setJereInlineKnown(Number(e.target.value) || 0)}
              aria-label="Inline known entities"
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-slate-400">
            GLiNER threshold
            <input
              type="number"
              min={0}
              max={1}
              step={0.05}
              value={glinerThreshold}
              onChange={(e) => setGlinerThreshold(Number(e.target.value) || 0.3)}
              aria-label="GLiNER threshold"
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
            />
          </label>
        </div>
      </form>
    </div>
  );
}
