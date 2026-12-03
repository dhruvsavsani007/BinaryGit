import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api, errMsg } from "./api";
import type { FileDiff, Health, RepoSummary } from "./types";

export type Route = "dashboard" | "changes" | "diff" | "merge" | "branches" | "history" | "settings";
export const ROUTES: Route[] = ["dashboard", "changes", "diff", "merge", "branches", "history", "settings"];

export interface Toast {
  id: number;
  kind: "error" | "info" | "success";
  text: string;
  detail?: string;
}

export interface ConfirmOptions {
  title: string;
  body: ReactNode;
  confirmLabel?: string;
  danger?: boolean;
  checkbox?: { label: string; initial?: boolean };
}

interface ConfirmState extends ConfirmOptions {
  resolve: (r: { ok: boolean; checked: boolean }) => void;
}

interface Ctx {
  route: Route;
  params: URLSearchParams;
  navigate: (route: Route, params?: Record<string, string | null | undefined>) => void;
  repo: string | null;
  summary: RepoSummary | null;
  health: Health | null;
  loadingSummary: boolean;
  openRepo: (path: string) => Promise<boolean>;
  refresh: () => Promise<void>;
  refreshToken: number;
  toast: (kind: Toast["kind"], text: string, detail?: string) => void;
  error: (e: unknown, prefix?: string) => void;
  confirm: (o: ConfirmOptions) => Promise<{ ok: boolean; checked: boolean }>;
  uploadedDiff: { name: string; data: FileDiff } | null;
  showUploadedDiff: (name: string, data: FileDiff) => void;
}

const AppCtx = createContext<Ctx | null>(null);

export function useApp(): Ctx {
  const c = useContext(AppCtx);
  if (!c) throw new Error("useApp outside provider");
  return c;
}

function parseHash(): { route: Route; params: URLSearchParams } {
  const h = window.location.hash.replace(/^#\/?/, "");
  const [r, q] = h.split("?", 2);
  const route = (ROUTES as string[]).includes(r) ? (r as Route) : "dashboard";
  return { route, params: new URLSearchParams(q ?? "") };
}

const LS_REPO = "binarygit.repo";

/** Same folder? (Windows paths: either slash, any case, trailing slash) */
function samePath(a: string, b: string): boolean {
  const n = (s: string) => s.split("\\").join("/").replace(/\/+$/, "").toLowerCase();
  return n(a) === n(b);
}

function lsGet(k: string): string | null {
  try {
    return window.localStorage.getItem(k);
  } catch {
    return null;
  }
}
function lsSet(k: string, v: string) {
  try {
    window.localStorage.setItem(k, v);
  } catch {
    /* ignore */
  }
}

export function AppProvider({ children }: { children: ReactNode }) {
  const [{ route, params }, setLoc] = useState(parseHash);
  const [repo, setRepo] = useState<string | null>(null);
  const [summary, setSummary] = useState<RepoSummary | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [loadingSummary, setLoadingSummary] = useState(false);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [confirmState, setConfirmState] = useState<ConfirmState | null>(null);
  const [confirmChecked, setConfirmChecked] = useState(false);
  const [refreshToken, setRefreshToken] = useState(0);
  const [uploadedDiff, setUploadedDiff] = useState<{ name: string; data: FileDiff } | null>(null);
  const toastSeq = useRef(0);

  useEffect(() => {
    const on = () => setLoc(parseHash());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);

  // a later link naming another repository switches to it
  const linkRepo = params.get("repo");
  useEffect(() => {
    if (linkRepo && repo && samePath(linkRepo, repo) === false) {
      void openRepo(linkRepo);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [linkRepo]);

  const navigate = useCallback((r: Route, p?: Record<string, string | null | undefined>) => {
    const sp = new URLSearchParams();
    for (const [k, v] of Object.entries(p ?? {})) if (v !== undefined && v !== null && v !== "") sp.set(k, v);
    const q = sp.toString();
    const target = `#/${r}${q ? "?" + q : ""}`;
    if (window.location.hash === target) setLoc(parseHash());
    else window.location.hash = target;
  }, []);

  const toast = useCallback((kind: Toast["kind"], text: string, detail?: string) => {
    const id = ++toastSeq.current;
    setToasts((t) => [...t.slice(-4), { id, kind, text, detail }]);
    window.setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), kind === "error" ? 9000 : 4000);
  }, []);

  const error = useCallback(
    (e: unknown, prefix?: string) => {
      const stderr = e && typeof e === "object" && "stderr" in e ? String((e as { stderr?: string }).stderr ?? "") : "";
      toast("error", (prefix ? prefix + ": " : "") + errMsg(e), stderr || undefined);
    },
    [toast],
  );

  const loadSummary = useCallback(
    async (path: string) => {
      setLoadingSummary(true);
      try {
        const s = await api.summary(path);
        setSummary(s);
      } catch (e) {
        error(e, "Could not load repository");
      } finally {
        setLoadingSummary(false);
      }
    },
    [error],
  );

  const openRepo = useCallback(
    async (path: string) => {
      setLoadingSummary(true);
      try {
        const s = await api.openRepo(path);
        setRepo(s.root);
        setSummary(s);
        lsSet(LS_REPO, s.root);
        setRefreshToken((x) => x + 1);
        return true;
      } catch (e) {
        error(e, "Could not open repository");
        return false;
      } finally {
        setLoadingSummary(false);
      }
    },
    [error],
  );

  const refresh = useCallback(async () => {
    setRefreshToken((x) => x + 1);
    try {
      setHealth(await api.health());
    } catch (e) {
      error(e);
    }
    if (repo) await loadSummary(repo);
  }, [repo, loadSummary, error]);

  // initial load: health → default repo (server) or last repo (browser)
  useEffect(() => {
    let cancelled = false;
    (async () => {
      let h: Health | null = null;
      try {
        h = await api.health();
        if (!cancelled) setHealth(h);
      } catch (e) {
        error(e);
      }
      // a link may name the repository (#/merge?repo=...&path=..., used by the VS Code extension)
      const fromUrl = parseHash().params.get("repo");
      const initial = fromUrl || h?.default_repo || lsGet(LS_REPO);
      if (initial && !cancelled) {
        if (h?.default_repo && !fromUrl) {
          setRepo(h.default_repo);
          await loadSummary(h.default_repo);
        } else {
          await openRepo(initial);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const confirm = useCallback((o: ConfirmOptions) => {
    return new Promise<{ ok: boolean; checked: boolean }>((resolve) => {
      setConfirmChecked(!!o.checkbox?.initial);
      setConfirmState({ ...o, resolve });
    });
  }, []);

  const showUploadedDiff = useCallback(
    (name: string, data: FileDiff) => {
      setUploadedDiff({ name, data });
      navigate("diff", { upload: "1" });
    },
    [navigate],
  );

  const value = useMemo<Ctx>(
    () => ({
      route,
      params,
      navigate,
      repo,
      summary,
      health,
      loadingSummary,
      openRepo,
      refresh,
      refreshToken,
      toast,
      error,
      confirm,
      uploadedDiff,
      showUploadedDiff,
    }),
    [route, params, navigate, repo, summary, health, loadingSummary, openRepo, refresh, refreshToken, toast, error, confirm, uploadedDiff, showUploadedDiff],
  );

  const closeConfirm = (ok: boolean) => {
    if (!confirmState) return;
    confirmState.resolve({ ok, checked: confirmChecked });
    setConfirmState(null);
  };

  return (
    <AppCtx.Provider value={value}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast toast-${t.kind}`}>
            <div className="toast-text">{t.text}</div>
            {t.detail && <pre className="toast-detail">{t.detail}</pre>}
            <button className="toast-close" aria-label="Dismiss" onClick={() => setToasts((x) => x.filter((y) => y.id !== t.id))}>
              ×
            </button>
          </div>
        ))}
      </div>
      {confirmState && (
        <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && closeConfirm(false)}>
          <div className="modal" role="dialog" aria-modal="true" aria-labelledby="confirm-title">
            <h3 id="confirm-title">{confirmState.title}</h3>
            <div className="modal-body">{confirmState.body}</div>
            {confirmState.checkbox && (
              <label className="check">
                <input type="checkbox" checked={confirmChecked} onChange={(e) => setConfirmChecked(e.target.checked)} />
                {confirmState.checkbox.label}
              </label>
            )}
            <div className="modal-actions">
              <button onClick={() => closeConfirm(false)}>Cancel</button>
              <button className={confirmState.danger ? "btn-danger" : "btn-primary"} autoFocus onClick={() => closeConfirm(true)}>
                {confirmState.confirmLabel ?? "Confirm"}
              </button>
            </div>
          </div>
        </div>
      )}
    </AppCtx.Provider>
  );
}
