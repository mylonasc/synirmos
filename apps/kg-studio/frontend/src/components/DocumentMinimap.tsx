/** Compressed whole-document overview with clickable occurrence marks. */

import type { PointerEvent as ReactPointerEvent } from "react";

import type { StudioDocument } from "../api/types";
import type { TextMark } from "../lib/text";

interface DocumentMinimapProps {
  document: StudioDocument;
  marks: TextMark[];
  classColors: Map<string, string>;
  selectedEntityId?: string;
  evidenceRanges?: Array<{ start: number; end: number }>;
  orientation: "horizontal" | "vertical";
  onJump: (char: number) => void;
}

const GEOMETRY = {
  horizontal: { width: 1000, height: 54, pad: 10 },
  vertical: { width: 220, height: 200, pad: 8 },
} as const;

export function DocumentMinimap({
  document,
  marks,
  classColors,
  selectedEntityId,
  evidenceRanges = [],
  orientation,
  onJump,
}: DocumentMinimapProps) {
  const { width, height, pad } = GEOMETRY[orientation];
  const length = Math.max(1, document.text.length);
  const horizontal = orientation === "horizontal";
  const usable = (horizontal ? width : height) - pad * 2;

  const position = (char: number) => pad + (Math.min(length, Math.max(0, char)) / length) * usable;
  const spanSize = (start: number, end: number) => Math.max(2, position(end) - position(start));

  const selected = marks.filter((mark) => mark.entityId === selectedEntityId);
  const occurrences = selectedEntityId ? selected.length : marks.length;

  function handleClick(event: ReactPointerEvent<SVGSVGElement>) {
    const rect = event.currentTarget.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) return;
    const ratio = horizontal
      ? (event.clientX - rect.left) / rect.width
      : (event.clientY - rect.top) / rect.height;
    const char = Math.round(Math.min(1, Math.max(0, ratio)) * (length - 1));
    onJump(char);
  }

  return (
    <div className={`minimap minimap-${orientation}`}>
      <div className="minimap-head">
        <span>
          {selectedEntityId
            ? `${occurrences} occurrence${occurrences === 1 ? "" : "s"} highlighted`
            : `${marks.length} annotated span${marks.length === 1 ? "" : "s"}`}
        </span>
        <span className="muted tiny">Click to jump</span>
      </div>
      <svg
        viewBox={`0 0 ${width} ${height}`}
        preserveAspectRatio="none"
        role="img"
        aria-label="Document overview"
        onPointerDown={handleClick}
      >
        <rect x={0} y={0} width={width} height={height} className="minimap-bg" />
        {document.chunks.map((chunk) => {
          const at = position(chunk.char_start);
          return horizontal ? (
            <line
              key={chunk.id}
              x1={at}
              x2={at}
              y1={6}
              y2={height - 6}
              className="minimap-chunk"
            />
          ) : (
            <line
              key={chunk.id}
              x1={6}
              x2={width - 6}
              y1={at}
              y2={at}
              className="minimap-chunk"
            />
          );
        })}
        {evidenceRanges.map((range, index) => {
          const start = position(range.start);
          const size = spanSize(range.start, range.end);
          return horizontal ? (
            <rect
              key={`evidence-${index}`}
              x={start}
              y={height / 2 - 12}
              width={size}
              height={24}
              className="minimap-evidence"
            />
          ) : (
            <rect
              key={`evidence-${index}`}
              x={pad}
              y={start}
              width={width - pad * 2}
              height={size}
              className="minimap-evidence"
            />
          );
        })}
        {marks.map((mark) => {
          const isSelected = mark.entityId === selectedEntityId;
          const dim = selectedEntityId !== undefined && !isSelected;
          const start = position(mark.start);
          const size = spanSize(mark.start, mark.end);
          const color = classColors.get(mark.classId) ?? "#7dd3fc";
          return horizontal ? (
            <rect
              key={mark.id}
              x={start}
              y={dim ? height / 2 - 4 : height / 2 - 8}
              width={size}
              height={dim ? 8 : 16}
              rx={1}
              fill={color}
              opacity={dim ? 0.22 : 0.92}
              className={isSelected ? "minimap-hit selected" : "minimap-hit"}
            >
              <title>{mark.label}</title>
            </rect>
          ) : (
            <rect
              key={mark.id}
              x={dim ? pad + 18 : pad}
              y={start}
              width={dim ? width - pad * 2 - 36 : width - pad * 2}
              height={size}
              rx={1}
              fill={color}
              opacity={dim ? 0.22 : 0.92}
              className={isSelected ? "minimap-hit selected" : "minimap-hit"}
            >
              <title>{mark.label}</title>
            </rect>
          );
        })}
        {selectedEntityId && selected.length === 0 ? (
          <text x={width / 2} y={height / 2} className="minimap-empty" textAnchor="middle">
            No occurrence in the current run
          </text>
        ) : null}
      </svg>
    </div>
  );
}
