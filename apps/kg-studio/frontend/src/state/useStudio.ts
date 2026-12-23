/** Studio application state: bootstrap, documents, run config and polling. */

import { useEffect, useMemo, useRef, useState } from "react";

import { ApiError, api } from "../api/client";
import type { RunConfigPayload } from "../api/client";
import type {
  Annotation,
  Bootstrap,
  ClassSpec,
  DocumentSummary,
  FieldDescriptor,
  PredicateSpec,
  RunResult,
  RunSummary,
  SourceValues,
  StudioDocument,
} from "../api/types";

export interface StudioConfig {
  ner: string;
  nerConfig: Record<string, unknown>;
  resolution: string;
  resolutionConfig: Record<string, unknown>;
  classes: ClassSpec[];
  predicates: PredicateSpec[];
  presetId: string | null;
}

export interface StudioError {
  message: string;
  hint?: string;
}

function toError(error: unknown): StudioError {
  if (error instanceof ApiError) {
    return { message: error.message, hint: error.hint };
  }
  if (error instanceof Error) return { message: error.message };
  return { message: String(error) };
}

function fieldDefaults(fields: FieldDescriptor[]): Record<string, unknown> {
  const values: Record<string, unknown> = {};
  for (const field of fields) values[field.key] = field.default;
  return values;
}

function findStrategy(list: Bootstrap["catalog"]["strategies"], id: string) {
  return list.find((item) => item.id === id) ?? list[0];
}

function initialConfig(data: Bootstrap, presetId?: string): StudioConfig {
  const preset =
    data.presets.find((item) => item.id === (presetId ?? data.default_preset)) ??
    data.presets[0];
  const ner = findStrategy(data.catalog.strategies, data.catalog.defaults.ner_strategy);
  const resolution = findStrategy(
    data.catalog.resolutions,
    data.catalog.defaults.resolution_strategy,
  );
  return {
    ner: ner?.id ?? "heuristic",
    nerConfig: fieldDefaults(ner?.fields ?? []),
    resolution: resolution?.id ?? "none",
    resolutionConfig: fieldDefaults(resolution?.fields ?? []),
    classes: (preset?.classes ?? []).map((item) => ({ ...item })),
    predicates: (preset?.predicates ?? []).map((item) => ({
      ...item,
      subject_classes: [...item.subject_classes],
      object_classes: [...item.object_classes],
    })),
    presetId: preset?.id ?? null,
  };
}

function configFromResult(result: RunResult): StudioConfig {
  return {
    ner: result.config.ner_strategy,
    nerConfig: { ...result.config.ner_config },
    resolution: result.config.resolution_strategy,
    resolutionConfig: { ...result.config.resolution_config },
    classes: result.schema.classes.map((item) => ({ ...item })),
    predicates: result.schema.predicates.map((item) => ({
      ...item,
      subject_classes: [...item.subject_classes],
      object_classes: [...item.object_classes],
    })),
    presetId: result.config.preset_id,
  };
}

export function configSignature(
  documentId: string | null,
  config: StudioConfig,
  annotations: Annotation[],
): string {
  return JSON.stringify({
    document: documentId,
    ner: config.ner,
    nerConfig: config.nerConfig,
    resolution: config.resolution,
    resolutionConfig: config.resolutionConfig,
    classes: config.classes.map((item) => [
      item.id,
      item.name,
      item.color,
      item.description ?? "",
    ]),
    predicates: config.predicates.map((item) => [
      item.id,
      item.name,
      item.color,
      item.subject_classes,
      item.object_classes,
    ]),
    preset: config.presetId,
    annotations: annotations.map((item) => JSON.stringify(item)),
  });
}

function documentSummary(document: StudioDocument): DocumentSummary {
  return {
    id: document.id,
    title: document.title,
    media_type: document.media_type,
    char_count: document.char_count,
    byte_count: document.byte_count,
    chunk_count: document.chunk_count,
    revision_id: document.revision_id,
    content_digest: document.content_digest,
    created_at: document.created_at,
    annotations: document.annotations,
  };
}

function sleep(milliseconds: number): Promise<void> {
  return new Promise((resolve) => {
    window.setTimeout(resolve, milliseconds);
  });
}

export interface AnnotationDraft {
  start: number;
  end: number;
  text: string;
}

export function useStudio() {
  const [bootstrap, setBootstrap] = useState<Bootstrap | null>(null);
  const [documents, setDocuments] = useState<DocumentSummary[]>([]);
  const [document, setDocument] = useState<StudioDocument | null>(null);
  const [config, setConfig] = useState<StudioConfig | null>(null);
  const [result, setResult] = useState<RunResult | null>(null);
  const [runSummary, setRunSummary] = useState<RunSummary | null>(null);
  const [lastSignature, setLastSignature] = useState<string | null>(null);
  const [booting, setBooting] = useState(true);
  const [opening, setOpening] = useState(false);
  const [creating, setCreating] = useState(false);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<StudioError | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const mounted = useRef(true);
  const pollToken = useRef(0);

  useEffect(() => {
    mounted.current = true;
    const controller = new AbortController();
    async function load() {
      try {
        const [data, listing] = await Promise.all([
          api.bootstrap(controller.signal),
          api.listDocuments(controller.signal).catch(() => ({ documents: [] })),
        ]);
        if (!mounted.current) return;
        setBootstrap(data);
        setDocuments(listing.documents);
        setConfig(initialConfig(data));
      } catch (caught) {
        if ((caught as Error).name === "AbortError") return;
        if (mounted.current) setError(toError(caught));
      } finally {
        if (mounted.current) setBooting(false);
      }
    }
    void load();
    return () => {
      mounted.current = false;
      controller.abort();
      pollToken.current += 1;
    };
  }, []);

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(null), 4200);
    return () => window.clearTimeout(timer);
  }, [notice]);

  const catalog = bootstrap?.catalog ?? null;
  const modelsSource: SourceValues | undefined = catalog?.sources?.ollama_models;

  const signature = useMemo(() => {
    if (!document || !config) return null;
    return configSignature(document.id, config, document.annotations);
  }, [document, config]);

  const stale = Boolean(result && signature !== lastSignature);

  function rememberDocument(next: StudioDocument) {
    setDocument(next);
    setDocuments((current) => [
      documentSummary(next),
      ...current.filter((item) => item.id !== next.id),
    ]);
  }

  function clearRun() {
    pollToken.current += 1;
    setResult(null);
    setRunSummary(null);
    setLastSignature(null);
    setRunning(false);
  }

  async function openDocument(id: string) {
    if (document?.id === id && !opening) return;
    setOpening(true);
    setError(null);
    clearRun();
    try {
      const detail = await api.getDocument(id);
      if (!mounted.current) return;
      rememberDocument(detail);
      const history = await api.documentRuns(id).catch(() => ({ runs: [] }));
      if (!mounted.current) return;
      const latest = [...history.runs]
        .filter((item) => item.status === "succeeded")
        .sort((left, right) => right.created_at.localeCompare(left.created_at))[0];
      if (!latest) return;
      const previous = await api.getRunResult(latest.id).catch(() => null);
      if (!mounted.current || !previous) return;
      const adopted = configFromResult(previous);
      setConfig(adopted);
      setResult(previous);
      setRunSummary(latest);
      setLastSignature(configSignature(detail.id, adopted, previous.annotations));
    } catch (caught) {
      if (mounted.current) setError(toError(caught));
    } finally {
      if (mounted.current) setOpening(false);
    }
  }

  async function openSample(name: string) {
    setOpening(true);
    setError(null);
    clearRun();
    try {
      const detail = await api.openSample(name);
      if (!mounted.current) return;
      rememberDocument(detail);
      const presetId = bootstrap?.samples.find((item) => item.name === name)?.preset_id;
      if (presetId) {
        const preset = bootstrap?.presets.find((item) => item.id === presetId);
        if (preset) {
          setConfig((current) =>
            current
              ? {
                  ...current,
                  presetId: preset.id,
                  classes: preset.classes.map((item) => ({ ...item })),
                  predicates: preset.predicates.map((item) => ({
                    ...item,
                    subject_classes: [...item.subject_classes],
                    object_classes: [...item.object_classes],
                  })),
                }
              : current,
          );
          setNotice(`Opened sample “${detail.title}” with the ${preset.name} vocabulary.`);
        } else {
          setNotice(`Opened sample “${detail.title}”.`);
        }
      } else {
        setNotice(`Opened sample “${detail.title}”.`);
      }
    } catch (caught) {
      if (mounted.current) setError(toError(caught));
    } finally {
      if (mounted.current) setOpening(false);
    }
  }

  async function createFromText(
    text: string,
    title: string,
    mediaType: "text/plain" | "text/markdown",
  ) {
    setCreating(true);
    setError(null);
    clearRun();
    try {
      const detail = await api.createFromText(text, title, mediaType);
      if (!mounted.current) return;
      rememberDocument(detail);
      setNotice(`Captured “${detail.title}”.`);
    } catch (caught) {
      if (mounted.current) {
        setError(toError(caught));
        throw caught;
      }
    } finally {
      if (mounted.current) setCreating(false);
    }
  }

  async function upload(file: File, title?: string) {
    setCreating(true);
    setError(null);
    clearRun();
    try {
      const detail = await api.upload(file, title);
      if (!mounted.current) return;
      rememberDocument(detail);
      setNotice(`Uploaded “${detail.title}”.`);
    } catch (caught) {
      if (mounted.current) {
        setError(toError(caught));
        throw caught;
      }
    } finally {
      if (mounted.current) setCreating(false);
    }
  }

  async function deleteDocument(id: string) {
    setError(null);
    try {
      await api.deleteDocument(id);
      if (!mounted.current) return;
      setDocuments((current) => current.filter((item) => item.id !== id));
      if (document?.id === id) {
        clearRun();
        setDocument(null);
      }
      setNotice("Document removed from the session store.");
    } catch (caught) {
      if (mounted.current) setError(toError(caught));
    }
  }

  function setNerStrategy(id: string) {
    const descriptor = catalog?.strategies.find((item) => item.id === id);
    if (!descriptor) return;
    setConfig((current) =>
      current
        ? { ...current, ner: id, nerConfig: fieldDefaults(descriptor.fields) }
        : current,
    );
  }

  function applyExtractorConfig(strategy: string, values: Record<string, unknown>) {
    const descriptor = catalog?.strategies.find((item) => item.id === strategy);
    if (!descriptor) return;
    setConfig((current) =>
      current
        ? {
            ...current,
            ner: strategy,
            // Saved presets can predate new fields; merge over defaults.
            nerConfig: { ...fieldDefaults(descriptor.fields), ...values },
          }
        : current,
    );
  }

  function setResolutionStrategy(id: string) {
    const descriptor = catalog?.resolutions.find((item) => item.id === id);
    if (!descriptor) return;
    setConfig((current) =>
      current
        ? {
            ...current,
            resolution: id,
            resolutionConfig: fieldDefaults(descriptor.fields),
          }
        : current,
    );
  }

  function setNerField(key: string, value: unknown) {
    setConfig((current) =>
      current ? { ...current, nerConfig: { ...current.nerConfig, [key]: value } } : current,
    );
  }

  function setResolutionField(key: string, value: unknown) {
    setConfig((current) =>
      current
        ? {
            ...current,
            resolutionConfig: { ...current.resolutionConfig, [key]: value },
          }
        : current,
    );
  }

  function applyPreset(id: string) {
    const preset = bootstrap?.presets.find((item) => item.id === id);
    if (!preset) return;
    setConfig((current) =>
      current
        ? {
            ...current,
            presetId: preset.id,
            classes: preset.classes.map((item) => ({ ...item })),
            predicates: preset.predicates.map((item) => ({
              ...item,
              subject_classes: [...item.subject_classes],
              object_classes: [...item.object_classes],
            })),
          }
        : current,
    );
  }

  function setClasses(classes: ClassSpec[]) {
    setConfig((current) => (current ? { ...current, classes } : current));
  }

  function setPredicates(predicates: PredicateSpec[]) {
    setConfig((current) => (current ? { ...current, predicates } : current));
  }

  function payload(current: StudioConfig): RunConfigPayload {
    return {
      ner_strategy: current.ner,
      ner_config: current.nerConfig,
      resolution_strategy: current.resolution,
      resolution_config: current.resolutionConfig,
      classes: current.classes,
      predicates: current.predicates,
      preset_id: current.presetId,
    };
  }

  async function pollRun(runId: string, submitted: string) {
    const token = ++pollToken.current;
    while (mounted.current && token === pollToken.current) {
      await sleep(800);
      if (!mounted.current || token !== pollToken.current) return;
      try {
        const summary = await api.getRun(runId);
        if (!mounted.current || token !== pollToken.current) return;
        setRunSummary(summary);
        if (summary.status === "succeeded") {
          const loaded = await api.getRunResult(runId);
          if (!mounted.current || token !== pollToken.current) return;
          setResult(loaded);
          setLastSignature(submitted);
          setRunning(false);
          setNotice("Analysis finished. Select a node to inspect its evidence.");
          return;
        }
        if (summary.status === "failed") {
          setError({
            message: summary.error ?? "The extraction run failed.",
            hint: summary.hint ?? undefined,
          });
          setRunning(false);
          return;
        }
      } catch (caught) {
        if (!mounted.current || token !== pollToken.current) return;
        setError(toError(caught));
        setRunning(false);
        return;
      }
    }
  }

  async function run() {
    if (!document || !config || running) return;
    setError(null);
    const submitted = configSignature(document.id, config, document.annotations);
    setRunning(true);
    setNotice(null);
    try {
      const summary = await api.createRun(document.id, payload(config));
      if (!mounted.current) return;
      setRunSummary(summary);
      void pollRun(summary.id, submitted);
    } catch (caught) {
      if (mounted.current) {
        setError(toError(caught));
        setRunning(false);
      }
    }
  }

  async function addMention(draft: AnnotationDraft, classId: string) {
    if (!document) return;
    setError(null);
    try {
      const response = await api.addMention(document.id, {
        name: draft.text,
        class_id: classId,
        start: draft.start,
        end: draft.end,
      });
      if (!mounted.current) return;
      const annotations = response.annotations;
      setDocument((current) =>
        current && current.id === document.id ? { ...current, annotations } : current,
      );
      setDocuments((current) =>
        current.map((item) =>
          item.id === document.id ? { ...item, annotations } : item,
        ),
      );
      setNotice("Mention annotation added. Re-run to include it in the graph.");
    } catch (caught) {
      if (mounted.current) setError(toError(caught));
      throw caught;
    }
  }

  async function addRelation(
    subjectId: string,
    objectId: string,
    predicateId: string,
    quote: string,
  ) {
    if (!document) return;
    setError(null);
    try {
      const response = await api.addRelation(document.id, {
        subject_id: subjectId,
        object_id: objectId,
        predicate_id: predicateId,
        quote: quote.trim() || undefined,
      });
      if (!mounted.current) return;
      const annotations = response.annotations;
      setDocument((current) =>
        current && current.id === document.id ? { ...current, annotations } : current,
      );
      setDocuments((current) =>
        current.map((item) =>
          item.id === document.id ? { ...item, annotations } : item,
        ),
      );
      setNotice("Relation annotation added. Re-run to include it in the graph.");
    } catch (caught) {
      if (mounted.current) setError(toError(caught));
      throw caught;
    }
  }

  async function removeAnnotation(annotationId: string) {
    if (!document) return;
    setError(null);
    try {
      const response = await api.removeAnnotation(document.id, annotationId);
      if (!mounted.current) return;
      const annotations = response.annotations;
      setDocument((current) =>
        current && current.id === document.id ? { ...current, annotations } : current,
      );
      setDocuments((current) =>
        current.map((item) =>
          item.id === document.id ? { ...item, annotations } : item,
        ),
      );
      setNotice("Annotation removed. Re-run to refresh the graph.");
    } catch (caught) {
      if (mounted.current) setError(toError(caught));
    }
  }

  async function refreshModels() {
    const baseUrl =
      config?.ner === "ollama" && typeof config.nerConfig.base_url === "string"
        ? config.nerConfig.base_url
        : "";
    try {
      const source = await api.models(baseUrl || undefined);
      if (!mounted.current) return;
      setBootstrap((current) =>
        current
          ? {
              ...current,
              catalog: {
                ...current.catalog,
                sources: {
                  ...current.catalog.sources,
                  ollama_models: { values: source.values, error: source.error },
                },
              },
            }
          : current,
      );
      setNotice(
        source.error
          ? `Ollama model refresh failed: ${source.error}`
          : `Found ${source.values.length} Ollama model${source.values.length === 1 ? "" : "s"}.`,
      );
    } catch (caught) {
      if (mounted.current) setError(toError(caught));
    }
  }

  function dismissError() {
    setError(null);
  }

  function dismissNotice() {
    setNotice(null);
  }

  return {
    bootstrap,
    catalog,
    modelsSource,
    documents,
    document,
    config,
    result,
    runSummary,
    signature,
    stale,
    booting,
    opening,
    creating,
    running,
    error,
    notice,
    openDocument,
    openSample,
    createFromText,
    upload,
    deleteDocument,
    setNerStrategy,
    applyExtractorConfig,
    setResolutionStrategy,
    setNerField,
    setResolutionField,
    applyPreset,
    setClasses,
    setPredicates,
    run,
    addMention,
    addRelation,
    removeAnnotation,
    refreshModels,
    dismissError,
    dismissNotice,
  };
}

export type StudioState = ReturnType<typeof useStudio>;
