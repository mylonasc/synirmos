/** Extractor configuration presets: CRUD, reset and connection tests. */

import { useCallback, useEffect, useState } from "react";

import { ApiError, api } from "../api/client";
import type { ExtractorConfig, ExtractorTestResult } from "../api/types";

export interface ConfigError {
  message: string;
  hint?: string;
}

function toError(error: unknown): ConfigError {
  if (error instanceof ApiError) return { message: error.message, hint: error.hint };
  if (error instanceof Error) return { message: error.message };
  return { message: String(error) };
}

export function useExtractorConfigs() {
  const [configs, setConfigs] = useState<ExtractorConfig[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [testingId, setTestingId] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<Record<string, ExtractorTestResult>>({});
  const [error, setError] = useState<ConfigError | null>(null);

  const reload = useCallback(async () => {
    try {
      const payload = await api.listExtractorConfigs();
      setConfigs(payload.configs);
    } catch (caught) {
      setError(toError(caught));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  const create = useCallback(
    async (name: string, strategy: string, config: Record<string, unknown>) => {
      setError(null);
      setBusyId("new");
      try {
        const created = await api.createExtractorConfig({ name, strategy, config });
        setConfigs((current) => [...current, created]);
        return created;
      } catch (caught) {
        setError(toError(caught));
        return null;
      } finally {
        setBusyId(null);
      }
    },
    [],
  );

  const update = useCallback(
    async (
      id: string,
      patch: { name?: string; strategy?: string; config?: Record<string, unknown> },
    ) => {
      setError(null);
      setBusyId(id);
      try {
        const saved = await api.updateExtractorConfig(id, patch);
        setConfigs((current) => current.map((item) => (item.id === id ? saved : item)));
        return saved;
      } catch (caught) {
        setError(toError(caught));
        return null;
      } finally {
        setBusyId(null);
      }
    },
    [],
  );

  const remove = useCallback(async (id: string) => {
    setError(null);
    setBusyId(id);
    try {
      await api.deleteExtractorConfig(id);
      setConfigs((current) => current.filter((item) => item.id !== id));
      setTestResults((current) => {
        const next = { ...current };
        delete next[id];
        return next;
      });
      return true;
    } catch (caught) {
      setError(toError(caught));
      return false;
    } finally {
      setBusyId(null);
    }
  }, []);

  const reset = useCallback(async (id: string) => {
    setError(null);
    setBusyId(id);
    try {
      const restored = await api.resetExtractorConfig(id);
      setConfigs((current) => current.map((item) => (item.id === id ? restored : item)));
    } catch (caught) {
      setError(toError(caught));
    } finally {
      setBusyId(null);
    }
  }, []);

  const runTest = useCallback(async (id: string) => {
    setError(null);
    setTestingId(id);
    try {
      const result = await api.testExtractorConfig(id);
      setTestResults((current) => ({ ...current, [id]: result }));
    } catch (caught) {
      setTestResults((current) => ({
        ...current,
        [id]: { ok: false, strategy: "", checks: [{ name: "request", ok: false, detail: toError(caught).message }] },
      }));
    } finally {
      setTestingId(null);
    }
  }, []);

  return {
    configs,
    loading,
    busyId,
    testingId,
    testResults,
    error,
    reload,
    create,
    update,
    remove,
    reset,
    runTest,
    dismissError: () => setError(null),
  };
}

export type ExtractorConfigState = ReturnType<typeof useExtractorConfigs>;
