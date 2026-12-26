import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export interface ClassPalette {
  hex: string;
  bg: string;
  border: string;
  text: string;
  dot: string;
}

const PALETTE: ClassPalette[] = [
  {
    hex: "#6366f1",
    bg: "bg-indigo-500/15",
    border: "border-indigo-400/40",
    text: "text-indigo-200",
    dot: "bg-indigo-400",
  },
  {
    hex: "#06b6d4",
    bg: "bg-cyan-500/15",
    border: "border-cyan-400/40",
    text: "text-cyan-200",
    dot: "bg-cyan-400",
  },
  {
    hex: "#10b981",
    bg: "bg-emerald-500/15",
    border: "border-emerald-400/40",
    text: "text-emerald-200",
    dot: "bg-emerald-400",
  },
  {
    hex: "#f59e0b",
    bg: "bg-amber-500/15",
    border: "border-amber-400/40",
    text: "text-amber-200",
    dot: "bg-amber-400",
  },
  {
    hex: "#ec4899",
    bg: "bg-pink-500/15",
    border: "border-pink-400/40",
    text: "text-pink-200",
    dot: "bg-pink-400",
  },
  {
    hex: "#a855f7",
    bg: "bg-purple-500/15",
    border: "border-purple-400/40",
    text: "text-purple-200",
    dot: "bg-purple-400",
  },
  {
    hex: "#f97316",
    bg: "bg-orange-500/15",
    border: "border-orange-400/40",
    text: "text-orange-200",
    dot: "bg-orange-400",
  },
  {
    hex: "#14b8a6",
    bg: "bg-teal-500/15",
    border: "border-teal-400/40",
    text: "text-teal-200",
    dot: "bg-teal-400",
  },
];

export function classColor(name: string): ClassPalette {
  let hash = 2166136261;
  for (let i = 0; i < name.length; i += 1) {
    hash ^= name.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return PALETTE[Math.abs(hash) % PALETTE.length];
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`;
}
