import { useState, type ReactNode } from "react";
import { HelpCircle } from "lucide-react";

/** Accessible hover/focus tooltip: explanations for schema terms, examples, and syntax. */
export function Hint({ children, title }: { children?: ReactNode; title: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <span
      className="hint"
      tabIndex={0}
      role="button"
      aria-label="Show explanation"
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
      onFocus={() => setOpen(true)}
      onBlur={() => setOpen(false)}
    >
      {children ?? <HelpCircle aria-hidden="true" />}
      {open && (
        <span className="bubble" role="tooltip">
          {title}
        </span>
      )}
    </span>
  );
}
