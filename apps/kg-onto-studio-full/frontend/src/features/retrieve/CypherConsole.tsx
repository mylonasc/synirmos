import { useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Check,
  Copy,
  Download,
  Loader2,
  Play,
  Search,
  Terminal,
} from "lucide-react";
import type { SimpleState } from "../../api/types";
import { useRunCypher } from "../../api/queries";
import { cn } from "../../lib/utils";

interface CypherConsoleProps {
  state: SimpleState;
}

type SortDirection = "asc" | "desc";

export function formatCellValue(val: unknown): string {
  if (val === null || val === undefined) return "";
  if (typeof val === "string") return val;
  if (typeof val === "number" || typeof val === "boolean") return String(val);
  try {
    return JSON.stringify(val);
  } catch {
    return String(val);
  }
}

export function buildCsvContent(
  columns: string[],
  rows: Record<string, unknown>[],
): string {
  const escape = (raw: string) => {
    if (/[",\r\n]/.test(raw)) {
      return `"${raw.replace(/"/g, '""')}"`;
    }
    return raw;
  };
  const header = columns.map(escape).join(",");
  const lines = rows.map((row) =>
    columns.map((col) => escape(formatCellValue(row[col]))).join(","),
  );
  return [header, ...lines].join("\n");
}

function triggerDownload(filename: string, content: string, mime: string) {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

export function CypherConsole({ state }: CypherConsoleProps) {
  const presets = state.cypher_presets ?? [];
  const defaultQuery =
    presets[0]?.query ??
    "MATCH (n) RETURN labels(n) AS labels, n.name AS name LIMIT 50";

  const [query, setQuery] = useState(defaultQuery);
  const [tableFilter, setTableFilter] = useState("");
  const [sortCol, setSortCol] = useState<string | null>(null);
  const [sortDir, setSortDir] = useState<SortDirection>("asc");
  const [copiedCell, setCopiedCell] = useState<string | null>(null);
  const [history, setHistory] = useState<string[]>([]);

  const cypherMutation = useRunCypher();
  const result = cypherMutation.data;

  function executeQuery(q: string) {
    const cleaned = q.trim();
    if (!cleaned) return;
    setSortCol(null);
    setTableFilter("");
    setHistory((prev) => [cleaned, ...prev.filter((item) => item !== cleaned)].slice(0, 8));
    cypherMutation.mutate(cleaned);
  }

  function handleToggleSort(col: string) {
    if (sortCol !== col) {
      setSortCol(col);
      setSortDir("asc");
    } else if (sortDir === "asc") {
      setSortDir("desc");
    } else {
      setSortCol(null);
    }
  }

  const filteredAndSortedRows = useMemo(() => {
    const rows = result?.rows ?? [];
    const cols = result?.columns ?? [];
    const needle = tableFilter.trim().toLowerCase();

    const filtered = needle
      ? rows.filter((row) =>
          cols.some((col) => formatCellValue(row[col]).toLowerCase().includes(needle)),
        )
      : rows;

    if (!sortCol) return filtered;
    const dir = sortDir === "asc" ? 1 : -1;
    return [...filtered].sort((a, b) => {
      const av = a[sortCol];
      const bv = b[sortCol];
      if (av === bv) return 0;
      if (av === null || av === undefined) return 1;
      if (bv === null || bv === undefined) return -1;
      if (typeof av === "number" && typeof bv === "number") {
        return (av - bv) * dir;
      }
      return formatCellValue(av).localeCompare(formatCellValue(bv), undefined, {
        numeric: true,
        sensitivity: "base",
      }) * dir;
    });
  }, [result, tableFilter, sortCol, sortDir]);

  async function handleCopyCell(cellKey: string, text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedCell(cellKey);
      window.setTimeout(() => setCopiedCell(null), 1200);
    } catch {
      /* ignore */
    }
  }

  return (
    <div className="flex flex-col gap-4">
      {/* Presets Strip */}
      {presets.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 rounded-xl border border-slate-800 bg-slate-900/50 px-3.5 py-2.5 text-xs">
          <span className="mr-1 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            Presets:
          </span>
          {presets.map((p) => (
            <button
              key={p.label}
              type="button"
              onClick={() => {
                setQuery(p.query);
                executeQuery(p.query);
              }}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-[11px] font-medium text-slate-200 transition hover:border-indigo-500/50 hover:bg-indigo-500/10 hover:text-indigo-200"
            >
              {p.label}
            </button>
          ))}
        </div>
      )}

      {/* Query Editor */}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          executeQuery(query);
        }}
        className="flex flex-col gap-3 rounded-xl border border-slate-800 bg-slate-900/60 p-4"
      >
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs font-semibold text-slate-200">
            <Terminal className="h-4 w-4 text-cyan-400" />
            Read-Only Cypher Query (GestaltDB)
          </div>
          <span className="text-[11px] text-slate-500">Press Ctrl/Cmd + Enter to run</span>
        </div>

        <textarea
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
              e.preventDefault();
              executeQuery(query);
            }
          }}
          rows={4}
          spellCheck={false}
          aria-label="Cypher query editor"
          className="w-full rounded-lg border border-slate-700 bg-slate-950 p-3 font-mono text-xs leading-relaxed text-cyan-100 placeholder:text-slate-600 focus:border-indigo-500 focus:outline-none"
        />

        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
            {history.length > 0 && (
              <>
                <span>Recent:</span>
                {history.slice(0, 3).map((q, idx) => (
                  <button
                    key={idx}
                    type="button"
                    title={q}
                    onClick={() => setQuery(q)}
                    className="max-w-[180px] truncate rounded bg-slate-950 px-2 py-0.5 font-mono text-[10px] text-slate-400 hover:text-slate-200"
                  >
                    {q}
                  </button>
                ))}
              </>
            )}
          </div>

          <button
            type="submit"
            disabled={!query.trim() || cypherMutation.isPending}
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {cypherMutation.isPending ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Play className="h-3.5 w-3.5" />
            )}
            Run Cypher
          </button>
        </div>
      </form>

      {/* Error Banner */}
      {cypherMutation.error && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 p-3.5 text-xs text-rose-200"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
          <div>
            <p className="font-semibold">Cypher error</p>
            <p className="mt-0.5 font-mono text-[11px]">{cypherMutation.error.message}</p>
          </div>
        </div>
      )}

      {/* Results Table + Export Controls */}
      {result && (
        <section
          aria-label="Cypher query results"
          className="flex flex-col rounded-xl border border-slate-800 bg-slate-950/80"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-3.5 py-2.5">
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-300">
              <span>
                <strong className="text-white">{filteredAndSortedRows.length}</strong>
                {tableFilter.trim() ? ` / ${result.count}` : ""} row
                {result.count === 1 ? "" : "s"} · {result.columns.length} column
                {result.columns.length === 1 ? "" : "s"}
              </span>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-1.5 h-3.5 w-3.5 text-slate-500" />
                <input
                  type="search"
                  value={tableFilter}
                  onChange={(e) => setTableFilter(e.target.value)}
                  placeholder="Filter rows..."
                  aria-label="Filter Cypher result rows"
                  className="w-44 rounded-lg border border-slate-700 bg-slate-900 py-1 pl-7 pr-2 text-xs text-slate-200 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
                />
              </div>

              <button
                type="button"
                disabled={filteredAndSortedRows.length === 0}
                onClick={() =>
                  triggerDownload(
                    "synirmos-cypher.csv",
                    buildCsvContent(result.columns, filteredAndSortedRows),
                    "text/csv;charset=utf-8",
                  )
                }
                className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-40"
              >
                <Download className="h-3 w-3" />
                CSV
              </button>
              <button
                type="button"
                disabled={filteredAndSortedRows.length === 0}
                onClick={() =>
                  triggerDownload(
                    "synirmos-cypher.json",
                    JSON.stringify(filteredAndSortedRows, null, 2),
                    "application/json;charset=utf-8",
                  )
                }
                className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-40"
              >
                <Download className="h-3 w-3" />
                JSON
              </button>
            </div>
          </div>

          {filteredAndSortedRows.length === 0 ? (
            <div className="p-8 text-center text-xs text-slate-500">
              {result.count === 0
                ? "Query returned 0 rows."
                : "No rows match the current table filter."}
            </div>
          ) : (
            <div className="max-h-[480px] overflow-auto">
              <table className="w-full border-collapse text-left text-xs">
                <thead className="sticky top-0 z-10 bg-slate-900 text-[11px] uppercase tracking-wider text-slate-400">
                  <tr>
                    {result.columns.map((col) => {
                      const active = sortCol === col;
                      return (
                        <th
                          key={col}
                          className="border-b border-slate-800 px-3 py-2 font-semibold"
                        >
                          <button
                            type="button"
                            onClick={() => handleToggleSort(col)}
                            className="inline-flex items-center gap-1 hover:text-white"
                          >
                            <span>{col}</span>
                            {active ? (
                              sortDir === "asc" ? (
                                <ArrowUp className="h-3 w-3 text-indigo-400" />
                              ) : (
                                <ArrowDown className="h-3 w-3 text-indigo-400" />
                              )
                            ) : (
                              <ArrowUpDown className="h-3 w-3 opacity-40" />
                            )}
                          </button>
                        </th>
                      );
                    })}
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70 font-mono text-[11px] text-slate-200">
                  {filteredAndSortedRows.map((row, rowIdx) => (
                    <tr
                      key={rowIdx}
                      className="transition hover:bg-slate-900/70"
                    >
                      {result.columns.map((col) => {
                        const raw = row[col];
                        const formatted = formatCellValue(raw);
                        const cellKey = `${rowIdx}:${col}`;
                        return (
                          <td
                            key={col}
                            className="group max-w-[360px] px-3 py-2 align-top"
                          >
                            <div className="flex items-start justify-between gap-2">
                              <span
                                className={cn(
                                  "break-words",
                                  raw === null || raw === undefined
                                    ? "italic text-slate-600"
                                    : typeof raw === "number"
                                      ? "text-cyan-300"
                                      : "text-slate-200",
                                )}
                              >
                                {raw === null || raw === undefined ? "null" : formatted}
                              </span>
                              {formatted && (
                                <button
                                  type="button"
                                  title="Copy cell value"
                                  onClick={() => void handleCopyCell(cellKey, formatted)}
                                  className="shrink-0 rounded p-0.5 text-slate-500 opacity-0 transition hover:bg-slate-800 hover:text-slate-200 group-hover:opacity-100"
                                >
                                  {copiedCell === cellKey ? (
                                    <Check className="h-3 w-3 text-emerald-400" />
                                  ) : (
                                    <Copy className="h-3 w-3" />
                                  )}
                                </button>
                              )}
                            </div>
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
