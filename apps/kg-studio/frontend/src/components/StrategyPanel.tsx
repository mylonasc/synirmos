/** NER/resolution strategy picker, metadata-driven config and the run action. */

import type { Catalog, ExtractorConfig, FieldDescriptor, SourceValues } from "../api/types";
import type { StudioConfig } from "../state/useStudio";
import { FieldControl } from "./FieldControl";
import { Badge, Button, Panel } from "./primitives";

interface StrategyPanelProps {
  catalog: Catalog;
  config: StudioConfig;
  modelsSource?: SourceValues;
  running: boolean;
  stale: boolean;
  hasResult: boolean;
  hasDocument: boolean;
  savedConfigs?: ExtractorConfig[];
  onNerStrategy: (id: string) => void;
  onResolutionStrategy: (id: string) => void;
  onNerField: (key: string, value: unknown) => void;
  onResolutionField: (key: string, value: unknown) => void;
  onRefreshModels: () => void;
  onRun: () => void;
  onApplySavedConfig?: (config: ExtractorConfig) => void;
}

function splitFields(fields: FieldDescriptor[]): {
  basic: FieldDescriptor[];
  advanced: FieldDescriptor[];
} {
  return {
    basic: fields.filter((field) => !field.advanced),
    advanced: fields.filter((field) => field.advanced),
  };
}

function FieldGroup({
  fields,
  values,
  sourceValues,
  sourceError,
  onChange,
}: {
  fields: FieldDescriptor[];
  values: Record<string, unknown>;
  sourceValues?: string[];
  sourceError?: string | null;
  onChange: (key: string, value: unknown) => void;
}) {
  const { basic, advanced } = splitFields(fields);
  return (
    <div className="field-group">
      {basic.map((field) => (
        <FieldControl
          key={field.key}
          field={field}
          value={values[field.key]}
          values={values}
          sourceValues={sourceValues}
          sourceError={sourceError}
          onChange={(value) => onChange(field.key, value)}
        />
      ))}
      {advanced.length > 0 ? (
        <details className="advanced-fields">
          <summary>Advanced options ({advanced.length})</summary>
          <div className="field-group inset">
            {advanced.map((field) => (
              <FieldControl
                key={field.key}
                field={field}
                value={values[field.key]}
                values={values}
                sourceValues={sourceValues}
                sourceError={sourceError}
                onChange={(value) => onChange(field.key, value)}
              />
            ))}
          </div>
        </details>
      ) : null}
    </div>
  );
}

export function StrategyPanel({
  catalog,
  config,
  modelsSource,
  running,
  stale,
  hasResult,
  hasDocument,
  savedConfigs,
  onNerStrategy,
  onResolutionStrategy,
  onNerField,
  onResolutionField,
  onRefreshModels,
  onRun,
  onApplySavedConfig,
}: StrategyPanelProps) {
  const ner = catalog.strategies.find((item) => item.id === config.ner) ?? catalog.strategies[0];
  const resolution =
    catalog.resolutions.find((item) => item.id === config.resolution) ??
    catalog.resolutions[0];
  const usesOllamaModels = (fields: FieldDescriptor[]) =>
    fields.some((field) => field.options_source === "ollama_models");

  return (
    <Panel
      title="Strategy"
      subtitle="Proposers propose; validation and review decide."
      className="strategy-panel"
    >
      <div className="section-label">
        <span>Mention extraction</span>
        {ner?.status === "unavailable" ? <Badge tone="warn">Unavailable</Badge> : null}
      </div>
      {savedConfigs && savedConfigs.length > 0 && onApplySavedConfig ? (
        <label className="field">
          <span className="field-label">Saved extractor config</span>
          <select
            className="select"
            value=""
            onChange={(event) => {
              const chosen = savedConfigs.find((item) => item.id === event.target.value);
              if (chosen) onApplySavedConfig(chosen);
            }}
          >
            <option value="">Apply a saved configuration…</option>
            {savedConfigs.map((item) => {
              const strategy = catalog.strategies.find((entry) => entry.id === item.strategy);
              return (
                <option key={item.id} value={item.id}>
                  {item.name}
                  {strategy ? ` — ${strategy.name}` : ` — ${item.strategy}`}
                </option>
              );
            })}
          </select>
        </label>
      ) : null}
      <div className="strategy-list" role="radiogroup" aria-label="Mention extraction">
        {catalog.strategies.map((strategy) => {
          const selected = strategy.id === config.ner;
          return (
            <button
              key={strategy.id}
              type="button"
              role="radio"
              aria-checked={selected}
              className={`strategy-card ${selected ? "selected" : ""} ${
                strategy.status === "unavailable" ? "unavailable" : ""
              }`}
              onClick={() => onNerStrategy(strategy.id)}
            >
              <span className="strategy-card-head">
                <strong>{strategy.name}</strong>
                {strategy.tag ? <Badge tone="accent">{strategy.tag}</Badge> : null}
                <Badge tone={strategy.status === "ready" ? "ok" : "warn"}>
                  {strategy.status === "ready" ? "ready" : "missing dep"}
                </Badge>
              </span>
              <span className="strategy-summary">{strategy.summary}</span>
            </button>
          );
        })}
      </div>

      {ner ? (
        <>
          <ul className="detail-list">
            {ner.details.map((detail) => (
              <li key={detail}>{detail}</li>
            ))}
          </ul>
          {ner.install_hint ? (
            <p className="install-hint">
              <code>{ner.install_hint}</code>
            </p>
          ) : null}
          <FieldGroup
            fields={ner.fields}
            values={config.nerConfig}
            sourceValues={modelsSource?.values}
            sourceError={modelsSource?.error}
            onChange={onNerField}
          />
          {usesOllamaModels(ner.fields) ? (
            <Button variant="ghost" size="sm" onClick={onRefreshModels}>
              Refresh local models
            </Button>
          ) : null}
        </>
      ) : null}

      <div className="divider" />

      <div className="section-label">
        <span>Resolution preview</span>
        <Badge tone="info">visual only</Badge>
      </div>
      <label className="field">
        <select
          className="select"
          value={config.resolution}
          onChange={(event) => onResolutionStrategy(event.target.value)}
        >
          {catalog.resolutions.map((item) => (
            <option key={item.id} value={item.id}>
              {item.name}
            </option>
          ))}
        </select>
      </label>
      {resolution ? (
        <>
          <p className="muted small">{resolution.summary}</p>
          <FieldGroup
            fields={resolution.fields}
            values={config.resolutionConfig}
            onChange={onResolutionField}
          />
        </>
      ) : null}
      <p className="caveat">
        Cluster labels are a name-similarity sketch, not canonical identity. No merge is
        approved or persisted here.
      </p>

      <div className="run-bar">
        <Button
          variant="primary"
          busy={running}
          disabled={!hasDocument || !ner || ner.status === "unavailable"}
          onClick={onRun}
        >
          {running ? "Analysing…" : hasResult ? "Re-run analysis" : "Run analysis"}
        </Button>
        {hasResult && stale ? <span className="stale-hint">Inputs changed</span> : null}
      </div>
    </Panel>
  );
}
