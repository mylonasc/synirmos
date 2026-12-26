import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { logsApi, simpleApi } from "./client";
import type { LogLevel, OntologyDict } from "./types";

export const queryKeys = {
  simpleState: ["simple", "state"] as const,
  logs: (level?: LogLevel, stage?: string) => ["logs", level ?? "ALL", stage ?? ""] as const,
};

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

export function useSyncIndex() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => simpleApi.syncIndex(),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.simpleState });
    },
  });
}

export function useResetSimpleKb() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => simpleApi.reset(),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.simpleState });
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
