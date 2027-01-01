import { useState } from "react";
import { Copy } from "lucide-react";

export function CopyAction({ label, prepare }: { label: string; prepare: () => string | Promise<string> }) {
  const [status, setStatus] = useState<"idle" | "pending" | "copied" | "error">("idle");
  const [manual, setManual] = useState("");

  async function copy() {
    setStatus("pending");
    setManual("");
    try {
      const text = await prepare();
      try {
        await navigator.clipboard.writeText(text);
        setStatus("copied");
      } catch {
        setManual(text);
        setStatus("idle");
      }
    } catch {
      setStatus("error");
    }
  }

  return (
    <div className="copy-action">
      <button className="chip" type="button" onClick={copy} disabled={status === "pending"}>
        <Copy size={13} /> {label}
      </button>
      {status === "pending" && <span className="status" role="status">Preparing…</span>}
      {status === "copied" && <span className="status" role="status">Copied</span>}
      {status === "error" && <span className="status error" role="alert">Could not prepare the text. Try again.</span>}
      {manual && (
        <label className="status">Clipboard unavailable. Copy this text manually:
          <textarea aria-label={`${label} text`} className="mono" value={manual} readOnly rows={4}
            onFocus={(event) => event.currentTarget.select()} />
        </label>
      )}
    </div>
  );
}
