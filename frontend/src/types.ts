// Shapes returned by the BinaryGit FastAPI backend.

export type Category =
  | "added"
  | "deleted"
  | "modified"
  | "formula"
  | "format"
  | "structure"
  | "metadata";

export const CATEGORIES: Category[] = [
  "added",
  "deleted",
  "modified",
  "formula",
  "format",
  "structure",
  "metadata",
];

export type Json = null | boolean | number | string | Json[] | { [k: string]: Json };

export interface Change {
  id: number;
  kind: string;
  category: Category;
  scope: string; // workbook | sheet | row | column | cell | part | file
  sheet: string | null;
  ref: string | null;
  old: Json;
  new: Json;
  detail: { [k: string]: Json };
  description: string;
}

export interface CellStyle {
  b?: boolean;
  i?: boolean;
  u?: boolean;
  color?: string;
  bg?: string;
  nf?: string;
  align?: string;
}

export interface ViewCell {
  v: Json;
  t: string;
  f?: string;
  s?: CellStyle;
}

export type AxisPair = [number | null, number | null];

export interface ViewSheet {
  name: string;
  old_name: string | null;
  new_name: string | null;
  status: string; // added | deleted | renamed | modified | unchanged
  kind?: string;
  rows: AxisPair[];
  cols: AxisPair[];
  old_cells: Record<string, ViewCell>;
  new_cells: Record<string, ViewCell>;
  merged?: { old: string[]; new: string[] };
  hidden?: { old_rows: number[]; new_rows: number[]; old_cols: number[]; new_cols: number[] };
  change_count: number;
  truncated?: boolean;
}

/** One aligned row of a "document" view (JSON / XML lines, Word paragraphs, slide texts). */
export interface DocRow {
  o: string | null;
  n: string | null;
  s: "equal" | "added" | "deleted" | "modified" | "skip";
  ol: number | null;
  nl: number | null;
  tag?: string;
  fmt?: boolean;
  count?: number;
  /** word-level segments [text, changed] for modified rows */
  os?: [string, boolean][];
  ns?: [string, boolean][];
}

export interface DocSection {
  name: string;
  status: string;
  rows: DocRow[];
  change_count: number;
  title?: string;
}

export interface DiffView {
  kind?: string; // grid | document | generic
  sheets?: ViewSheet[];
  /** document views: code (JSON/XML) | prose (Word) | slides (PowerPoint) */
  mode?: string;
  sections?: DocSection[];
  plugin?: string;
  [k: string]: unknown;
}

export interface FileDiff {
  path: string;
  format: string;
  old_label: string;
  new_label: string;
  identical: boolean;
  summary: { total: number; by_category: Record<string, number>; by_kind: Record<string, number> };
  changes: Change[];
  warnings: string[];
  view: DiffView;
}

export interface FormatInfo {
  plugin: string;
  label: string;
  supported: boolean;
  merge: boolean;
}

export interface FileStatus extends FormatInfo {
  path: string;
  orig_path: string | null;
  index: string;
  worktree: string;
  staged: boolean;
  unstaged: boolean;
  conflicted: boolean;
  change: string;
}

export interface ChangedFile extends FormatInfo {
  status: string;
  path: string;
  old_path: string | null;
}

export interface BinaryCommit {
  sha: string;
  short: string;
  author: string;
  date: string;
  subject: string;
  path: string;
  /** previous path when the commit renamed the file */
  old_path?: string | null;
  status?: string;
}

export interface Commit {
  sha: string;
  short: string;
  author: string;
  email: string;
  date: string;
  subject: string;
  parents: string[];
  path: string | null;
}

export interface MergeState {
  kind: string; // merge | rebase | cherry-pick ...
  heads?: string[];
  message?: string;
  [k: string]: unknown;
}

export interface MergePreviewFile {
  path: string;
  format: string;
  supported: boolean;
  changed_in: "ours" | "theirs" | "both";
  result: string;
  conflicts?: number;
  auto_merged?: number;
  categories?: Record<string, number>;
}

export interface MergePreview {
  branch: string;
  status: "clean" | "conflicts" | "up-to-date";
  fast_forward: boolean;
  conflicts?: number;
  files: MergePreviewFile[];
}

export interface CellState {
  value: Json;
  formula: string | null;
  type: string;
}

export interface CellHistoryEntry extends CellState {
  version: string;
  commit: { sha: string; short: string; author: string; date: string; subject: string } | null;
  path: string;
  sheet: string;
  ref: string;
  /** changed | created | cleared | moved | present | empty */
  kind: string;
  before?: CellState;
  moved_from?: string;
  note?: string;
}

export interface CellHistory {
  path: string;
  sheet: string;
  ref: string;
  start: string;
  entries: CellHistoryEntry[];
  /** false when the walk stopped at the commit limit */
  complete: boolean;
  limit: number;
}

export interface Branch {
  name: string;
  sha: string;
  current: boolean;
  upstream: string | null;
  date: string;
  remote: boolean;
}

export interface RepoSummary {
  root: string;
  branch: string | null;
  head: string | null;
  detached: boolean;
  merge: MergeState | null;
  changes: FileStatus[];
  binary_changes: number;
  conflicts: string[];
  recent_binary_commits: BinaryCommit[];
}

export interface PluginInfo {
  name: string;
  label: string;
  extensions: string[];
  diff: boolean;
  merge: boolean;
  textconv: boolean;
  visual: string | boolean;
}

export interface Health {
  version: string;
  plugins: PluginInfo[];
  default_repo: string | null;
  git: { git: string; textconv: string | null; merge_driver: string | null; configured: boolean };
  can_quit?: boolean;
}

export interface Settings {
  git_path: string;
  recent_repos: string[];
  ignore_formatting: boolean;
  ignore_calculated: boolean;
  show_volatile: boolean;
  conflict_output: "ours" | "partial";
  auto_stage_after_resolve: boolean;
  create_backups: boolean;
  libreoffice_check: "auto" | "required" | "off";
  libreoffice_path: string;
  ignore_patterns: string[];
}

export interface Conflict {
  id: string;
  category: string;
  description: string;
  sheet: string | null;
  ref: string | null;
  base: Json;
  ours: Json;
  theirs: Json;
  options: string[];
  resolution: string | null;
  manual_value: string | null;
}

export interface MergeNote {
  side: string;
  description: string;
  sheet: string | null;
  ref: string | null;
}

export interface Applied {
  time: number;
  backup: string | null;
  staged: boolean;
  validation: Validation;
  bytes: number;
}

export interface MergeSession {
  id: string;
  repo: string | null;
  path: string;
  format: string;
  complete: boolean;
  whole_file_choice: string | null;
  conflict_count: number;
  unresolved_count: number;
  categories: Record<string, number>;
  conflicts: Conflict[];
  notes: MergeNote[];
  warnings: string[];
  created: number;
  applied: Applied | null;
  has_base: boolean;
  changed?: number;
  /** decisions can be undone (most recent action first) */
  can_undo?: boolean;
  /** decisions restored from disk when the session was (re)opened */
  restored_decisions?: number;
  /** what "ours" / "theirs" / "base" mean for the running operation */
  labels?: { operation?: string; ours?: string; theirs?: string; base?: string; note?: string };
}

export interface MergeResultSheet {
  sheets: { name: string; removed: boolean }[];
  name: string | null;
  removed?: boolean;
  /** cells of the merged sheet; `o` = origin: o ours, t theirs, m manual, b base */
  cells: Record<string, ViewCell & { o?: string }>;
  merged: string[];
  conflicts: { id: string; ref: string; category: string; resolved: boolean; resolution: string | null }[];
  whole_file: string | null;
}

export interface Validation {
  ok: boolean;
  errors: string[];
  warnings: string[];
  checks: string[];
  size?: number;
}

export interface ConflictFile extends FormatInfo {
  path: string;
  stages: number[];
  session_id?: string;
  conflict_count?: number;
  unresolved_count?: number;
  categories?: Record<string, number>;
  auto_merged?: number;
  error?: string;
}

export interface SheetCells {
  name: string;
  side: string;
  exists: boolean;
  cells: Record<string, ViewCell>;
}

/** What the Diff Viewer should show. */
export type DiffRequest =
  | { kind: "repo"; path: string; old: string; new: string; old_path?: string | null }
  | { kind: "upload"; name: string; data: FileDiff };

export interface LfsLock {
  id: string;
  path: string;
  owner: string;
  locked_at: string;
  mine: boolean | null;
}

export type LockHintState = "locked_by_other" | "locked_by_you" | "lockable" | "suggest_lockable";

export interface LockInfo {
  available: boolean;
  source: "server" | "cached" | "none";
  error: string | null;
  locks: LfsLock[];
  others: LfsLock[];
  files: Record<string, { state: LockHintState; owner: string | null; message: string }>;
}
