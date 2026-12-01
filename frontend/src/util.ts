import type { Json, ViewCell } from "./types";

export function colLetter(n: number): string {
  let s = "";
  while (n > 0) {
    const m = (n - 1) % 26;
    s = String.fromCharCode(65 + m) + s;
    n = Math.floor((n - 1) / 26);
  }
  return s;
}

export function colNumber(letters: string): number {
  let n = 0;
  for (const ch of letters.toUpperCase()) n = n * 26 + (ch.charCodeAt(0) - 64);
  return n;
}

const REF_RE = /^\$?([A-Za-z]{1,3})\$?(\d{1,7})$/;

/** Parse "B12" → [row, col] (1-based); null when not a single cell ref. */
export function parseRef(ref: string | null | undefined): [number, number] | null {
  if (!ref) return null;
  const m = REF_RE.exec(ref.trim());
  if (!m) return null;
  return [parseInt(m[2], 10), colNumber(m[1])];
}

export function isCellRef(s: string): boolean {
  return REF_RE.test(s.trim());
}

export function a1(row: number, col: number): string {
  return colLetter(col) + row;
}

/** Display text for a cell value. */
export function cellText(c: ViewCell | undefined, showFormula: boolean): string {
  if (!c) return "";
  if (showFormula && c.f) return c.f;
  return scalarText(c.v);
}

export function scalarText(v: Json | undefined): string {
  if (v === null || v === undefined) return "";
  if (typeof v === "boolean") return v ? "TRUE" : "FALSE";
  if (typeof v === "number") {
    if (Number.isInteger(v)) return String(v);
    const s = String(v);
    return s.length > 14 ? v.toPrecision(10).replace(/\.?0+$/, "") : s;
  }
  if (typeof v === "string") return v;
  return JSON.stringify(v);
}

export function shortJson(v: Json | undefined, max = 120): string {
  if (v === null || v === undefined) return "—";
  const s = typeof v === "string" ? v : JSON.stringify(v);
  return s.length > max ? s.slice(0, max - 1) + "…" : s;
}

export function fmtDate(iso: string): string {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, { year: "numeric", month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

export function basename(p: string): string {
  const i = Math.max(p.lastIndexOf("/"), p.lastIndexOf("\\"));
  return i >= 0 ? p.slice(i + 1) : p;
}

export function cls(...xs: (string | false | null | undefined)[]): string {
  return xs.filter(Boolean).join(" ");
}

export const CATEGORY_LABEL: Record<string, string> = {
  added: "Added",
  deleted: "Deleted",
  modified: "Modified",
  formula: "Formula",
  format: "Format",
  structure: "Structure",
  metadata: "Metadata",
};

/** Higher wins when a cell has several changes. */
export const CATEGORY_PRIORITY: Record<string, number> = {
  formula: 5,
  modified: 4,
  added: 3,
  deleted: 3,
  format: 2,
  structure: 1,
  metadata: 0,
};

export function revLabel(rev: string): string {
  if (rev === "WORKTREE") return "working tree";
  if (rev === "INDEX") return "staged (index)";
  return /^[0-9a-f]{40}$/i.test(rev) ? rev.slice(0, 8) : rev;
}
