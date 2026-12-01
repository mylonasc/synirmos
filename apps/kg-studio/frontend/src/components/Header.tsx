/** Top bar: identity, document context, run state and exports. */

import { api } from "../api/client";
import type { AppInfo, RunSummary, StudioDocument } from "../api/types";
import { Badge, Button } from "./primitives";

function ExportMenu({ runId }: { runId: string }) {
  return (
    <details className="export-menu">
      <summary className="button button-subtle button-sm">Export</summary>
      <div className="export-list">
        <a href={api.exportUrl(runId, "json")} download>
          JSON
          <small>Full result payload</small>
        </a>
        <a href={api.exportUrl(runId, "markdown")} download>
          Markdown
          <small>Readable review report</small>
        </a>
        <a href={api.exportUrl(runId, "csv")} download>
          CSV
          <small>One row per relation</small>
        </a>
      </div>
    </details>
  );
}

interface HeaderProps {
  app: AppInfo | null;
  document: StudioDocument | null;
  summary: RunSummary | null;
  running: boolean;
  stale: boolean;
  runId: string | null;
  onShowHelp: () => void;
}

export function Header({
  app,
  document,
  summary,
  running,
  stale,
  runId,
  onShowHelp,
}: HeaderProps) {
  return (
    <header className="app-header">
      <div className="brand">
        <div className="brand-mark" aria-hidden="true">
          <span />
          <span />
          <span />
        </div>
        <div>
          <h1>KG Studio</h1>
          <p>Synirmos extraction workbench</p>
        </div>
      </div>

      <div className="header-context">
        {document ? (
          <>
            <span className="header-doc" title={document.title}>
              {document.title}
            </span>
            <Badge tone="neutral">{document.media_type.replace("text/", "")}</Badge>
            <span className="header-meta">
              {document.char_count.toLocaleString()} chars · {document.chunk_count} chunk
              {document.chunk_count === 1 ? "" : "s"}
            </span>
          </>
        ) : (
          <span className="header-meta">No document open</span>
        )}
      </div>

      <div className="header-actions">
        {running ? (
          <Badge tone="info">
            <span className="pulse" /> Analysing
          </Badge>
        ) : summary?.status === "failed" ? (
          <Badge tone="danger">Run failed</Badge>
        ) : stale ? (
          <Badge tone="warn">Config changed since run</Badge>
        ) : runId ? (
          <Badge tone="ok">Result current</Badge>
        ) : null}
        {runId ? <ExportMenu runId={runId} /> : null}
        <Button variant="ghost" size="sm" onClick={onShowHelp}>
          About
        </Button>
        {app ? <span className="app-version">v{app.version}</span> : null}
      </div>
    </header>
  );
}
