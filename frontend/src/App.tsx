import { useEffect, useState } from "react";
import { useApp, type Route } from "./store";
import { cls } from "./util";
import { Dashboard } from "./views/Dashboard";
import { Changes } from "./views/Changes";
import { DiffViewer } from "./views/DiffViewer";
import { MergeView } from "./views/Merge";
import { History } from "./views/History";
import { Branches } from "./views/Branches";
import { SettingsView } from "./views/Settings";

const NAV: { route: Route; label: string; icon: string }[] = [
  { route: "dashboard", label: "Dashboard", icon: "◧" },
  { route: "changes", label: "Changes", icon: "±" },
  { route: "diff", label: "Diff Viewer", icon: "⇆" },
  { route: "merge", label: "Merge Conflicts", icon: "⑂" },
  { route: "branches", label: "Branches", icon: "⎇" },
  { route: "history", label: "History", icon: "⟲" },
  { route: "settings", label: "Settings", icon: "⚙" },
];

export function App() {
  const { route, navigate, summary, repo, refresh, loadingSummary } = useApp();
  const [navOpen, setNavOpen] = useState(false);

  useEffect(() => setNavOpen(false), [route]);

  const conflictCount = summary?.conflicts.length ?? 0;
  const changeCount = summary?.changes.length ?? 0;

  return (
    <div className={cls("app", navOpen && "nav-open")}>
      <header className="topbar">
        <button className="icon-btn nav-toggle" aria-label="Toggle navigation" onClick={() => setNavOpen((v) => !v)}>
          ☰
        </button>
        <div className="brand">
          <span className="brand-mark">01</span>
          <span className="brand-name">BinaryGit</span>
        </div>
        <div className="topbar-repo" title={repo ?? ""}>
          {repo ? (
            <>
              <span className="repo-path mono">{repo}</span>
              {summary && (
                <span className="branch-pill" title="Current branch">
                  ⎇ {summary.branch ?? (summary.detached ? `detached @ ${summary.head?.slice(0, 8)}` : "(no commits)")}
                </span>
              )}
              {summary?.merge && <span className="badge badge-warn">merging</span>}
            </>
          ) : (
            <span className="muted">No repository open</span>
          )}
        </div>
        <button className="icon-btn" onClick={() => void refresh()} title="Refresh" aria-label="Refresh" disabled={loadingSummary}>
          <span className={cls(loadingSummary && "spin")}>↻</span>
        </button>
      </header>
      <nav className="sidebar" aria-label="Main">
        {NAV.map((n) => (
          <button key={n.route} className={cls("nav-item", route === n.route && "active")} onClick={() => navigate(n.route)}>
            <span className="nav-icon" aria-hidden>
              {n.icon}
            </span>
            <span className="nav-label">{n.label}</span>
            {n.route === "changes" && changeCount > 0 && <span className="nav-count">{changeCount}</span>}
            {n.route === "merge" && conflictCount > 0 && <span className="nav-count nav-count-warn">{conflictCount}</span>}
          </button>
        ))}
      </nav>
      <div className="nav-scrim" onClick={() => setNavOpen(false)} />
      <main className={cls("content", route === "diff" && "content-wide")}>
        {route === "dashboard" && <Dashboard />}
        {route === "changes" && <Changes />}
        {route === "diff" && <DiffViewer />}
        {route === "merge" && <MergeView />}
        {route === "branches" && <Branches />}
        {route === "history" && <History />}
        {route === "settings" && <SettingsView />}
      </main>
    </div>
  );
}
