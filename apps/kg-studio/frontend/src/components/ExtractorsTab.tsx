/** Extractor configuration tab: seeded presets, editable copies and live tests. */

import { useState } from "react";

import type {
  Catalog,
  ExtractorConfig,
  ExtractorTestResult,
  FieldDescriptor,
  StrategyDescriptor,
} from "../api/types";
import type { ExtractorConfigState } from "../state/useExtractorConfigs";
import { FieldControl } from "./FieldControl";
import { Badge, Button, EmptyState, Panel, Spinner } from "./primitives";

interface ExtractorsTabProps {
  catalog: Catalog;
  state: ExtractorConfigState;
}

function splitFields(fields: FieldDescriptor[]) {
  return {
    basic: fields.filter((field) => !field.advanced),
    advanced: fields.filter((field) => field.advanced),
  };
}

function FieldForm({
  fields,
  values,
  catalog,
  onChange,
}: {
  fields: FieldDescriptor[];
  values: Record<string, unknown>;
  catalog: Catalog;
  onChange: (key: string, value: unknown) => void;
}) {
  const { basic, advanced } = splitFields(fields);
  const source = catalog.sources?.ollama_models;
  const render = (field: FieldDescriptor) => (
    <FieldControl
      key={field.key}
      field={field}
      value={values[field.key] ?? field.default}
      values={values}
      sourceValues={source?.values}
      sourceError={source?.error}
      onChange={(value) => onChange(field.key, value)}
    />
  );
  return (
    <div className="field-group">
      {basic.map(render)}
      {advanced.length > 0 ? (
        <details className="advanced-fields">
          <summary>Advanced options ({advanced.length})</summary>
          <div className="field-group inset">{advanced.map(render)}</div>
        </details>
      ) : null}
    </div>
  );
}

function strategyOf(catalog: Catalog, id: string): StrategyDescriptor | undefined {
  return catalog.strategies.find((item) => item.id === id);
}

function defaultValues(fields: FieldDescriptor[]): Record<string, unknown> {
  const values: Record<string, unknown> = {};
  for (const field of fields) values[field.key] = field.default;
  return values;
}

function summaryChips(config: ExtractorConfig, strategy?: StrategyDescriptor) {
  if (!strategy) return [];
  return strategy.fields
    .filter((field) => !field.advanced)
    .map((field) => {
      const value = config.config[field.key] ?? field.default;
      return `${field.label}: ${String(value)}`;
    });
}

function TestResultBlock({ result }: { result: ExtractorTestResult }) {
  return (
    <div className={`test-result ${result.ok ? "test-ok" : "test-fail"}`} role="status">
      <Badge tone={result.ok ? "ok" : "danger"}>{result.ok ? "working" : "not working"}</Badge>
      <ul className="test-checks">
        {result.checks.map((check) => (
          <li key={check.name} className={check.ok ? "check-ok" : "check-fail"}>
            <strong>{check.ok ? "✓" : "✕"}</strong>
            <span>
              {check.name}
              {check.detail ? <em className="check-detail">{check.detail}</em> : null}
              {check.probe ? (
                <em className="check-detail">
                  {check.probe.entities} entities · {check.probe.relations} relations ·{" "}
                  {check.probe.backend_calls} model call(s) · {check.probe.duration_ms} ms
                </em>
              ) : null}
            </span>
          </li>
        ))}
      </ul>
      {result.models && result.models.length > 0 ? (
        <p className="tiny muted">Installed models: {result.models.slice(0, 12).join(", ")}</p>
      ) : null}
    </div>
  );
}

function ConfigCard({
  config,
  catalog,
  state,
}: {
  config: ExtractorConfig;
  catalog: Catalog;
  state: ExtractorConfigState;
}) {
  const [editing, setEditing] = useState(false);
  const strategy = strategyOf(catalog, config.strategy);
  const [draft, setDraft] = useState(() => ({
    name: config.name,
    strategy: config.strategy,
    config: { ...defaultValues(strategy?.fields ?? []), ...config.config },
  }));
  const draftStrategy = strategyOf(catalog, draft.strategy);
  const busy = state.busyId === config.id;
  const testing = state.testingId === config.id;
  const testResult = state.testResults[config.id];

  function startEdit() {
    const nextStrategy = strategyOf(catalog, config.strategy);
    setDraft({
      name: config.name,
      strategy: config.strategy,
      config: { ...defaultValues(nextStrategy?.fields ?? []), ...config.config },
    });
    setEditing(true);
  }

  return (
    <article className={`config-card ${config.builtin ? "config-builtin" : ""}`}>
      <div className="config-head">
        <strong>{editing ? "" : config.name}</strong>
        {strategy ? (
          <Badge tone="accent" title={`strategy: ${strategy.name}`}>
            {strategy.name}
          </Badge>
        ) : (
          <Badge tone="warn">unknown strategy</Badge>
        )}
        {strategy?.status === "unavailable" ? <Badge tone="warn">missing dep</Badge> : null}
        {config.builtin ? <Badge tone="info">built-in</Badge> : null}
        {config.edited ? <Badge tone="warn">edited</Badge> : null}
      </div>
      {!editing && strategy ? (
        <ul className="config-summary">
          {summaryChips(config, strategy).map((chip) => (
            <li key={chip}>{chip}</li>
          ))}
        </ul>
      ) : null}
      {editing ? (
        <div className="config-editor">
          <label className="field">
            <span className="field-label">Name</span>
            <input
              className="input"
              value={draft.name}
              maxLength={120}
              onChange={(event) => setDraft({ ...draft, name: event.target.value })}
            />
          </label>
          <label className="field">
            <span className="field-label">Extractor</span>
            <select
              className="select"
              value={draft.strategy}
              onChange={(event) => {
                const next = strategyOf(catalog, event.target.value);
                setDraft({
                  strategy: event.target.value,
                  name: draft.name,
                  config: { ...defaultValues(next?.fields ?? []) },
                });
              }}
            >
              {catalog.strategies.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                  {item.status === "unavailable" ? " (missing dep)" : ""}
                </option>
              ))}
            </select>
          </label>
          {draftStrategy ? (
            <FieldForm
              fields={draftStrategy.fields}
              values={draft.config}
              catalog={catalog}
              onChange={(key, value) =>
                setDraft((current) => ({ ...current, config: { ...current.config, [key]: value } }))
              }
            />
          ) : null}
          <div className="config-actions">
            <Button
              variant="primary"
              size="sm"
              busy={busy}
              onClick={() =>
                void state
                  .update(config.id, {
                    name: draft.name.trim() || config.name,
                    strategy: draft.strategy,
                    config: draft.config,
                  })
                  .then((saved) => {
                    if (saved) setEditing(false);
                  })
              }
            >
              Save
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setEditing(false)}>
              Cancel
            </Button>
          </div>
        </div>
      ) : (
        <div className="config-actions">
          <Button
            variant="subtle"
            size="sm"
            busy={testing}
            onClick={() => void state.runTest(config.id)}
          >
            {testing ? "Testing…" : "Test"}
          </Button>
          <Button variant="ghost" size="sm" onClick={startEdit}>
            Edit
          </Button>
          <Button
            variant="ghost"
            size="sm"
            busy={state.busyId === "new"}
            onClick={() =>
              void state.create(
                `${config.name} (copy)`,
                config.strategy,
                { ...defaultValues(strategy?.fields ?? []), ...config.config },
              )
            }
          >
            Duplicate
          </Button>
          {config.builtin ? (
            <Button variant="ghost" size="sm" onClick={() => void state.reset(config.id)}>
              Reset
            </Button>
          ) : (
            <Button variant="danger" size="sm" onClick={() => void state.remove(config.id)}>
              Delete
            </Button>
          )}
        </div>
      )}
      {testResult ? <TestResultBlock result={testResult} /> : null}
      {testing ? <Spinner label="Probing this backend (a first run may download weights)…" /> : null}
      {strategy?.status === "unavailable" && strategy.install_hint ? (
        <p className="install-hint">
          <code>{strategy.install_hint}</code>
        </p>
      ) : null}
    </article>
  );
}

function NewConfigCard({ catalog, state }: { catalog: Catalog; state: ExtractorConfigState }) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [strategyId, setStrategyId] = useState(catalog.strategies[0]?.id ?? "heuristic");
  const strategy = strategyOf(catalog, strategyId);
  const [values, setValues] = useState<Record<string, unknown>>(() =>
    defaultValues(strategy?.fields ?? []),
  );

  if (!open) {
    return (
      <article className="config-card config-new">
        <div className="config-head">
          <strong>New configuration</strong>
        </div>
        <p className="muted small">
          Start from a strategy default, or duplicate an existing preset and tune it.
        </p>
        <div className="config-actions">
          <Button variant="primary" size="sm" onClick={() => setOpen(true)}>
            Create
          </Button>
        </div>
      </article>
    );
  }

  return (
    <article className="config-card config-new">
      <div className="config-head">
        <strong>New configuration</strong>
      </div>
      <label className="field">
        <span className="field-label">Name</span>
        <input
          className="input"
          value={name}
          maxLength={120}
          placeholder="My GLiNER run"
          onChange={(event) => setName(event.target.value)}
        />
      </label>
      <label className="field">
        <span className="field-label">Extractor</span>
        <select
          className="select"
          value={strategyId}
          onChange={(event) => {
            const next = strategyOf(catalog, event.target.value);
            setStrategyId(event.target.value);
            setValues(defaultValues(next?.fields ?? []));
          }}
        >
          {catalog.strategies.map((item) => (
            <option key={item.id} value={item.id}>
              {item.name}
              {item.status === "unavailable" ? " (missing dep)" : ""}
            </option>
          ))}
        </select>
      </label>
      {strategy ? (
        <FieldForm
          fields={strategy.fields}
          values={values}
          catalog={catalog}
          onChange={(key, value) => setValues((current) => ({ ...current, [key]: value }))}
        />
      ) : null}
      <div className="config-actions">
        <Button
          variant="primary"
          size="sm"
          busy={state.busyId === "new"}
          disabled={!name.trim()}
          onClick={() =>
            void state.create(name.trim(), strategyId, values).then((created) => {
              if (created) {
                setOpen(false);
                setName("");
              }
            })
          }
        >
          Save configuration
        </Button>
        <Button variant="ghost" size="sm" onClick={() => setOpen(false)}>
          Cancel
        </Button>
      </div>
    </article>
  );
}

export function ExtractorsTab({ catalog, state }: ExtractorsTabProps) {
  return (
    <section className="extractors-tab" aria-label="Extractor configurations">
      <Panel
        title="Extractor configurations"
        subtitle="Named presets per extractor. Built-ins can be edited, copied and reset; copies are fully yours. Test answers: does this backend actually work here?"
      >
        {state.error ? (
          <div className="banner banner-error" role="alert">
            <div>
              <strong>{state.error.message}</strong>
              {state.error.hint ? <span className="banner-hint">{state.error.hint}</span> : null}
            </div>
            <button
              type="button"
              className="icon-button"
              aria-label="Dismiss error"
              onClick={state.dismissError}
            >
              ×
            </button>
          </div>
        ) : null}
        {state.loading ? (
          <Spinner label="Loading extractor configurations…" />
        ) : state.configs.length === 0 ? (
          <EmptyState title="No configurations yet">
            Use the card below to create one.
          </EmptyState>
        ) : (
          <div className="extractors-grid">
            {state.configs.map((config) => (
              <ConfigCard key={config.id} config={config} catalog={catalog} state={state} />
            ))}
            <NewConfigCard catalog={catalog} state={state} />
          </div>
        )}
        <p className="caveat">
          Configurations store only strategy settings (endpoints, checkpoints, thresholds). The
          extraction schema stays under the Studio tab's vocabulary controls; applying a preset
          never changes your classes or predicates.
        </p>
      </Panel>
    </section>
  );
}
