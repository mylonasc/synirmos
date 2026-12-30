// Distinct hues per structural label so graph regions stay readable at a glance.
export const LABEL_COLORS: Record<string, string> = {
  Folder: "#f2c66d",
  File: "#8ad2ee",
  FileVersion: "#5eead4",
  Section: "#c4b5fd",
  Class: "#f9a8d4",
  Interface: "#f9a8d4",
  Function: "#93c5fd",
  Method: "#a5b4fc",
  TypeAlias: "#7dd3fc",
  ImportReference: "#fda4af",
  LinkReference: "#fdba74",
  Chunk: "#94a3b8",
  Commit: "#facc15",
  Change: "#d9f99d",
};

export function colorFor(labels: string[]): string {
  for (const label of labels) if (LABEL_COLORS[label]) return LABEL_COLORS[label];
  return "#9cacbe";
}

export function truncate(text: string, limit = 48): string {
  return text.length > limit ? `${text.slice(0, limit - 1)}…` : text;
}

export function cellText(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}
