/** Annotatable document reader with character-accurate spans and chunk guides. */

import { useEffect, useMemo, useRef, useState } from "react";
import type { CSSProperties } from "react";

import type {
  ClassSpec,
  RunResult,
  Selection,
  StudioDocument,
} from "../api/types";
import type { TextMark, TextSegment } from "../lib/text";
import { buildLines, buildSegments, lineIndexFor, truncate } from "../lib/text";
import type { AnnotationDraft } from "../state/useStudio";
import { Button, Panel } from "./primitives";

interface DocumentViewProps {
  document: StudioDocument;
  result: RunResult | null;
  marks: TextMark[];
  classes: ClassSpec[];
  classColors: Map<string, string>;
  hiddenClasses: Set<string>;
  selection: Selection;
  selectedEntityId?: string;
  evidenceRanges: Array<{ start: number; end: number }>;
  focus: { start: number; end: number; token: number } | null;
  adding: boolean;
  onToggleClass: (classId: string) => void;
  onSelect: (selection: Selection) => void;
  onFocus: (start: number, end: number) => void;
  onAddMention: (draft: AnnotationDraft, classId: string) => Promise<void>;
}

function markStyle(mark: TextMark | undefined, classColors: Map<string, string>): CSSProperties {
  if (!mark) return {};
  const color = classColors.get(mark.classId) ?? "#7dd3fc";
  return {
    "--mark-color": color,
    backgroundColor: `${color}33`,
  } as CSSProperties;
}

function offsetFromNode(node: Node, offset: number): number | null {
  if (node.nodeType === Node.TEXT_NODE) {
    const holder = node.parentElement?.closest<HTMLElement>("[data-offset]");
    if (holder?.dataset.offset) {
      const base = Number(holder.dataset.offset);
      if (Number.isFinite(base)) {
        return base + Math.min(offset, (node.textContent ?? "").length);
      }
    }
  }
  const element = node instanceof Element ? node : node.parentElement;
  if (!element) return null;
  const line = element.closest<HTMLElement>(".doc-line");
  const text = line?.querySelector<HTMLElement>(".doc-text");
  if (!line?.dataset.start || !text || !text.contains(node)) return null;
  const base = Number(line.dataset.start);
  if (!Number.isFinite(base)) return null;
  const range = window.document.createRange();
  try {
    range.setStart(text, 0);
    range.setEnd(node, offset);
  } catch {
    return null;
  }
  return base + range.toString().length;
}

export function DocumentView({
  document,
  result,
  marks,
  classes,
  classColors,
  hiddenClasses,
  selection,
  selectedEntityId,
  evidenceRanges,
  focus,
  adding,
  onToggleClass,
  onSelect,
  onFocus,
  onAddMention,
}: DocumentViewProps) {
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const [pending, setPending] = useState<AnnotationDraft | null>(null);
  const [annotationClass, setAnnotationClass] = useState("");
  const [flash, setFlash] = useState<number | null>(null);
  const [flashLine, setFlashLine] = useState<number | null>(null);

  const lines = useMemo(() => buildLines(document.text), [document.text]);

  const lineMarks = useMemo(() => {
    const grouped: TextMark[][] = lines.map(() => []);
    let addPointer = 0;
    let active: TextMark[] = [];
    for (let index = 0; index < lines.length; index += 1) {
      const line = lines[index];
      if (!line) continue;
      active = active.filter((mark) => mark.end > line.start);
      while (addPointer < marks.length) {
        const mark = marks[addPointer];
        if (!mark || mark.start >= line.end) break;
        if (mark.end > line.start) active.push(mark);
        addPointer += 1;
      }
      grouped[index] = active;
    }
    return grouped;
  }, [lines, marks]);

  const chunkAtLine = useMemo(() => {
    const chunks = document.chunks;
    if (chunks.length === 0) return [];
    let pointer = 0;
    return lines.map((line) => {
      while (pointer < chunks.length - 1) {
        const chunk = chunks[pointer];
        if (!chunk || line.start < chunk.char_end) break;
        pointer += 1;
      }
      return chunks[pointer];
    });
  }, [document.chunks, lines]);

  useEffect(() => {
    setPending(null);
    setFlash(null);
    setFlashLine(null);
  }, [document.id]);

  useEffect(() => {
    if (!pending) return;
    if (!classes.some((item) => item.id === annotationClass)) {
      setAnnotationClass(classes[0]?.id ?? "");
    }
  }, [pending, classes, annotationClass]);

  useEffect(() => {
    if (!focus) return;
    const lineIndex = lineIndexFor(lines, focus.start);
    const scroll = bodyRef.current?.parentElement;
    const line = bodyRef.current?.querySelector<HTMLElement>(
      `[data-line="${lineIndex}"]`,
    );
    if (line && scroll) {
      const lineRect = line.getBoundingClientRect();
      const scrollRect = scroll.getBoundingClientRect();
      const top = scroll.scrollTop + (lineRect.top - scrollRect.top) - scroll.clientHeight / 3;
      scroll.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
    }
    setFlash(focus.token);
    setFlashLine(lineIndex);
    const timer = window.setTimeout(() => {
      setFlash(null);
      setFlashLine(null);
    }, 1400);
    return () => window.clearTimeout(timer);
  }, [focus, lines]);

  const counts = useMemo(() => {
    const totals = new Map<string, number>();
    for (const mark of marks) {
      totals.set(mark.classId, (totals.get(mark.classId) ?? 0) + 1);
    }
    return totals;
  }, [marks]);

  function handleSelection() {
    const selectionState = window.getSelection();
    if (!selectionState || selectionState.isCollapsed || selectionState.rangeCount === 0) {
      setPending(null);
      return;
    }
    const range = selectionState.getRangeAt(0);
    const body = bodyRef.current;
    if (!body || !body.contains(range.commonAncestorContainer)) {
      setPending(null);
      return;
    }
    const first = offsetFromNode(range.startContainer, range.startOffset);
    const second = offsetFromNode(range.endContainer, range.endOffset);
    if (first === null || second === null) return;
    let start = Math.min(first, second);
    let end = Math.max(first, second);
    const raw = document.text.slice(start, end);
    const lead = raw.length - raw.trimStart().length;
    const trail = raw.length - raw.trimEnd().length;
    start += lead;
    end -= trail;
    if (end <= start) {
      setPending(null);
      return;
    }
    setPending({ start, end, text: document.text.slice(start, end) });
  }

  async function submitMention() {
    if (!pending || !annotationClass) return;
    try {
      await onAddMention(pending, annotationClass);
      setPending(null);
      window.getSelection()?.removeAllRanges();
    } catch {
      // The shared error banner reports the server message.
    }
  }

  function renderSegment(segment: TextSegment) {
    const mark = segment.mark;
    if (!mark) return segment.text;
    const classNames = ["mark"];
    if (mark.manual) classNames.push("manual");
    if (mark.origin === "mixed") classNames.push("mixed");
    if (mark.entityId && mark.entityId === selectedEntityId) classNames.push("selected");
    if (
      evidenceRanges.some(
        (range) => mark.start < range.end && mark.end > range.start,
      )
    ) {
      classNames.push("evidence");
    }
    return (
      <mark
        key={`${segment.start}-${segment.end}-${mark.id}`}
        data-offset={segment.start}
        className={classNames.join(" ")}
        style={markStyle(mark, classColors)}
        title={`${mark.label} · ${mark.classId} · ${mark.origin}`}
        onClick={(event) => {
          event.stopPropagation();
          if (mark.entityId) {
            onSelect({ kind: "entity", id: mark.entityId });
          }
        }}
      >
        {segment.text}
      </mark>
    );
  }

  return (
    <Panel
      title="Document"
      subtitle="Select text to annotate; marks show the latest run."
      className="document-panel"
      bodyClassName="document-body"
      actions={
        <span className="tiny muted">
          {document.chunks.length} chunk{document.chunks.length === 1 ? "" : "s"}
        </span>
      }
    >
      <div className="document-toolbar">
        <div className="class-filters">
          {classes.map((item) => {
            const hidden = hiddenClasses.has(item.id);
            return (
              <button
                key={item.id}
                type="button"
                className={`filter-chip ${hidden ? "off" : ""}`}
                title={`Toggle ${item.name}`}
                onClick={() => onToggleClass(item.id)}
              >
                <span
                  className="dot"
                  style={{ background: classColors.get(item.id) ?? item.color }}
                />
                {item.name || item.id}
                <span className="filter-count">{counts.get(item.id) ?? 0}</span>
              </button>
            );
          })}
        </div>
        <div className="document-tools">
          {document.sections.length > 0 ? (
            <select
              className="select compact"
              value=""
              aria-label="Jump to section"
              onChange={(event) => {
                const section = document.sections.find(
                  (item) => String(item.ordinal) === event.target.value,
                );
                if (section) onFocus(section.char_start, section.char_end);
              }}
            >
              <option value="">Jump to section…</option>
              {document.sections.map((section) => (
                <option key={section.ordinal} value={section.ordinal}>
                  {"\u00a0".repeat(Math.max(0, section.level - 1))}
                  {section.heading || `Section ${section.ordinal}`}
                </option>
              ))}
            </select>
          ) : null}
          <span className="tiny muted">
            {selection ? "Selection active" : `${marks.length} spans`}
          </span>
        </div>
      </div>

      <div className="doc-scroll">
        <div className="doc-body" ref={bodyRef} onMouseUp={handleSelection}>
          {lines.map((line, index) => {
            const chunk = chunkAtLine[index];
            const previous = index > 0 ? chunkAtLine[index - 1] : null;
            const startsChunk = Boolean(chunk && (!previous || previous.id !== chunk.id));
            const report = chunk
              ? result?.chunks.find((item) => item.id === chunk.id)
              : undefined;
            return (
              <div key={line.index} className="line-group">
                {startsChunk && chunk ? (
                  <button
                    type="button"
                    className="chunk-guide"
                    onClick={() => onSelect({ kind: "chunk", id: chunk.id })}
                    title={chunk.heading ?? chunk.id}
                  >
                    <span className="chunk-index">§{chunk.index + 1}</span>
                    <span className="chunk-title">
                      {chunk.heading || chunk.slug || chunk.id}
                    </span>
                    <span className="chunk-range">
                      {chunk.char_start}–{chunk.char_end}
                      {report
                        ? ` · ${report.entity_count} entities · ${report.relation_count} relations`
                        : ""}
                    </span>
                  </button>
                ) : null}
                <div
                  className={`doc-line ${
                    flashLine === index && flash !== null ? "flash" : ""
                  } ${hiddenClasses.size > 0 ? "filtered" : ""}`}
                  data-line={index}
                  data-start={line.start}
                >
                  <span className="doc-gutter" aria-hidden="true">
                    {index + 1}
                  </span>
                  <span className="doc-text">
                    {buildSegments({
                      line,
                      marks: lineMarks[index] ?? [],
                      hiddenClasses,
                      selectedEntityId,
                      evidenceRanges,
                      activeEntityId: undefined,
                    }).map((segment) =>
                      segment.mark ? renderSegment(segment) : segment.text,
                    )}
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {pending ? (
        <div className="selection-composer">
          <div className="composer-quote" title={pending.text}>
            “{truncate(pending.text, 160)}”
          </div>
          <div className="composer-meta">
            chars {pending.start}–{pending.end}
          </div>
          <select
            className="select compact"
            value={annotationClass}
            aria-label="Annotation class"
            onChange={(event) => setAnnotationClass(event.target.value)}
          >
            {classes.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name || item.id}
              </option>
            ))}
          </select>
          <Button variant="primary" size="sm" busy={adding} onClick={() => void submitMention()}>
            Add mention
          </Button>
          <Button variant="ghost" size="sm" onClick={() => setPending(null)}>
            Cancel
          </Button>
        </div>
      ) : null}
    </Panel>
  );
}
