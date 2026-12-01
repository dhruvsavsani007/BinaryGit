import { useEffect, useState } from "react";
import { api, fileToBase64 } from "../api";
import { useApp } from "../store";
import { Card, Empty, ProgressBar } from "../components/common";
import { cls, fmtDate } from "../util";

export function Dashboard() {
  const { repo, summary, openRepo, navigate, error, refreshToken, loadingSummary } = useApp();
  const [path, setPath] = useState(repo ?? "");
  const [recent, setRecent] = useState<{ path: string; exists: boolean }[]>([]);
  const [browsing, setBrowsing] = useState(false);

  useEffect(() => {
    api.recentRepos().then(setRecent, (e) => error(e, "Recent repositories"));
  }, [refreshToken, error]);

  useEffect(() => {
    if (repo) setPath(repo);
  }, [repo]);

  const changes = summary?.changes ?? [];
  const staged = changes.filter((c) => c.staged).length;
  const unstaged = changes.filter((c) => c.unstaged).length;
  const binary = summary?.binary_changes ?? 0;

  return (
    <div className="page">
      <h1>Dashboard</h1>
      {summary?.merge && (
        <div className="callout callout-warn banner">
          <strong>{summary.merge.kind ? summary.merge.kind[0].toUpperCase() + summary.merge.kind.slice(1) : "Merge"} in progress.</strong> {summary.conflicts.length} conflicted file{summary.conflicts.length === 1 ? "" : "s"}.{" "}
          <button className="btn-sm btn-primary" onClick={() => navigate("merge")}>
            Resolve conflicts
          </button>
        </div>
      )}
      <div className="dash-grid">
        <Card title="Repository">
          <form
            className="row-form"
            onSubmit={(e) => {
              e.preventDefault();
              if (path.trim()) void openRepo(path.trim());
            }}
          >
            <input className="grow mono" placeholder="C:\path\to\repo" value={path} onChange={(e) => setPath(e.target.value)} aria-label="Repository path" />
            <button
              type="button"
              disabled={browsing || loadingSummary}
              title="Choose the repository folder in a file explorer window"
              onClick={async () => {
                setBrowsing(true);
                try {
                  const res = await api.pickFolder(path.trim() || repo);
                  if (res.path) {
                    setPath(res.path);
                    void openRepo(res.path);
                  }
                } catch (e) {
                  error(e, "Browse for folder");
                } finally {
                  setBrowsing(false);
                }
              }}
            >
              {browsing ? "Waiting for selection…" : "Browse…"}
            </button>
            <button className="btn-primary" type="submit" disabled={!path.trim() || loadingSummary}>
              Open
            </button>
          </form>
          {recent.length > 0 && (
            <>
              <h3 className="sub">Recent</h3>
              <ul className="plain-list">
                {recent.map((r) => (
                  <li key={r.path}>
                    <button className={cls("link mono", !r.exists && "strike")} disabled={!r.exists} onClick={() => void openRepo(r.path)} title={r.exists ? "Open" : "Path no longer exists"}>
                      {r.path}
                    </button>
                    {r.path === repo && <span className="badge">current</span>}
                  </li>
                ))}
              </ul>
            </>
          )}
        </Card>

        {summary && (
          <Card title="Status" actions={<button className="btn-sm" onClick={() => navigate("changes")}>Open Changes</button>}>
            <div className="stats">
              <div className="stat">
                <div className="stat-num">⎇ {summary.branch ?? (summary.detached ? "detached" : "—")}</div>
                <div className="stat-label">branch {summary.head ? <span className="mono">@ {summary.head.slice(0, 8)}</span> : "(no commits yet)"}</div>
              </div>
              <div className="stat">
                <div className="stat-num">{changes.length}</div>
                <div className="stat-label">uncommitted files</div>
              </div>
              <div className="stat">
                <div className="stat-num">{binary}</div>
                <div className="stat-label">supported binary files</div>
              </div>
              <div className="stat">
                <div className="stat-num">
                  {staged} / {unstaged}
                </div>
                <div className="stat-label">staged / unstaged</div>
              </div>
              <div className={cls("stat", summary.conflicts.length > 0 && "stat-warn")}>
                <div className="stat-num">{summary.conflicts.length}</div>
                <div className="stat-label">conflicted</div>
              </div>
            </div>
            {summary.conflicts.length > 0 && (
              <>
                <h3 className="sub">Conflicted files</h3>
                <ul className="plain-list">
                  {summary.conflicts.map((p) => (
                    <li key={p}>
                      <button className="link mono" onClick={() => navigate("merge", { path: p })}>
                        {p}
                      </button>
                    </li>
                  ))}
                </ul>
              </>
            )}
          </Card>
        )}

        <CompareFilesCard />

        {summary && (
          <Card title="Recent binary file commits" className="span-2">
            {summary.recent_binary_commits.length === 0 ? (
              <Empty>No commits touching supported binary files yet.</Empty>
            ) : (
              <div className="table-wrap">
                <table className="table">
                  <thead>
                    <tr>
                      <th>Commit</th>
                      <th>File</th>
                      <th>Subject</th>
                      <th>Author</th>
                      <th>Date</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {summary.recent_binary_commits.map((c) => (
                      <tr key={c.sha + c.path}>
                        <td className="mono">{c.short}</td>
                        <td className="mono">
                          {c.old_path ? (
                            <span title={`renamed from ${c.old_path}`}>
                              <span className="muted">{c.old_path} → </span>
                              {c.path}
                            </span>
                          ) : (
                            c.path
                          )}
                        </td>
                        <td>{c.subject}</td>
                        <td>{c.author}</td>
                        <td className="nowrap">{fmtDate(c.date)}</td>
                        <td className="nowrap">
                          <button
                            className="btn-sm"
                            onClick={() =>
                              navigate("diff", { path: c.path, old: `${c.sha}~1`, new: c.sha, ...(c.old_path ? { old_path: c.old_path } : {}) })
                            }
                            title="Diff against parent commit"
                          >
                            Diff
                          </button>{" "}
                          <button className="btn-sm" onClick={() => navigate("history", { path: c.path })}>
                            History
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        )}
        {!repo && !loadingSummary && (
          <Card title="Getting started" className="span-2">
            <p>
              Enter the path of a Git repository above (or start the server with <code>binarygit serve --repo PATH</code>). You can also compare
              two local files without a repository using the card on the right.
            </p>
          </Card>
        )}
      </div>
    </div>
  );
}

function CompareFilesCard() {
  const { showUploadedDiff, error } = useApp();
  const [a, setA] = useState<File | null>(null);
  const [b, setB] = useState<File | null>(null);
  const [ignoreFormatting, setIgnoreFormatting] = useState(false);
  const [busy, setBusy] = useState(false);

  const run = async () => {
    if (!a || !b) return;
    setBusy(true);
    try {
      const [oa, ob] = await Promise.all([fileToBase64(a), fileToBase64(b)]);
      const d = await api.diffUpload(b.name, oa, ob, ignoreFormatting);
      d.old_label = a.name;
      d.new_label = b.name;
      showUploadedDiff(a.name === b.name ? b.name : `${a.name} ↔ ${b.name}`, d);
    } catch (e) {
      error(e, "Compare failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card title="Compare two files">
      <p className="muted small">Upload two local files (e.g. two versions of a workbook). Nothing is written to disk.</p>
      <div className="file-pick">
        <label>
          <span>Old (A)</span>
          <input type="file" onChange={(e) => setA(e.target.files?.[0] ?? null)} />
        </label>
        <label>
          <span>New (B)</span>
          <input type="file" onChange={(e) => setB(e.target.files?.[0] ?? null)} />
        </label>
      </div>
      <label className="check">
        <input type="checkbox" checked={ignoreFormatting} onChange={(e) => setIgnoreFormatting(e.target.checked)} /> Ignore formatting
      </label>
      <div className="actions">
        <button className="btn-primary" disabled={!a || !b || busy} onClick={() => void run()}>
          {busy ? "Comparing…" : "Compare"}
        </button>
      </div>
      {busy && <ProgressBar percent={50} label="uploading and comparing" />}
    </Card>
  );
}
