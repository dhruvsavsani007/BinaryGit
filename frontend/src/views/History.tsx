import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import { useApp } from "../store";
import type { Commit } from "../types";
import { Card, Empty, NeedRepo } from "../components/common";
import { cls, fmtDate } from "../util";

export function History() {
  const { repo, summary, params, navigate, error } = useApp();
  const initial = params.get("path") ?? "";
  const [path, setPath] = useState(initial);
  const [loadedPath, setLoadedPath] = useState<string | null>(null);
  const [commits, setCommits] = useState<Commit[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [selA, setSelA] = useState<string | null>(null);
  const [selB, setSelB] = useState<string | null>(null);

  const suggestions = useMemo(() => {
    const s = new Set<string>();
    summary?.changes.forEach((c) => c.supported && s.add(c.path));
    summary?.recent_binary_commits.forEach((c) => s.add(c.path));
    return [...s].sort();
  }, [summary]);

  const load = async (p: string) => {
    if (!repo || !p.trim()) return;
    setLoading(true);
    try {
      const r = await api.log(repo, p.trim(), 300);
      setCommits(r);
      setLoadedPath(p.trim());
      setSelA(r[1]?.sha ?? null);
      setSelB(r[0]?.sha ?? null);
    } catch (e) {
      error(e, "History");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (initial && repo) {
      setPath(initial);
      void load(initial);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initial, repo]);

  if (!repo) return <NeedRepo />;

  const byId = new Map((commits ?? []).map((c, i) => [c.sha, { c, i }]));
  const filePathAt = (c: Commit) => c.path ?? loadedPath ?? path;

  const diffParent = (c: Commit, i: number) => {
    const older = commits?.[i + 1];
    navigate("diff", {
      path: filePathAt(c),
      old: c.parents[0] ?? `${c.sha}~1`,
      new: c.sha,
      old_path: older && older.path && older.path !== filePathAt(c) ? older.path : undefined,
    });
  };

  const diffWorktree = (c: Commit) => {
    const cur = loadedPath ?? path;
    navigate("diff", { path: cur, old: c.sha, new: "WORKTREE", old_path: filePathAt(c) !== cur ? filePathAt(c) : undefined });
  };

  const diffSelected = () => {
    if (!selA || !selB) return;
    let a = byId.get(selA);
    let b = byId.get(selB);
    if (!a || !b) return;
    // make A the older commit (higher index in the log)
    if (a.i < b.i) [a, b] = [b, a];
    navigate("diff", {
      path: filePathAt(b.c),
      old: a.c.sha,
      new: b.c.sha,
      old_path: filePathAt(a.c) !== filePathAt(b.c) ? filePathAt(a.c) : undefined,
    });
  };

  return (
    <div className="page">
      <h1>History</h1>
      <Card>
        <datalist id="history-paths">
          {suggestions.map((s) => (
            <option key={s} value={s} />
          ))}
        </datalist>
        <form
          className="row-form"
          onSubmit={(e) => {
            e.preventDefault();
            if (path.trim() === initial) void load(path);
            else navigate("history", { path: path.trim() });
          }}
        >
          <input className="grow mono" list="history-paths" placeholder="path/to/file.xlsx" value={path} onChange={(e) => setPath(e.target.value)} aria-label="File path" />
          <button className="btn-primary" type="submit" disabled={!path.trim() || loading}>
            {loading ? "Loading…" : "Show history"}
          </button>
        </form>
        {suggestions.length > 0 && !commits && (
          <div className="suggest">
            {suggestions.slice(0, 12).map((s) => (
              <button
                key={s}
                className="chip-btn mono"
                onClick={() => {
                  setPath(s);
                  navigate("history", { path: s });
                }}
              >
                {s}
              </button>
            ))}
          </div>
        )}
      </Card>

      {commits && (
        <Card
          title={
            <>
              <span className="mono">{loadedPath}</span> <span className="muted">({commits.length} commit{commits.length === 1 ? "" : "s"})</span>
            </>
          }
          actions={
            <button className="btn-sm btn-primary" disabled={!selA || !selB || selA === selB} onClick={diffSelected}>
              Diff selected A → B
            </button>
          }
        >
          {commits.length === 0 ? (
            <Empty>No commits found for this path.</Empty>
          ) : (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th title="Old side">A</th>
                    <th title="New side">B</th>
                    <th>Commit</th>
                    <th>Subject</th>
                    <th>Author</th>
                    <th>Date</th>
                    <th>Path</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  {commits.map((c, i) => (
                    <tr key={c.sha} className={cls((c.sha === selA || c.sha === selB) && "row-sel")}>
                      <td>
                        <input type="radio" name="sel-a" aria-label={`Select ${c.short} as A`} checked={selA === c.sha} onChange={() => setSelA(c.sha)} />
                      </td>
                      <td>
                        <input type="radio" name="sel-b" aria-label={`Select ${c.short} as B`} checked={selB === c.sha} onChange={() => setSelB(c.sha)} />
                      </td>
                      <td className="mono">{c.short}</td>
                      <td>{c.subject}</td>
                      <td title={c.email}>{c.author}</td>
                      <td className="nowrap">{fmtDate(c.date)}</td>
                      <td className="mono small">{c.path && c.path !== loadedPath ? c.path : ""}</td>
                      <td className="nowrap">
                        <button className="btn-sm" onClick={() => diffParent(c, i)} title="Compare with the parent commit">
                          vs parent
                        </button>{" "}
                        <button className="btn-sm" onClick={() => diffWorktree(c)} title="Compare with the working tree">
                          vs worktree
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
    </div>
  );
}
