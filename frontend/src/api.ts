import type {
  Branch,
  CellHistory,
  ChangedFile,
  Commit,
  ConflictFile,
  FileDiff,
  LockInfo,
  Health,
  MergePreview,
  MergeResultSheet,
  MergeSession,
  MergeState,
  RepoSummary,
  Settings,
  SheetCells,
  Validation,
  Applied,
} from "./types";

export class ApiError extends Error {
  status: number;
  code: string;
  stderr?: string;
  constructor(message: string, status: number, code = "error", stderr?: string) {
    super(message);
    this.status = status;
    this.code = code;
    this.stderr = stderr;
  }
}

function messageOf(body: unknown, fallback: string): { message: string; code: string; stderr?: string } {
  if (body && typeof body === "object") {
    const b = body as Record<string, unknown>;
    if (typeof b.message === "string") {
      return { message: b.message, code: typeof b.code === "string" ? b.code : "error", stderr: typeof b.stderr === "string" ? b.stderr : undefined };
    }
    // FastAPI HTTPException / validation errors use "detail"
    if (typeof b.detail === "string") return { message: b.detail, code: "error" };
    if (Array.isArray(b.detail)) {
      const parts = b.detail.map((d) => {
        if (d && typeof d === "object") {
          const o = d as Record<string, unknown>;
          const loc = Array.isArray(o.loc) ? o.loc.join(".") : "";
          return `${loc}: ${String(o.msg ?? "")}`;
        }
        return String(d);
      });
      return { message: parts.join("; "), code: "invalid" };
    }
  }
  return { message: fallback, code: "error" };
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (method !== "GET") headers["X-BinaryGit"] = "1";
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let res: Response;
  try {
    res = await fetch(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch (e) {
    throw new ApiError(`Cannot reach the BinaryGit server (${(e as Error).message})`, 0, "network");
  }
  const text = await res.text();
  let data: unknown = undefined;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }
  if (!res.ok) {
    const m = messageOf(data, `${res.status} ${res.statusText}`);
    throw new ApiError(m.message, res.status, m.code, m.stderr);
  }
  return data as T;
}

export function qs(params: Record<string, string | number | boolean | null | undefined>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === "") continue;
    p.set(k, String(v));
  }
  const s = p.toString();
  return s ? `?${s}` : "";
}

const get = <T,>(url: string) => request<T>("GET", url);
const post = <T,>(url: string, body: unknown = {}) => request<T>("POST", url, body);
const put = <T,>(url: string, body: unknown) => request<T>("PUT", url, body);
const del = <T,>(url: string) => request<T>("DELETE", url);

export interface DiffParams {
  repo?: string | null;
  path: string;
  old?: string;
  new?: string;
  old_path?: string | null;
  ignore_formatting?: boolean;
  ignore_calculated?: boolean;
}

export const api = {
  health: () => get<Health>("/api/health"),
  quitApp: () => post<{ ok: boolean }>("/api/app/quit"),
  locks: (repo: string, refresh = false) => get<LockInfo>(`/api/repo/locks${qs({ repo, refresh: refresh ? "true" : undefined })}`),
  setLock: (repo: string, path: string, locked: boolean, force = false) =>
    post<Record<string, unknown>>("/api/repo/lock", { repo, path, locked, force }),
  settings: () => get<Settings>("/api/settings"),
  saveSettings: (s: Partial<Settings>) => put<Settings>("/api/settings", s),
  recentRepos: () => get<{ path: string; exists: boolean }[]>("/api/repos/recent"),
  openRepo: (path: string) => post<RepoSummary>("/api/repo/open", { path }),
  pickFolder: (initial?: string | null) => post<{ path: string | null }>("/api/dialog/pick-folder", { initial: initial ?? null }),
  summary: (repo: string) => get<RepoSummary>(`/api/repo/summary${qs({ repo })}`),
  branches: (repo: string) => get<{ current: string | null; branches: Branch[] }>(`/api/repo/branches${qs({ repo })}`),
  log: (repo: string, path: string | null, limit = 200) => get<Commit[]>(`/api/repo/log${qs({ repo, path, limit })}`),
  compare: (repo: string, a: string, b: string) => get<ChangedFile[]>(`/api/repo/compare${qs({ repo, a, b })}`),
  stage: (repo: string, paths: string[]) => post<{ ok: boolean }>("/api/repo/stage", { repo, paths }),
  unstage: (repo: string, paths: string[]) => post<{ ok: boolean }>("/api/repo/unstage", { repo, paths }),
  checkout: (repo: string, branch: string) => post<{ ok: boolean }>("/api/repo/checkout", { repo, branch, confirm: true }),
  mergePreview: (repo: string, branch: string) => get<MergePreview>(`/api/repo/merge-preview${qs({ repo, branch })}`),
  cellHistory: (repo: string | null | undefined, path: string, sheet: string, ref: string, start = "WORKTREE", limit = 25) =>
    get<CellHistory>(`/api/history/cell${qs({ repo, path, sheet, ref, start, limit })}`),
  mergeBranch: (repo: string, branch: string) =>
    post<{ ok: boolean; conflicts: string[]; output: string; summary: RepoSummary }>("/api/repo/merge", { repo, branch, confirm: true }),
  restore: (repo: string, paths: string[], confirm: boolean, source?: string) =>
    post<{ ok: boolean }>("/api/repo/restore", { repo, paths, confirm, source }),
  diff: (p: DiffParams) => get<FileDiff>(`/api/diff${qs({ ...p })}`),
  diffReportUrl: (p: DiffParams, format: string) => `/api/diff/report${qs({ repo: p.repo, path: p.path, old: p.old, new: p.new, old_path: p.old_path, format })}`,
  diffUpload: (name: string, old_b64: string, new_b64: string, ignore_formatting = false) =>
    post<FileDiff>("/api/diff/upload", { name, old_b64, new_b64, ignore_formatting }),
  diffPreset: (token: string) => get<{ name: string; diff: FileDiff }>(`/api/diff/preset/${encodeURIComponent(token)}`),
  conflicts: (repo: string) => get<{ merge: MergeState | null; files: ConflictFile[] }>(`/api/conflicts${qs({ repo })}`),
  newSession: (repo: string, path: string) => post<MergeSession>("/api/merge/sessions", { repo, path }),
  session: (sid: string) => get<MergeSession>(`/api/merge/sessions/${encodeURIComponent(sid)}`),
  resolve: (sid: string, conflict_id: string, choice: string, manual?: string) =>
    post<MergeSession>(`/api/merge/sessions/${encodeURIComponent(sid)}/resolve`, { conflict_id, choice, manual: manual ?? null }),
  resolveCategory: (sid: string, category: string, choice: string) =>
    post<MergeSession>(`/api/merge/sessions/${encodeURIComponent(sid)}/resolve-category`, { category, choice }),
  resolveAll: (sid: string, choice: string) => post<MergeSession>(`/api/merge/sessions/${encodeURIComponent(sid)}/resolve-all`, { choice }),
  wholeFile: (sid: string, side: string | null) => post<MergeSession>(`/api/merge/sessions/${encodeURIComponent(sid)}/whole-file`, { side }),
  preview: (sid: string) => post<Validation>(`/api/merge/sessions/${encodeURIComponent(sid)}/preview`),
  undo: (sid: string) => post<MergeSession>(`/api/merge/sessions/${encodeURIComponent(sid)}/undo`),
  unresolve: (sid: string, conflict_id: string) =>
    post<MergeSession>(`/api/merge/sessions/${encodeURIComponent(sid)}/unresolve`, { conflict_id }),
  resultDiff: (sid: string, against: "ours" | "theirs" | "base") =>
    get<FileDiff & { unresolved: number; against: string; size: number }>(
      `/api/merge/sessions/${encodeURIComponent(sid)}/result-diff${qs({ against })}`,
    ),
  result: (sid: string, name?: string | null) =>
    get<MergeResultSheet>(`/api/merge/sessions/${encodeURIComponent(sid)}/result${qs({ name })}`),
  continueOp: (repo: string) => post<{ ok: boolean; output: string; summary: RepoSummary }>("/api/repo/continue", { repo, confirm: true }),
  abortOp: (repo: string) => post<{ ok: boolean; summary: RepoSummary }>("/api/repo/abort", { repo, confirm: true }),
  apply: (sid: string, mark_resolved: boolean) =>
    post<{ applied: Applied; session: MergeSession }>(`/api/merge/sessions/${encodeURIComponent(sid)}/apply`, { confirm: true, mark_resolved }),
  sessionSheet: (sid: string, name: string, side: string, around?: string | null, radius = 4) =>
    get<SheetCells>(`/api/merge/sessions/${encodeURIComponent(sid)}/sheet${qs({ name, side, around, radius })}`),
  sessionReportUrl: (sid: string, format: string) => `/api/merge/sessions/${encodeURIComponent(sid)}/report${qs({ format })}`,
  sessionDownloadUrl: (sid: string) => `/api/merge/sessions/${encodeURIComponent(sid)}/download`,
  dropSession: (sid: string) => del<{ ok: boolean }>(`/api/merge/sessions/${encodeURIComponent(sid)}`),
};

// ---------------------------------------------------------------------------
// WebSocket job channel
// ---------------------------------------------------------------------------

export interface JobProgress {
  stage: string;
  percent: number;
}

interface Pending {
  resolve: (v: unknown) => void;
  reject: (e: unknown) => void;
  onProgress?: (p: JobProgress) => void;
}

/** Raised when the socket itself fails (caller should fall back to REST). */
export class SocketUnavailable extends Error {}

class JobChannel {
  private ws: WebSocket | null = null;
  private opening: Promise<WebSocket> | null = null;
  private pending = new Map<string, Pending>();
  private seq = 0;

  private connect(): Promise<WebSocket> {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) return Promise.resolve(this.ws);
    if (this.opening) return this.opening;
    this.opening = new Promise<WebSocket>((resolve, reject) => {
      let ws: WebSocket;
      try {
        const proto = location.protocol === "https:" ? "wss:" : "ws:";
        ws = new WebSocket(`${proto}//${location.host}/ws/jobs`);
      } catch (e) {
        this.opening = null;
        reject(new SocketUnavailable(String(e)));
        return;
      }
      const timer = window.setTimeout(() => {
        ws.close();
        reject(new SocketUnavailable("WebSocket connection timed out"));
      }, 4000);
      ws.onopen = () => {
        window.clearTimeout(timer);
        this.ws = ws;
        this.opening = null;
        resolve(ws);
      };
      ws.onerror = () => {
        window.clearTimeout(timer);
        this.opening = null;
        reject(new SocketUnavailable("WebSocket error"));
      };
      ws.onclose = () => {
        this.ws = null;
        this.opening = null;
        for (const [, p] of this.pending) p.reject(new SocketUnavailable("WebSocket closed"));
        this.pending.clear();
      };
      ws.onmessage = (ev) => {
        let msg: { id?: string; type?: string; stage?: string; percent?: number; data?: unknown; error?: { message?: string; code?: string } };
        try {
          msg = JSON.parse(String(ev.data));
        } catch {
          return;
        }
        const p = msg.id ? this.pending.get(msg.id) : undefined;
        if (!p || !msg.id) return;
        if (msg.type === "progress") {
          p.onProgress?.({ stage: msg.stage ?? "", percent: msg.percent ?? 0 });
        } else if (msg.type === "result") {
          this.pending.delete(msg.id);
          p.resolve(msg.data);
        } else if (msg.type === "error") {
          this.pending.delete(msg.id);
          p.reject(new ApiError(msg.error?.message ?? "Job failed", 400, msg.error?.code ?? "error"));
        }
      };
    });
    return this.opening;
  }

  async run<T>(action: string, params: Record<string, unknown>, onProgress?: (p: JobProgress) => void): Promise<T> {
    const ws = await this.connect();
    const id = `job${++this.seq}-${Date.now()}`;
    return new Promise<T>((resolve, reject) => {
      this.pending.set(id, { resolve: resolve as (v: unknown) => void, reject, onProgress });
      try {
        ws.send(JSON.stringify({ id, action, params }));
      } catch (e) {
        this.pending.delete(id);
        reject(new SocketUnavailable(String(e)));
      }
    });
  }
}

export const jobs = new JobChannel();

/** Load a diff via the WebSocket job channel, falling back to REST. */
export async function loadDiff(p: DiffParams, onProgress?: (p: JobProgress) => void): Promise<FileDiff> {
  try {
    return await jobs.run<FileDiff>("diff", { ...p }, onProgress);
  } catch (e) {
    if (e instanceof SocketUnavailable) {
      onProgress?.({ stage: "loading (HTTP fallback)", percent: 30 });
      return api.diff(p);
    }
    throw e;
  }
}

// ---------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------

export function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onerror = () => reject(r.error ?? new Error("Could not read file"));
    r.onload = () => {
      const s = String(r.result ?? "");
      const i = s.indexOf(",");
      resolve(i >= 0 ? s.slice(i + 1) : s);
    };
    r.readAsDataURL(file);
  });
}

export function downloadBlob(name: string, content: string, mime: string) {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function errMsg(e: unknown): string {
  if (e instanceof Error) return e.message;
  return String(e);
}
