/** Document acquisition: samples, paste, upload and recent session documents. */

import { useRef, useState } from "react";
import type { ChangeEvent, DragEvent } from "react";

import type {
  DocumentSummary,
  MediaType,
  SampleInfo,
  StudioLimits,
} from "../api/types";
import { Badge, Button, EmptyState, Panel } from "./primitives";

type SourceTab = "samples" | "paste" | "upload";

interface SourcePanelProps {
  documents: DocumentSummary[];
  activeId: string | null;
  samples: SampleInfo[];
  limits: StudioLimits | null;
  opening: boolean;
  creating: boolean;
  onOpenDocument: (id: string) => void;
  onOpenSample: (name: string) => void;
  onDeleteDocument: (id: string) => void;
  onCreateText: (
    text: string,
    title: string,
    mediaType: MediaType,
  ) => Promise<void>;
  onUpload: (file: File, title?: string) => Promise<void>;
}

function formatBytes(value: number): string {
  if (value >= 1024 * 1024) return `${(value / (1024 * 1024)).toFixed(1)} MiB`;
  if (value >= 1024) return `${Math.round(value / 1024)} KiB`;
  return `${value} B`;
}

export function SourcePanel({
  documents,
  activeId,
  samples,
  limits,
  opening,
  creating,
  onOpenDocument,
  onOpenSample,
  onDeleteDocument,
  onCreateText,
  onUpload,
}: SourcePanelProps) {
  const [tab, setTab] = useState<SourceTab>("samples");
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  const [mediaType, setMediaType] = useState<MediaType>("text/markdown");
  const [uploadTitle, setUploadTitle] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [dragging, setDragging] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const maxChars = limits?.max_text_chars ?? 200000;
  const maxBytes = limits?.max_upload_bytes ?? 524288;

  async function submitText() {
    if (!text.trim()) return;
    try {
      await onCreateText(text, title.trim() || "Pasted document", mediaType);
      setText("");
      setTitle("");
    } catch {
      // The shared error banner reports the server message.
    }
  }

  async function submitUpload() {
    if (!file) return;
    try {
      await onUpload(file, uploadTitle.trim() || undefined);
      setFile(null);
      setUploadTitle("");
      if (inputRef.current) inputRef.current.value = "";
    } catch {
      // The shared error banner reports the server message.
    }
  }

  function acceptFiles(files: FileList | null) {
    const next = files?.[0];
    if (!next) return;
    setFile(next);
    if (!uploadTitle) {
      setUploadTitle(next.name.replace(/\.[^.]+$/, ""));
    }
  }

  function handleDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
    acceptFiles(event.dataTransfer.files);
  }

  return (
    <Panel title="Source" subtitle="Capture text, then run a review." className="source-panel">
      <div className="tabs" role="tablist" aria-label="Document source">
        {(["samples", "paste", "upload"] as SourceTab[]).map((value) => (
          <button
            key={value}
            type="button"
            role="tab"
            aria-selected={tab === value}
            className={tab === value ? "tab active" : "tab"}
            onClick={() => setTab(value)}
          >
            {value === "samples" ? "Samples" : value === "paste" ? "Paste" : "Upload"}
          </button>
        ))}
      </div>

      {tab === "samples" ? (
        <div className="sample-list">
          {samples.map((sample) => (
            <button
              key={sample.name}
              type="button"
              className="sample"
              onClick={() => void onOpenSample(sample.name)}
              disabled={opening}
            >
              <strong>{sample.title}</strong>
              <span>{sample.description}</span>
            </button>
          ))}
        </div>
      ) : null}

      {tab === "paste" ? (
        <div className="stack">
          <label className="field">
            <span className="field-label">
              <span>Title</span>
              <span className="field-aside">optional</span>
            </span>
            <input
              type="text"
              value={title}
              placeholder="Pasted document"
              onChange={(event) => setTitle(event.target.value)}
            />
          </label>
          <div className="segmented" role="group" aria-label="Media type">
            {(["text/markdown", "text/plain"] as MediaType[]).map((value) => (
              <button
                key={value}
                type="button"
                className={mediaType === value ? "active" : ""}
                onClick={() => setMediaType(value)}
              >
                {value === "text/markdown" ? "Markdown" : "Plain text"}
              </button>
            ))}
          </div>
          <label className="field">
            <span className="field-label">
              <span>Text</span>
              <span className={`field-aside ${text.length > maxChars ? "danger" : ""}`}>
                {text.length.toLocaleString()} / {maxChars.toLocaleString()}
              </span>
            </span>
            <textarea
              rows={8}
              value={text}
              placeholder="Paste a contract, article, notes or any UTF-8 text…"
              onChange={(event) => setText(event.target.value)}
            />
          </label>
          <Button
            variant="primary"
            busy={creating}
            disabled={!text.trim() || text.length > maxChars}
            onClick={() => void submitText()}
          >
            Capture text
          </Button>
        </div>
      ) : null}

      {tab === "upload" ? (
        <div className="stack">
          <div
            className={`dropzone ${dragging ? "dragging" : ""}`}
            onDragOver={(event) => {
              event.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={handleDrop}
            onClick={() => inputRef.current?.click()}
            role="button"
            tabIndex={0}
            onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") inputRef.current?.click();
            }}
          >
            <strong>{file ? file.name : "Drop a .md or .txt file"}</strong>
            <span>
              {file
                ? `${formatBytes(file.size)} selected`
                : `UTF-8 text up to ${formatBytes(maxBytes)}`}
            </span>
            <input
              ref={inputRef}
              type="file"
              accept=".md,.markdown,.txt,text/plain,text/markdown"
              hidden
              onChange={(event: ChangeEvent<HTMLInputElement>) =>
                acceptFiles(event.target.files)
              }
            />
          </div>
          <label className="field">
            <span className="field-label">
              <span>Title</span>
              <span className="field-aside">optional</span>
            </span>
            <input
              type="text"
              value={uploadTitle}
              placeholder="Derived from the filename"
              onChange={(event) => setUploadTitle(event.target.value)}
            />
          </label>
          <Button variant="primary" busy={creating} disabled={!file} onClick={() => void submitUpload()}>
            Upload document
          </Button>
        </div>
      ) : null}

      <div className="divider" />

      <div className="section-label">
        <span>Session documents</span>
        <Badge tone="neutral">{documents.length}</Badge>
      </div>
      {documents.length === 0 ? (
        <EmptyState title="Nothing captured yet">
          Open a sample or paste text to begin.
        </EmptyState>
      ) : (
        <ul className="document-list">
          {documents.map((item) => (
            <li key={item.id} className={item.id === activeId ? "active" : ""}>
              <button
                type="button"
                className="document-open"
                onClick={() => void onOpenDocument(item.id)}
                disabled={opening && item.id !== activeId}
              >
                <strong>{item.title}</strong>
                <span>
                  {item.char_count.toLocaleString()} chars · {item.chunk_count} chunks
                  {item.annotations.length > 0
                    ? ` · ${item.annotations.length} annotation${item.annotations.length === 1 ? "" : "s"}`
                    : ""}
                </span>
              </button>
              <button
                type="button"
                className="icon-button"
                title="Remove document"
                aria-label={`Remove ${item.title}`}
                onClick={() => {
                  if (window.confirm(`Remove “${item.title}” from the session?`)) {
                    onDeleteDocument(item.id);
                  }
                }}
              >
                ×
              </button>
            </li>
          ))}
        </ul>
      )}
      {limits ? (
        <p className="limits">
          Limits: {maxChars.toLocaleString()} characters · {formatBytes(maxBytes)} upload ·{" "}
          {limits.max_chunks} chunks
        </p>
      ) : null}
    </Panel>
  );
}
