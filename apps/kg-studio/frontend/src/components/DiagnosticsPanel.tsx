/** Run diagnostics: counts, resolution audit, warnings and per-chunk reports. */

import type { RunResult, RunSummary, StudioDocument } from "../api/types";
import { Badge, EmptyState, Panel, Stat } from "./primitives";

interface DiagnosticsPanelProps {
  result: RunResult | null;
  summary: RunSummary | null;
  document: StudioDocument | null;
}

function formatDuration(value: number): string {
  if (value < 1000) return `${Math.round(value)} ms`;
  return `${(value / 1000).toFixed(2)} s`;
}

function number(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

export function DiagnosticsPanel({ result, summary, document }: DiagnosticsPanelProps) {
  if (!result) {
    return (
      <Panel
        title="Diagnostics"
        subtitle="What the pipeline observed while it ran."
        className="diagnostics-panel"
      >
        <EmptyState title="No run data">
          {summary?.status === "failed"
            ? "The last run failed. Read the error banner, adjust the strategy and try again."
            : "Run an analysis to see chunk reports, coverage gaps and resolution statistics."}
        </EmptyState>
      </Panel>
    );
  }

  const diagnostics = result.diagnostics;
  const resolution = diagnostics.resolution;
  const warnings = result.warnings;
  const chunks = diagnostics.chunk_reports;

  return (
    <Panel
      title="Diagnostics"
      subtitle="Bounded review run; nothing here is published."
      className="diagnostics-panel"
      actions={<Badge tone="neutral">{formatDuration(result.duration_ms)}</Badge>}
    >
      <div className="diag-meta">
        <span className="mono tiny" title={result.run_id}>
          run {result.run_id}
        </span>
        <span className="tiny muted">
          {document?.chunk_count ?? diagnostics.chunk_count} chunks · started{" "}
          {new Date(result.created_at).toLocaleTimeString()}
        </span>
      </div>

      <div className="stat-grid">
        <Stat label="mentions" value={diagnostics.mention_count} />
        <Stat label="entities" value={diagnostics.entity_count} />
        <Stat label="relations" value={diagnostics.relation_count} />
        <Stat label="dropped self" value={diagnostics.self_relations_dropped} />
        <Stat label="manual mentions" value={diagnostics.manual_mention_count} />
        <Stat label="coverage gaps" value={diagnostics.coverage_gap_count} />
      </div>

      <div className="diag-block">
        <h4 className="subhead">Resolution</h4>
        <p className="muted small">
          {String(resolution.strategy ?? result.config.resolution_strategy)} ·{" "}
          {number(resolution.input_entities)} in → {number(resolution.output_entities)} out ·{" "}
          {number(resolution.multi_member_clusters)} multi-member cluster
          {number(resolution.multi_member_clusters) === 1 ? "" : "s"}
        </p>
        {resolution.config ? (
          <pre className="code-block">
            {JSON.stringify(resolution.config as Record<string, unknown>, null, 2)}
          </pre>
        ) : null}
      </div>

      <div className="diag-block">
        <h4 className="subhead">Chunk reports</h4>
        <div className="chunk-table">
          <div className="chunk-table-head">
            <span>chunk</span>
            <span>chars</span>
            <span>entities</span>
            <span>relations</span>
            <span>gaps</span>
          </div>
          {chunks.map((chunk) => (
            <div className="chunk-table-row" key={chunk.chunk_id}>
              <span className="mono tiny" title={chunk.chunk_id}>
                §{chunk.index + 1}
              </span>
              <span className="tiny muted">
                {chunk.char_start}–{chunk.char_end}
              </span>
              <span className="tiny">{chunk.entities}</span>
              <span className="tiny">{chunk.relations}</span>
              <span className={`tiny ${chunk.coverage_gaps > 0 ? "warn" : "muted"}`}>
                {chunk.coverage_gaps}
              </span>
            </div>
          ))}
        </div>
      </div>

      {warnings.length > 0 ? (
        <div className="diag-block">
          <h4 className="subhead">
            Warnings <span className="muted tiny">{warnings.length}</span>
          </h4>
          <ul className="warning-list">
            {warnings.map((warning, index) => (
              <li key={`${warning}-${index}`}>{warning}</li>
            ))}
          </ul>
        </div>
      ) : null}

      <div className="diag-block">
        <h4 className="subhead">Run limits</h4>
        <div className="limit-grid">
          {Object.entries(diagnostics.limits).map(([key, value]) => (
            <span key={key} className="limit">
              <span>{key.replace(/_/g, " ")}</span>
              <strong className="mono">{value}</strong>
            </span>
          ))}
        </div>
      </div>

      <div className="diag-foot">
        <span className="tiny muted">
          schema {diagnostics.schema_fingerprint.slice(0, 18)} · app v
          {diagnostics.app_version}
        </span>
        <p className="caveat">{result.disclaimer}</p>
      </div>
    </Panel>
  );
}
