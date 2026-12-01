import { useEffect, useState } from "react";
import { api } from "../api";
import { useApp } from "../store";
import type { Branch, MergePreview } from "../types";
import { Card, Empty, NeedRepo } from "../components/common";
import { cls, fmtDate } from "../util";

/** Branches: switch, compare, preview a merge (binary files merged in memory), merge. */
export function Branches() {
  const { repo, summary, navigate, error, toast, confirm, refresh, refreshToken } = useApp();
  const [branches, setBranches] = useState<Branch[] | null>(null);
  const [showRemote, setShowRemote] = useState(false);
  const [preview, setPreview] = useState<MergePreview | null>(null);
  const [previewing, setPreviewing] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!repo) return;
    api.branches(repo).then((r) => setBranches(r.branches), (e) => error(e, "Branches"));
  }, [repo, refreshToken, error]);

  if (!repo) return <NeedRepo />;
  const current = summary?.branch ?? null;
  const inProgress = !!summary?.merge;
  const dirty = (summary?.changes ?? []).some((c) => c.index !== "?" && (c.staged || c.unstaged));
  const list = (branches ?? []).filter((b) => showRemote || !b.remote);

  const switchTo = async (b: Branch) => {
    const r = await confirm({
      title: `Switch to ${b.name}?`,
      body: (
        <p>
          The working tree is updated to <code>{b.name}</code>. Git refuses the switch if it would overwrite uncommitted changes.
        </p>
      ),
      confirmLabel: "Switch",
    });
    if (!r.ok) return;
    setBusy(true);
    try {
      await api.checkout(repo, b.name);
      toast("success", `Switched to ${b.name}`);
      setPreview(null);
      await refresh();
    } catch (e) {
      error(e, "Switch branch");
    } finally {
      setBusy(false);
    }
  };

  const runPreview = async (b: Branch) => {
    setPreviewing(b.name);
    setPreview(null);
    try {
      setPreview(await api.mergePreview(repo, b.name));
    } catch (e) {
      error(e, "Merge preview");
    } finally {
      setPreviewing(null);
    }
  };

  const merge = async (p: MergePreview) => {
    const r = await confirm({
      title: `Merge ${p.branch} into ${current ?? "the current branch"}?`,
      body: (
        <>
          <p>
            {p.status === "clean"
              ? "No conflicts are expected; Git creates the merge commit."
              : `${p.conflicts} conflict(s) are expected; the merge stops and you resolve them on the Merge Conflicts page.`}
          </p>
          <p className="muted">You can abort a stopped merge from the Merge Conflicts page.</p>
        </>
      ),
      confirmLabel: "Merge",
    });
    if (!r.ok) return;
    setBusy(true);
    try {
      const res = await api.mergeBranch(repo, p.branch);
      await refresh();
      setPreview(null);
      if (res.ok) toast("success", `Merged ${p.branch}`);
      else {
        toast("info", `Merge stopped with ${res.conflicts.length} conflicted file(s)`);
        navigate("merge");
      }
    } catch (e) {
      error(e, "Merge");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="page">
      <h1>Branches</h1>
      {inProgress && (
        <div className="callout callout-warn">
          A {summary?.merge?.kind} is in progress — finish or abort it on the{" "}
          <button className="link" onClick={() => navigate("merge")}>
            Merge Conflicts
          </button>{" "}
          page before switching or merging.
        </div>
      )}
      <Card
        title="Branches"
        actions={
          <label className="check small">
            <input type="checkbox" checked={showRemote} onChange={(e) => setShowRemote(e.target.checked)} /> show remote branches
          </label>
        }
      >
        {branches === null ? (
          <div className="muted">Loading…</div>
        ) : list.length === 0 ? (
          <Empty>No branches.</Empty>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Branch</th>
                  <th>Commit</th>
                  <th>Last change</th>
                  <th>Upstream</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {list.map((b) => (
                  <tr key={b.name} className={cls(b.current && "row-current")}>
                    <td className="mono">
                      {b.current && <span className="badge">current</span>} {b.name}
                    </td>
                    <td className="mono">{b.sha}</td>
                    <td className="nowrap">{fmtDate(b.date)}</td>
                    <td className="mono muted">{b.upstream ?? ""}</td>
                    <td className="nowrap actions-cell">
                      {!b.current && (
                        <>
                          <button className="btn-sm" disabled={busy} onClick={() => navigate("changes", { a: current ?? "HEAD", b: b.name })} title="Files that differ">
                            Compare
                          </button>{" "}
                          <button className="btn-sm" disabled={busy || inProgress || !!previewing} onClick={() => void runPreview(b)} title="Predict the merge without changing anything">
                            {previewing === b.name ? "Analysing…" : "Merge…"}
                          </button>{" "}
                          {!b.remote && (
                            <button className="btn-sm" disabled={busy || inProgress} onClick={() => void switchTo(b)}>
                              Switch
                            </button>
                          )}
                        </>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {preview && (
        <Card title={`Merge preview: ${preview.branch} → ${current ?? "current branch"}`}>
          {preview.status === "up-to-date" ? (
            <div className="callout callout-ok">Already up to date — nothing to merge.</div>
          ) : (
            <>
              <div className={cls("callout", preview.status === "clean" ? "callout-ok" : "callout-warn")}>
                {preview.status === "clean"
                  ? `Expected to merge cleanly${preview.fast_forward ? " (fast-forward)" : ""}.`
                  : `${preview.conflicts} conflict(s) expected in binary files — you would resolve them after merging.`}
                <span className="muted small"> Binary files changed on both branches were merged in memory to predict this; nothing has been changed yet.</span>
              </div>
              <div className="table-wrap">
                <table className="table">
                  <thead>
                    <tr>
                      <th>File</th>
                      <th>Type</th>
                      <th>Changed on</th>
                      <th>Expected result</th>
                    </tr>
                  </thead>
                  <tbody>
                    {preview.files.map((f) => (
                      <tr key={f.path}>
                        <td className="mono">{f.path}</td>
                        <td>{f.format}</td>
                        <td>{f.changed_in}</td>
                        <td className={cls(f.conflicts ? "warn-text" : "")}>
                          {f.result}
                          {f.auto_merged ? <span className="muted small"> · {f.auto_merged} change(s) combined</span> : null}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {dirty && <div className="callout callout-warn small">Commit or stash your local changes before merging.</div>}
              <div className="actions">
                <button className="btn-primary" disabled={busy || dirty || inProgress} onClick={() => void merge(preview)}>
                  Merge {preview.branch} into {current ?? "current branch"}…
                </button>
                <button onClick={() => setPreview(null)}>Close</button>
              </div>
            </>
          )}
        </Card>
      )}
    </div>
  );
}
