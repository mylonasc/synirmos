/** KG Studio shell: composition, selection routing and cross-panel focus. */

import { useEffect, useMemo, useRef, useState } from "react";

import type { FocusRequest, Selection } from "./api/types";
import { DiagnosticsPanel } from "./components/DiagnosticsPanel";
import { DocumentMinimap } from "./components/DocumentMinimap";
import { DocumentView } from "./components/DocumentView";
import { ExtractorsTab } from "./components/ExtractorsTab";
import { GraphView } from "./components/GraphView";
import { Header } from "./components/Header";
import { Inspector } from "./components/Inspector";
import { SchemaPanel } from "./components/SchemaPanel";
import { SourcePanel } from "./components/SourcePanel";
import { StrategyPanel } from "./components/StrategyPanel";
import { Badge, Button, Spinner } from "./components/primitives";
import { buildMarks, mentionEntityMap } from "./lib/text";
import { useExtractorConfigs } from "./state/useExtractorConfigs";
import { useStudio } from "./state/useStudio";

function Welcome({
  onOpenSample,
  opening,
}: {
  onOpenSample: (name: string) => void;
  opening: boolean;
}) {
  return (
    <section className="panel welcome-panel">
      <div className="welcome-hero">
        <p className="eyebrow">Review workbench</p>
        <h2>See what an extraction strategy actually proposes.</h2>
        <p>
          Capture a document, choose mention and resolution strategies, then inspect the
          resulting graph against its source text. Every run is proposed evidence: nothing is
          approved, merged canonically or published.
        </p>
      </div>
      <ol className="welcome-steps">
        <li>
          <span className="step-index">1</span>
          <div>
            <strong>Capture a source</strong>
            <p>Open a sample, paste UTF-8 text or upload a Markdown / plain-text file.</p>
          </div>
        </li>
        <li>
          <span className="step-index">2</span>
          <div>
            <strong>Pick a strategy</strong>
            <p>
              Start with the offline heuristic. Ollama adds model-proposed entities and
              relations; GLiNER is available when its optional dependency is installed.
            </p>
          </div>
        </li>
        <li>
          <span className="step-index">3</span>
          <div>
            <strong>Inspect and annotate</strong>
            <p>
              Select graph nodes to see occurrences, evidence spans and cluster reasons. Add
              manual mentions or relations, then re-run.
            </p>
          </div>
        </li>
      </ol>
      <div className="welcome-actions">
        <Button variant="primary" onClick={() => onOpenSample("research")} busy={opening}>
          Open the research sample
        </Button>
        <Button variant="ghost" onClick={() => onOpenSample("contract")} busy={opening}>
          Contract sample
        </Button>
        <Button variant="ghost" onClick={() => onOpenSample("product")} busy={opening}>
          Product sample
        </Button>
      </div>
      <div className="welcome-caveats">
        <Badge tone="warn">demo, not publication</Badge>
        <Badge tone="info">full provenance</Badge>
        <Badge tone="neutral">local-first</Badge>
        <p className="muted tiny">
          Text stays in this process; the in-memory store expires documents automatically. The
          Ollama strategy sends chunks to your local Ollama endpoint only.
        </p>
      </div>
    </section>
  );
}

function HelpCard({ onClose, disclaimer }: { onClose: () => void; disclaimer: string }) {
  return (
    <div className="help-backdrop" role="presentation" onClick={onClose}>
      <div
        className="help-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="help-title"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="help-head">
          <h2 id="help-title">How to read KG Studio</h2>
          <button
            type="button"
            className="icon-button"
            aria-label="Close help"
            onClick={onClose}
          >
            ×
          </button>
        </div>
        <div className="help-body">
          <h3>Pipeline</h3>
          <p>
            The document is captured as immutable bytes, parsed and chunked. Each chunk becomes
            an extraction operation. A strategy proposes entities and relations; the library's
            validation boundary checks schema admissibility and byte grounding. Resolution then
            groups the surviving mentions for display.
          </p>
          <h3>What the graph means</h3>
          <p>
            Nodes are resolved visual clusters, not canonical identities. Edges aggregate
            relations between those clusters. Dashed edges are manual relations or chunk links.
            Toggle <em>chunks</em> to attach provenance nodes to the entities they contain.
          </p>
          <h3>Reading the document</h3>
          <p>
            Character offsets in the browser are mapped from the library's authoritative UTF-8
            byte spans. Selecting text creates a manual mention annotation. Manual annotations
            are stored separately and only enter a run when you re-run the analysis.
          </p>
          <h3>Configuration</h3>
          <p>
            Strategy fields are served by the backend, so the form always matches the
            implementation's accepted options. Changing any input marks the current result as
            stale; the graph keeps the previous run until you re-run.
          </p>
          <h3>Limits and review status</h3>
          <p className="caveat">{disclaimer}</p>
        </div>
      </div>
    </div>
  );
}

export default function App() {
  const studio = useStudio();
  const extractorConfigs = useExtractorConfigs();
  const [tab, setTab] = useState<"studio" | "extractors">("studio");
  const [selection, setSelection] = useState<Selection>(null);
  const [hiddenClasses, setHiddenClasses] = useState<Set<string>>(new Set());
  const [focus, setFocus] = useState<FocusRequest | null>(null);
  const [showHelp, setShowHelp] = useState(false);
  const [annotating, setAnnotating] = useState(false);
  const focusToken = useRef(0);

  const displayClasses = studio.result?.schema.classes ?? studio.config?.classes ?? [];
  const displayPredicates = studio.result?.schema.predicates ?? studio.config?.predicates ?? [];

  const classColors = useMemo(
    () => new Map(displayClasses.map((item) => [item.id, item.color])),
    [displayClasses],
  );

  const marks = useMemo(
    () =>
      buildMarks(
        studio.result,
        studio.document?.annotations ?? [],
        studio.result ? mentionEntityMap(studio.result.entities) : new Map<string, string>(),
      ),
    [studio.result, studio.document?.annotations],
  );

  const selectedEntityId =
    selection?.kind === "entity" ? selection.id : undefined;

  const evidenceRanges = useMemo(() => {
    if (!studio.result || !selection) return [];
    if (selection.kind === "entity") {
      const entity = studio.result.entities.find((item) => item.id === selection.id);
      return entity
        ? entity.mentions.map((mention) => ({
            start: mention.char_start,
            end: mention.char_end,
          }))
        : [];
    }
    if (selection.kind === "relation") {
      const relation = studio.result.relations.find((item) => item.id === selection.id);
      return relation
        ? relation.evidence.map((span) => ({
            start: span.char_start,
            end: span.char_end,
          }))
        : [];
    }
    if (selection.kind === "edge") {
      const edge = studio.result.graph.edges.find((item) => item.id === selection.id);
      if (!edge) return [];
      return studio.result.relations
        .filter((item) => edge.relation_ids.includes(item.id))
        .flatMap((item) =>
          item.evidence.map((span) => ({
            start: span.char_start,
            end: span.char_end,
          })),
        );
    }
    if (selection.kind === "chunk") {
      const chunk = studio.document?.chunks.find((item) => item.id === selection.id);
      return chunk ? [{ start: chunk.char_start, end: chunk.char_end }] : [];
    }
    return [];
  }, [selection, studio.result, studio.document]);

  useEffect(() => {
    setSelection(null);
    setHiddenClasses(new Set());
    setFocus(null);
  }, [studio.document?.id]);

  useEffect(() => {
    setSelection(null);
  }, [studio.result?.run_id]);

  useEffect(() => {
    if (!studio.error && !showHelp) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        if (showHelp) setShowHelp(false);
        else studio.dismissError();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [studio, showHelp]);

  function focusRange(start: number, end: number) {
    focusToken.current += 1;
    setFocus({ start, end, token: focusToken.current });
  }

  function toggleClass(classId: string) {
    setHiddenClasses((current) => {
      const next = new Set(current);
      if (next.has(classId)) next.delete(classId);
      else next.add(classId);
      return next;
    });
  }

  async function addMention(
    draft: Parameters<typeof studio.addMention>[0],
    classId: string,
  ) {
    setAnnotating(true);
    try {
      await studio.addMention(draft, classId);
    } finally {
      setAnnotating(false);
    }
  }

  if (studio.booting) {
    return (
      <div className="boot-screen">
        <div className="brand-mark large" aria-hidden="true">
          <span />
          <span />
          <span />
        </div>
        <h1>KG Studio</h1>
        <Spinner label="Loading strategies and session documents…" />
      </div>
    );
  }

  if (!studio.bootstrap) {
    return (
      <div className="boot-screen">
        <h1>Cannot reach KG Studio</h1>
        <p className="muted">
          {studio.error?.message ??
            "The studio API did not respond. Start the backend and reload this page."}
        </p>
        {studio.error?.hint ? <p className="install-hint">{studio.error.hint}</p> : null}
        <Button variant="primary" onClick={() => window.location.reload()}>
          Retry
        </Button>
      </div>
    );
  }

  const config = studio.config;

  return (
    <div className="app-shell">
      <Header
        app={studio.bootstrap.app}
        document={studio.document}
        summary={studio.runSummary}
        running={studio.running}
        stale={studio.stale}
        runId={studio.result?.run_id ?? null}
        onShowHelp={() => setShowHelp(true)}
      />

      {studio.error ? (
        <div className="banner banner-error" role="alert">
          <div>
            <strong>{studio.error.message}</strong>
            {studio.error.hint ? (
              <span className="banner-hint">{studio.error.hint}</span>
            ) : null}
          </div>
          <button
            type="button"
            className="icon-button"
            aria-label="Dismiss error"
            onClick={studio.dismissError}
          >
            ×
          </button>
        </div>
      ) : null}
      {studio.notice ? (
        <div className="banner banner-notice" role="status">
          <span>{studio.notice}</span>
          <button
            type="button"
            className="icon-button"
            aria-label="Dismiss notice"
            onClick={studio.dismissNotice}
          >
            ×
          </button>
        </div>
      ) : null}

      <nav className="tab-bar" role="tablist" aria-label="Studio sections">
        <button
          type="button"
          role="tab"
          aria-selected={tab === "studio"}
          className={`tab-button ${tab === "studio" ? "active" : ""}`}
          onClick={() => setTab("studio")}
        >
          Studio
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "extractors"}
          className={`tab-button ${tab === "extractors" ? "active" : ""}`}
          onClick={() => setTab("extractors")}
        >
          Extractors
        </button>
      </nav>

      {tab === "extractors" ? (
        <ExtractorsTab catalog={studio.bootstrap.catalog} state={extractorConfigs} />
      ) : (
      <main className="app-main">
        <aside className="sidebar" aria-label="Sources and strategies">
          <SourcePanel
            documents={studio.documents}
            activeId={studio.document?.id ?? null}
            samples={studio.bootstrap.samples}
            limits={studio.bootstrap.limits}
            opening={studio.opening}
            creating={studio.creating}
            onOpenDocument={(id) => void studio.openDocument(id)}
            onOpenSample={(name) => void studio.openSample(name)}
            onDeleteDocument={(id) => void studio.deleteDocument(id)}
            onCreateText={studio.createFromText}
            onUpload={studio.upload}
          />
          {config ? (
            <>
              <StrategyPanel
                catalog={studio.bootstrap.catalog}
                config={config}
                modelsSource={studio.modelsSource}
                running={studio.running}
                stale={studio.stale}
                hasResult={Boolean(studio.result)}
                hasDocument={Boolean(studio.document)}
                savedConfigs={extractorConfigs.configs}
                onNerStrategy={studio.setNerStrategy}
                onResolutionStrategy={studio.setResolutionStrategy}
                onNerField={studio.setNerField}
                onResolutionField={studio.setResolutionField}
                onRefreshModels={() => void studio.refreshModels()}
                onRun={() => void studio.run()}
                onApplySavedConfig={(saved) =>
                  studio.applyExtractorConfig(saved.strategy, saved.config)
                }
              />
              <SchemaPanel
                presets={studio.bootstrap.presets}
                classes={config.classes}
                predicates={config.predicates}
                presetId={config.presetId}
                onApplyPreset={studio.applyPreset}
                onChangeClasses={studio.setClasses}
                onChangePredicates={studio.setPredicates}
              />
            </>
          ) : (
            <div className="panel">
              <Spinner label="Preparing configuration…" />
            </div>
          )}
        </aside>

        <section className="center-column" aria-label="Document and graph">
          {studio.document ? (
            <>
              <DocumentView
                document={studio.document}
                result={studio.result}
                marks={marks}
                classes={displayClasses}
                classColors={classColors}
                hiddenClasses={hiddenClasses}
                selection={selection}
                selectedEntityId={selectedEntityId}
                evidenceRanges={evidenceRanges}
                focus={focus}
                adding={annotating}
                onToggleClass={toggleClass}
                onSelect={setSelection}
                onFocus={focusRange}
                onAddMention={addMention}
              />
              <section className="panel minimap-strip">
                <div className="minimap-strip-head">
                  <span className="section-label">Document overview</span>
                  <span className="tiny muted">
                    {studio.result
                      ? `${studio.result.entities.length} entities · ${studio.result.relations.length} relations`
                      : "Run to populate marks"}
                  </span>
                </div>
                <DocumentMinimap
                  document={studio.document}
                  marks={marks}
                  classColors={classColors}
                  selectedEntityId={selectedEntityId}
                  evidenceRanges={evidenceRanges}
                  orientation="horizontal"
                  onJump={(char) => focusRange(char, char + 1)}
                />
              </section>
              <GraphView
                result={studio.result}
                hiddenClasses={hiddenClasses}
                selection={selection}
                onSelect={setSelection}
              />
            </>
          ) : (
            <Welcome
              onOpenSample={(name) => void studio.openSample(name)}
              opening={studio.opening}
            />
          )}
        </section>

        <aside className="right-column" aria-label="Inspector and diagnostics">
          <Inspector
            document={studio.document}
            result={studio.result}
            selection={selection}
            predicates={displayPredicates}
            classColors={classColors}
            marks={marks}
            evidenceRanges={evidenceRanges}
            onSelect={setSelection}
            onFocus={focusRange}
            onAddRelation={studio.addRelation}
            onRemoveAnnotation={(id) => void studio.removeAnnotation(id)}
          />
          <DiagnosticsPanel
            result={studio.result}
            summary={studio.runSummary}
            document={studio.document}
          />
        </aside>
      </main>
      )}

      {showHelp ? (
        <HelpCard
          disclaimer={studio.bootstrap.app.disclaimer}
          onClose={() => setShowHelp(false)}
        />
      ) : null}
    </div>
  );
}
