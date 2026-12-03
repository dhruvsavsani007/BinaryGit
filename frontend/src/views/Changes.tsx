import { useEffect, useState } from "react";
import { api } from "../api";
import { useApp } from "../store";
import type { ChangedFile, FileStatus, LockInfo } from "../types";
import { Card, ChangeKind, Empty, NeedRepo } from "../components/common";
import { cls } from "../util";

const STATUS_NAMES: Record<string, string> = {
  M: "modified",
  A: "added",
  D: "deleted",
  R: "renamed",
  C: "copied",
  T: "typechange",
  U: "unmerged",
};

export function Changes() {
  const { repo, summary, navigate, refresh, error, toast, confirm, loadingSummary } = useApp();
  const [busy, setBusy] = useState<string | null>(null);
  const [locks, setLocks] = useState<LockInfo | null>(null);

  // Git LFS locks: asked separately (the LFS server may be slow or unreachable)
  useEffect(() => {
    if (!repo) return;
    let alive = true;
    api.locks(repo).then(
      (d) => alive && setLocks(d),
      () => alive && setLocks(null),
    );
    return () => {
      alive = false;
    };
  }, [repo, summary]);

  if (!repo) return <NeedRepo />;
  const changes = summary?.changes ?? [];

  const act = async (key: string, fn: () => Promise<unknown>, okMsg: string) => {
    setBusy(key);
    try {
      await fn();
      toast("success", okMsg);
      await refresh();
    } catch (e) {
      error(e);
    } finally {
      setBusy(null);
    }
  };

  const restore = async (f: FileStatus) => {
    const r = await confirm({
      title: "Discard working-tree changes?",
      body: (
        <>
          <p>
            This restores <code>{f.path}</code> from the index and <strong>permanently discards</strong> its unstaged changes in the working
            tree.
          </p>
          <p className="muted">Staged changes are kept. This cannot be undone.</p>
        </>
      ),
      confirmLabel: "Discard changes",
      danger: true,
    });
    if (!r.ok) return;
    await act(`restore:${f.path}`, () => api.restore(repo, [f.path], true), `Restored ${f.path}`);
  };

  const lockAct = (path: string, locked: boolean) =>
    act(`lock:${path}`, async () => {
      await api.setLock(repo, path, locked);
      setLocks(await api.locks(repo, true));
    }, locked ? `Locked ${path}` : `Unlocked ${path}`);
  const lockedByOthers = changes.filter((f) => locks?.files[f.path]?.state === "locked_by_other");

  const viewDiff = (f: FileStatus, staged: boolean) =>
    navigate("diff", {
      path: f.path,
      old: "HEAD",
      new: staged ? "INDEX" : "WORKTREE",
      old_path: f.orig_path ?? undefined,
    });

  return (
    <div className="page">
      <h1>Changes</h1>
      <Card
        title={
          <>
            Working tree <span className="muted">({changes.length} file{changes.length === 1 ? "" : "s"})</span>
          </>
        }
        actions={
          <button className="btn-sm" onClick={() => void refresh()} disabled={loadingSummary}>
            Refresh
          </button>
        }
      >
        {lockedByOthers.length > 0 && (
          <div className="callout callout-warn small">
            {lockedByOthers.length} changed file{lockedByOthers.length === 1 ? " is" : "s are"} locked by someone else (Git LFS):{" "}
            {lockedByOthers.map((f) => `${f.path} (${locks?.files[f.path]?.owner})`).join(", ")}. Your changes will conflict with theirs and
            the server will refuse the push until they unlock.
          </div>
        )}
        {locks?.error && locks.available && (
          <div className="muted small">Git LFS locks: {locks.error}{locks.source === "cached" ? " (showing the cached list)" : ""}</div>
        )}
        {changes.length === 0 ? (
          <Empty>Working tree clean.</Empty>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Path</th>
                  <th>Type</th>
                  <th>Change</th>
                  <th>State</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {changes.map((f) => {
                  const untracked = f.index === "?";
                  return (
                    <tr key={f.path} className={cls(f.conflicted && "row-conflict")}>
                      <td className="mono">
                        {f.orig_path && <span className="muted">{f.orig_path} → </span>}
                        {f.path}
                      </td>
                      <td>
                        {f.label} {f.supported ? <span className="badge badge-ok">supported</span> : <span className="badge">opaque</span>}
                      </td>
                      <td>
                        <ChangeKind kind={f.change} />
                      </td>
                      <td className="nowrap">
                        {f.conflicted && <span className="badge badge-warn">conflict</span>}
                        {f.staged && <span className="badge badge-staged">staged</span>}
                        {f.unstaged && <span className="badge">{untracked ? "untracked" : "unstaged"}</span>}
                        <LockBadge hint={locks?.files[f.path]} />
                      </td>
                      <td className="actions-cell">
                        {locks?.available && !untracked && locks.files[f.path]?.state === "lockable" && (
                          <button className="btn-sm" disabled={busy !== null} onClick={() => void lockAct(f.path, true)} title="git lfs lock: nobody else can push changes to it">
                            Lock
                          </button>
                        )}
                        {locks?.available && locks.files[f.path]?.state === "locked_by_you" && (
                          <button className="btn-sm" disabled={busy !== null} onClick={() => void lockAct(f.path, false)} title="git lfs unlock">
                            Unlock
                          </button>
                        )}
                        {f.conflicted ? (
                          <button className="btn-sm btn-primary" onClick={() => navigate("merge", { path: f.path })}>
                            Resolve
                          </button>
                        ) : (
                          <>
                            {f.unstaged && (
                              <button className="btn-sm" onClick={() => viewDiff(f, false)} title="Working tree vs HEAD">
                                View diff
                              </button>
                            )}
                            {f.staged && (
                              <button className="btn-sm" onClick={() => viewDiff(f, true)} title="Index (staged) vs HEAD">
                                {f.unstaged ? "Staged diff" : "View diff"}
                              </button>
                            )}
                            {f.unstaged && (
                              <button className="btn-sm" disabled={busy !== null} onClick={() => void act(`stage:${f.path}`, () => api.stage(repo, [f.path]), `Staged ${f.path}`)}>
                                Stage
                              </button>
                            )}
                            {f.staged && (
                              <button className="btn-sm" disabled={busy !== null} onClick={() => void act(`unstage:${f.path}`, () => api.unstage(repo, [f.path]), `Unstaged ${f.path}`)}>
                                Unstage
                              </button>
                            )}
                            {f.unstaged && !untracked && (
                              <button className="btn-sm btn-danger-outline" disabled={busy !== null} onClick={() => void restore(f)}>
                                Restore
                              </button>
                            )}
                            <button className="btn-sm" onClick={() => navigate("history", { path: f.path })}>
                              History
                            </button>
                          </>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>
      <ComparePanel />
    </div>
  );
}

function ComparePanel() {
  const { repo, navigate, error, refreshToken, params } = useApp();
  const [branches, setBranches] = useState<string[]>([]);
  // ?a=&b= (e.g. from the Branches view) pre-fills the comparison
  const [a, setA] = useState(params.get("a") ?? "HEAD");
  const [b, setB] = useState(params.get("b") ?? "WORKTREE");
  const [files, setFiles] = useState<ChangedFile[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [cmp, setCmp] = useState<{ a: string; b: string } | null>(null);

  useEffect(() => {
    if (!repo) return;
    api.branches(repo).then((r) => setBranches(r.branches.filter((b) => !b.remote).map((b) => b.name).concat(r.branches.filter((b) => b.remote).map((b) => b.name))), (e) => error(e, "Branches"));
  }, [repo, refreshToken, error]);

  if (!repo) return null;

  const run = async () => {
    setLoading(true);
    try {
      const r = await api.compare(repo, a.trim() || "HEAD", b.trim() || "WORKTREE");
      setFiles(r);
      setCmp({ a: a.trim() || "HEAD", b: b.trim() || "WORKTREE" });
    } catch (e) {
      error(e, "Compare failed");
    } finally {
      setLoading(false);
    }
  };

  const options = ["HEAD", "WORKTREE", "INDEX", ...branches];

  return (
    <Card title="Compare revisions">
      <datalist id="rev-options">
        {options.map((o) => (
          <option key={o} value={o} />
        ))}
      </datalist>
      <form
        className="row-form wrap"
        onSubmit={(e) => {
          e.preventDefault();
          void run();
        }}
      >
        <label className="field">
          <span>From (A)</span>
          <input list="rev-options" className="mono" value={a} onChange={(e) => setA(e.target.value)} placeholder="branch / commit" />
        </label>
        <select aria-label="Pick branch for A" onChange={(e) => e.target.value && setA(e.target.value)} value="">
          <option value="">branch…</option>
          {branches.map((x) => (
            <option key={x} value={x}>
              {x}
            </option>
          ))}
        </select>
        <button type="button" className="icon-btn" title="Swap" onClick={() => { setA(b); setB(a); }}>
          ⇄
        </button>
        <label className="field">
          <span>To (B)</span>
          <input list="rev-options" className="mono" value={b} onChange={(e) => setB(e.target.value)} placeholder="branch / commit / WORKTREE / INDEX" />
        </label>
        <select aria-label="Pick branch for B" onChange={(e) => e.target.value && setB(e.target.value)} value="">
          <option value="">branch…</option>
          {["WORKTREE", "INDEX", ...branches].map((x) => (
            <option key={x} value={x}>
              {x}
            </option>
          ))}
        </select>
        <button className="btn-primary" type="submit" disabled={loading}>
          {loading ? "Comparing…" : "Compare"}
        </button>
      </form>
      {files &&
        cmp &&
        (files.length === 0 ? (
          <Empty>
            No differences between <code>{cmp.a}</code> and <code>{cmp.b}</code>.
          </Empty>
        ) : (
          <div className="table-wrap">
            <table className="table hover">
              <thead>
                <tr>
                  <th>Status</th>
                  <th>Path</th>
                  <th>Type</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {files.map((f) => (
                  <tr
                    key={f.path}
                    className="clickable"
                    onClick={() => navigate("diff", { path: f.path, old: cmp.a, new: cmp.b, old_path: f.old_path ?? undefined })}
                  >
                    <td>
                      <ChangeKind kind={STATUS_NAMES[f.status[0]] ?? f.status} />
                    </td>
                    <td className="mono">
                      {f.old_path && <span className="muted">{f.old_path} → </span>}
                      {f.path}
                    </td>
                    <td>
                      {f.label} {f.supported ? <span className="badge badge-ok">supported</span> : <span className="badge">opaque</span>}
                    </td>
                    <td>
                      <button className="btn-sm">View diff</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
    </Card>
  );
}

const LOCK_LABELS: Record<string, [string, string]> = {
  locked_by_other: ["locked", "badge-warn"],
  locked_by_you: ["locked by you", "badge-ok"],
  lockable: ["lockable", ""],
  suggest_lockable: ["make lockable?", ""],
};

/** Git LFS lock state of a file, with the hint as tooltip. */
export function LockBadge({ hint }: { hint?: { state: string; owner: string | null; message: string } }) {
  if (!hint) return null;
  const [label, klass] = LOCK_LABELS[hint.state] ?? [hint.state, ""];
  return (
    <span className={cls("badge", klass)} title={hint.message}>
      🔒 {hint.state === "locked_by_other" ? `${label} by ${hint.owner}` : label}
    </span>
  );
}
