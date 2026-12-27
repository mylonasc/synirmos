import { useEffect, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { logsApi, modelsApi, simpleApi, type GraphQueryParams } from "./client";
import type {
  LogLevel,
  ModelSettingsData,
  OntologyDict,
  OntologySearchRequest,
  ProviderCatalogProbePayload,
  ProviderProfileSavePayload,
  SimpleIngestRequest,
  SimplePdfIngestParams,
  SimpleReplaceRequest,
  SimpleRetrieveRequest,
  SyncOntologyIndexRequest,
} from "./types";

export const queryKeys = {
  simpleState: ["simple", "state"] as const,
  modelsState: ["models", "state"] as const,
  simpleGraph: (params: GraphQueryParams) => ["simple", "graph", params] as const,
  ingestRuns: ["simple", "ingest-runs"] as const,
  sourceDoc: (revisionId: string) => ["simple", "source", revisionId] as const,
  entityCitations: (entityId: string) => ["simple", "entity-citations", entityId] as const,
  ontologyTerm: (termId: string) => ["simple", "ontology-term", termId] as const,
  logs: (level?: LogLevel, stage?: string) => ["logs", level ?? "ALL", stage ?? ""] as const,
};

export function useSimpleGraph(params: GraphQueryParams, enabled = true) {
  return useQuery({
    queryKey: queryKeys.simpleGraph(params),
    queryFn: ({ signal }) => simpleApi.getGraph(params, signal),
    enabled,
    placeholderData: (prev) => prev,
  });
}

export function useSimpleState() {
  return useQuery({
    queryKey: queryKeys.simpleState,
    queryFn: ({ signal }) => simpleApi.getState(signal),
    staleTime: 10_000,
  });
}

export function useSaveOntology() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ ontology, preset }: { ontology: OntologyDict; preset?: string | null }) =>
      simpleApi.saveOntology(ontology, preset),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.simpleState });
    },
  });
}

export function useImportOntologyPreset() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (presetKey: string) => simpleApi.importOntologyPreset(presetKey),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.simpleState });
    },
  });
}

export function useUploadOntologyFile() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (file: File) => simpleApi.uploadOntologyFile(file),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.simpleState });
    },
  });
}

export function useSyncOntologyIndex() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (options?: SyncOntologyIndexRequest) => simpleApi.syncOntologyIndex(options),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.simpleState });
    },
  });
}

export function useSearchOntology() {
  return useMutation({
    mutationFn: (payload: OntologySearchRequest) => simpleApi.searchOntology(payload),
  });
}

export function useOntologyTerm(termId: string | null) {
  return useQuery({
    queryKey: queryKeys.ontologyTerm(termId ?? ""),
    queryFn: ({ signal }) => simpleApi.getOntologyTerm(termId!, signal),
    enabled: Boolean(termId),
    staleTime: 60_000,
    retry: false,
  });
}

export function useIngestText() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: SimpleIngestRequest) => simpleApi.ingestText(payload),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.simpleState });
    },
  });
}

export function useReplaceText() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: SimpleReplaceRequest) => simpleApi.replaceText(payload),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.simpleState });
    },
  });
}

export function useCheckDocling() {
  return useMutation({
    mutationFn: (doclingUrl: string) => simpleApi.checkDocling(doclingUrl),
  });
}

export function useStartPdfIngest() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (params: SimplePdfIngestParams) => simpleApi.startPdfIngestAsync(params),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.ingestRuns });
    },
  });
}

export function useCancelIngestRun() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (runId: string) => simpleApi.cancelIngestRun(runId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.ingestRuns });
    },
  });
}

export function useIngestRuns(enabled = true) {
  const queryClient = useQueryClient();
  const prevActiveCount = useRef(0);

  const query = useQuery({
    queryKey: queryKeys.ingestRuns,
    queryFn: ({ signal }) => simpleApi.listIngestRuns(signal),
    enabled,
    refetchInterval: (q) => {
      const runs = q.state.data?.runs ?? [];
      return runs.some((r) => r.active) ? 900 : false;
    },
  });

  const activeCount = (query.data?.runs ?? []).filter((r) => r.active).length;
  useEffect(() => {
    if (prevActiveCount.current > 0 && activeCount < prevActiveCount.current) {
      void queryClient.invalidateQueries({ queryKey: queryKeys.simpleState });
    }
    prevActiveCount.current = activeCount;
  }, [activeCount, queryClient]);

  return query;
}

export function useSourceDocument(revisionId: string | null) {
  return useQuery({
    queryKey: queryKeys.sourceDoc(revisionId ?? ""),
    queryFn: ({ signal }) => simpleApi.getSource(revisionId!, signal),
    enabled: Boolean(revisionId),
    staleTime: 60_000,
  });
}

export function useEntityCitations(entityId: string | null) {
  return useQuery({
    queryKey: queryKeys.entityCitations(entityId ?? ""),
    queryFn: ({ signal }) => simpleApi.getEntityCitations(entityId!, signal),
    enabled: Boolean(entityId),
    staleTime: 30_000,
    retry: false,
  });
}

export function useSyncIndex() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (options?: {
      force_rebuild?: boolean;
      retire_previous?: boolean;
      embedding_provider_id?: string | null;
      embedding_dimension?: number | null;
      consent?: boolean;
    }) => simpleApi.syncIndex(options),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.simpleState });
    },
  });
}

export function usePruneIndexes() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => simpleApi.pruneIndexes(),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.simpleState });
    },
  });
}

export function useRetrieve() {
  return useMutation({
    mutationFn: (payload: SimpleRetrieveRequest) => simpleApi.retrieve(payload),
  });
}

export function useRunCypher() {
  return useMutation({
    mutationFn: (query: string) => simpleApi.runCypher(query),
  });
}

export function useResetSimpleKb() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => simpleApi.reset(),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.simpleState });
      void queryClient.invalidateQueries({ queryKey: queryKeys.ingestRuns });
    },
  });
}

export function useLogs(enabled: boolean, level?: LogLevel, stage?: string) {
  return useQuery({
    queryKey: queryKeys.logs(level, stage),
    queryFn: ({ signal }) => logsApi.list({ limit: 150, level, stage }, signal),
    enabled,
    refetchInterval: enabled ? 2500 : false,
  });
}

export function useSetLogLevel() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (level: LogLevel) => logsApi.setLevel(level),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["logs"] });
    },
  });
}

export function useClearLogs() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => logsApi.clear(),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["logs"] });
    },
  });
}

export function useModelsState() {
  return useQuery({
    queryKey: queryKeys.modelsState,
    queryFn: ({ signal }) => modelsApi.getState(signal),
    staleTime: 10_000,
  });
}

export function useSaveModelSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (settings: ModelSettingsData) => modelsApi.saveSettings(settings),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.modelsState });
      void queryClient.invalidateQueries({ queryKey: queryKeys.simpleState });
    },
  });
}

export function useSaveProvider() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: ProviderProfileSavePayload) => modelsApi.saveProvider(payload),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.modelsState });
      void queryClient.invalidateQueries({ queryKey: queryKeys.simpleState });
    },
  });
}

export function useDeleteProvider() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (providerId: string) => modelsApi.deleteProvider(providerId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.modelsState });
      void queryClient.invalidateQueries({ queryKey: queryKeys.simpleState });
    },
  });
}

export function useProbeProviderCatalog() {
  return useMutation({
    mutationFn: (payload: ProviderCatalogProbePayload) => modelsApi.probeCatalog(payload),
  });
}

export function useDiscoverProviderCatalog() {
  return useMutation({
    mutationFn: (providerId: string) => modelsApi.discoverCatalog(providerId),
  });
}
