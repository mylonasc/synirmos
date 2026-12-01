/** Metadata-driven form control rendered from a backend field descriptor. */

import type { FieldDescriptor } from "../api/types";

interface FieldControlProps {
  field: FieldDescriptor;
  value: unknown;
  values: Record<string, unknown>;
  sourceValues?: string[];
  sourceError?: string | null;
  onChange: (value: unknown) => void;
  disabled?: boolean;
}

function isVisible(field: FieldDescriptor, values: Record<string, unknown>): boolean {
  if (!field.visible_when) return true;
  for (const [key, expected] of Object.entries(field.visible_when)) {
    const actual = values[key];
    if (Array.isArray(expected)) {
      if (!expected.some((item) => String(item) === String(actual))) return false;
    } else if (typeof expected === "boolean") {
      if (Boolean(actual) !== expected) return false;
    } else if (String(actual ?? "") !== String(expected)) {
      return false;
    }
  }
  return true;
}

function stringValue(value: unknown): string {
  if (value === null || value === undefined) return "";
  return String(value);
}

export function FieldControl({
  field,
  value,
  values,
  sourceValues,
  sourceError,
  onChange,
  disabled = false,
}: FieldControlProps) {
  if (!isVisible(field, values)) return null;
  const help = field.help ? <span className="field-help">{field.help}</span> : null;
  const label = <span className="field-label">{field.label}</span>;

  if (field.type === "boolean") {
    return (
      <label className="field field-check">
        <span className="check-label">
          <input
            type="checkbox"
            checked={Boolean(value)}
            onChange={(event) => onChange(event.target.checked)}
            disabled={disabled}
          />
          <span>{field.label}</span>
        </span>
        {help}
      </label>
    );
  }

  if (field.type === "slider") {
    const minimum = field.min ?? 0;
    const maximum = field.max ?? 100;
    const step = field.step ?? (field.integer ? 1 : 0.1);
    const current = typeof value === "number" ? value : Number(field.default) || minimum;
    return (
      <label className="field">
        <span className="field-label">
          <span>{field.label}</span>
          <span className="field-aside mono">{current}</span>
        </span>
        <input
          type="range"
          min={minimum}
          max={maximum}
          step={step}
          value={current}
          onChange={(event) => onChange(Number(event.target.value))}
          disabled={disabled}
        />
        {help}
      </label>
    );
  }

  if (field.type === "select") {
    const options = field.options ?? [];
    const sourced = field.options_source ? (sourceValues ?? []) : [];
    const choices =
      options.length > 0
        ? options.map((option) => ({ value: option.value, label: option.label }))
        : sourced.map((item) => ({ value: item, label: item }));
    if (choices.length === 0 && field.options_source) {
      return (
        <label className="field">
          {label}
          <input
            type="text"
            value={stringValue(value)}
            placeholder={field.placeholder ?? "Type a value"}
            onChange={(event) => onChange(event.target.value)}
            disabled={disabled}
          />
          {sourceError ? <span className="field-help warn">{sourceError}</span> : null}
          {help}
        </label>
      );
    }
    return (
      <label className="field">
        {label}
        <select
          value={stringValue(value)}
          onChange={(event) => onChange(event.target.value)}
          disabled={disabled}
          className="select"
        >
          {choices.length === 0 ? <option value="">No options</option> : null}
          {choices.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
        {sourceError && field.options_source ? (
          <span className="field-help warn">{sourceError}</span>
        ) : null}
        {help}
      </label>
    );
  }

  if (field.type === "number") {
    const current = typeof value === "number" ? value : "";
    return (
      <label className="field">
        {label}
        <input
          type="number"
          value={current}
          min={field.min}
          max={field.max}
          step={field.step ?? (field.integer ? 1 : "any")}
          onChange={(event) => {
            const raw = event.target.value;
            if (raw === "") {
              onChange(field.default);
              return;
            }
            const parsed = Number(raw);
            onChange(Number.isFinite(parsed) ? parsed : field.default);
          }}
          disabled={disabled}
        />
        {help}
      </label>
    );
  }

  if (field.type === "textarea") {
    return (
      <label className="field">
        {label}
        <textarea
          rows={4}
          value={stringValue(value)}
          placeholder={field.placeholder}
          onChange={(event) => onChange(event.target.value)}
          disabled={disabled}
        />
        {help}
      </label>
    );
  }

  return (
    <label className="field">
      {label}
      <input
        type="text"
        value={stringValue(value)}
        placeholder={field.placeholder}
        onChange={(event) => onChange(event.target.value)}
        disabled={disabled}
      />
      {help}
    </label>
  );
}
