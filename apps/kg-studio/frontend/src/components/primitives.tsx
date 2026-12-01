/** Small presentational primitives shared by every studio panel. */

import type { ButtonHTMLAttributes, ReactNode } from "react";

interface PanelProps {
  title?: string;
  subtitle?: string;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
  collapsible?: boolean;
  defaultOpen?: boolean;
}

export function Panel({
  title,
  subtitle,
  actions,
  children,
  className = "",
  bodyClassName = "",
  collapsible = false,
  defaultOpen = true,
}: PanelProps) {
  const header = title ? (
    <div className="panel-head">
      <div className="panel-heading">
        <h2>{title}</h2>
        {subtitle ? <p>{subtitle}</p> : null}
      </div>
      {actions ? <div className="panel-actions">{actions}</div> : null}
    </div>
  ) : null;

  if (collapsible) {
    return (
      <details className={`panel ${className}`} open={defaultOpen}>
        <summary className="panel-summary">
          <span>
            <strong>{title}</strong>
            {subtitle ? <small>{subtitle}</small> : null}
          </span>
          <span aria-hidden="true" className="chevron" />
        </summary>
        <div className={`panel-body ${bodyClassName}`}>{children}</div>
      </details>
    );
  }

  return (
    <section className={`panel ${className}`}>
      {header}
      <div className={`panel-body ${bodyClassName}`}>{children}</div>
    </section>
  );
}

type ButtonVariant = "primary" | "ghost" | "subtle" | "danger";
type ButtonSize = "sm" | "md";

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  busy?: boolean;
}

export function Button({
  variant = "subtle",
  size = "md",
  busy = false,
  className = "",
  children,
  disabled,
  ...rest
}: ButtonProps) {
  return (
    <button
      type="button"
      className={`button button-${variant} button-${size} ${className}`.trim()}
      disabled={disabled || busy}
      {...rest}
    >
      {busy ? <Spinner inline /> : null}
      {children}
    </button>
  );
}

type BadgeTone = "neutral" | "accent" | "ok" | "warn" | "danger" | "info";

export function Badge({
  tone = "neutral",
  children,
  title,
}: {
  tone?: BadgeTone;
  children: ReactNode;
  title?: string;
}) {
  return (
    <span className={`badge badge-${tone}`} title={title}>
      {children}
    </span>
  );
}

export function Spinner({ inline = false, label }: { inline?: boolean; label?: string }) {
  if (inline) return <span className="spinner spinner-inline" aria-hidden="true" />;
  return (
    <span className="spinner-wrap" role="status">
      <span className="spinner" aria-hidden="true" />
      {label ? <span>{label}</span> : null}
    </span>
  );
}

export function EmptyState({
  title,
  children,
}: {
  title: string;
  children?: ReactNode;
}) {
  return (
    <div className="empty-state">
      <strong>{title}</strong>
      {children ? <div>{children}</div> : null}
    </div>
  );
}

export function Field({
  label,
  help,
  children,
  aside,
}: {
  label: string;
  help?: string;
  children: ReactNode;
  aside?: ReactNode;
}) {
  return (
    <label className="field">
      <span className="field-label">
        <span>{label}</span>
        {aside ? <span className="field-aside">{aside}</span> : null}
      </span>
      {children}
      {help ? <span className="field-help">{help}</span> : null}
    </label>
  );
}

export function Stat({ label, value, hint }: { label: string; value: ReactNode; hint?: string }) {
  return (
    <div className="stat" title={hint}>
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}

export function Dot({ color }: { color: string }) {
  return <span className="dot" style={{ background: color }} aria-hidden="true" />;
}
