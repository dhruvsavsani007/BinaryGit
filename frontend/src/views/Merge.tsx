import { useCallback, useEffect, useMemo, useState } from "react";
import { api, errMsg } from "../api";
import { useApp } from "../store";
import type { Conflict, ConflictFile, Json, MergeSession, MergeState, SheetCells, Validation } from "../types";
import { Card, CatBadge, Empty, NeedRepo, ValueView, Warnings } from "../components/common";
import { ResultDiff } from "../components/ResultDiff";
import { ResultPreview } from "../components/ResultPreview";
import { a1, cellText, cls, colLetter, isCellRef, parseRef } from "../util";

// Module-level cache of the conflict list; an open session is restored by id when
// the user navigates back. (The server keeps and persists decisions.)
const cache: { repo: string | null; list: { merge: MergeState | null; files: ConflictFile[] } | null; sessionId: string | null } = {
  repo: null,
  list: null,
  sessionId: null,
};

const CELL_CATEGORIES = new Set(["cell_value", "formula", "format"]);
/** Option names that need a friendlier button label (structured formats). */
const OPTION_LABELS: Record<string, string> = { both: "Keep both (ours first)", both_theirs_first: "Keep both (theirs first)" };
const GROUP_PAGE = 100;

export function MergeView() {
  const { repo, params, navigate, error, confirm, refresh: refreshApp } = useApp();
  const [list, setList] = useState(cache.repo === repo ? cache.list : null);
  const [loadingList, setLoadingList] = useState(false);
  const [session, setSession] = useState<MergeSession | null>(null);
  const [opening, setOpening] = useState<string | null>(null);
  const wantedPath = params.get("path");

  const loadList = useCallback(async () => {
    if (!repo) return null;
    setLoadingList(true);
    try {
      const r = await api.conflicts(repo);
      cache.repo = repo;
      cache.list = r;
      setList(r);
      return r;
    } catch (e) {
      error(e, "Conflicts");
      return null;
    } finally {
      setLoadingList(false);
    }
  }, [repo, error]);

  const openSession = useCallback(
    async (f: ConflictFile, fresh: boolean) => {
      if (!repo) return;
      setOpening(f.path);
      try {
        let s: MergeSession;
        if (!fresh && f.session_id) {
          try {
            s = await api.session(f.session_id);
          } catch {
            s = await api.newSession(repo, f.path);
          }
        } else {
          s = await api.newSession(repo, f.path);
        }
        cache.sessionId = s.id;
        setSession(s);
      } catch (e) {
        error(e, `Cannot open ${f.path}`);
      } finally {
        setOpening(null);
      }
    },
    [repo, error],
  );

  // initial: restore cached session or load the list
  useEffect(() => {
    if (!repo) return;
    let cancelled = false;
    (async () => {
      if (cache.repo === repo && cache.list && cache.sessionId) {
        try {
          const s = await api.session(cache.sessionId);
          if (!cancelled && (!wantedPath || s.path === wantedPath)) {
            setSession(s);
            return;
          }
        } catch {
          cache.sessionId = null;
        }
      }
      let l = cache.repo === repo ? cache.list : null;
      if (!l) l = await loadList();
      if (cancelled || !l) return;
      if (wantedPath) {
        const f = l.files.find((x) => x.path === wantedPath);
        if (f) void openSession(f, false);
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [repo, wantedPath]);

  if (!repo) return <NeedRepo />;

  const refreshList = async () => {
    const r = await confirm({
      title: "Re-analyse conflicted files?",
      body: (
        <p>
          Refreshing re-runs the three-way analysis for every conflicted file. Any decisions you made in open merge sessions that were not yet
          written are discarded.
        </p>
      ),
      confirmLabel: "Re-analyse",
    });
    if (!r.ok) return;
    setSession(null);
    cache.sessionId = null;
    await loadList();
  };

  const closeSession = () => {
    if (session && cache.list) {
      // keep the list's counts in sync with the session we just left
      cache.list = {
        ...cache.list,
        files: cache.list.files.map((f) =>
          f.path === session.path
            ? { ...f, session_id: session.id, unresolved_count: session.unresolved_count, conflict_count: session.conflict_count, categories: session.categories }
            : f,
        ),
      };
      setList(cache.list);
    }
    setSession(null);
    cache.sessionId = null;
    navigate("merge");
  };

  return (
    <div className="page">
      <h1>Merge Conflicts</h1>
      {!session && (
        <Card
          title={
            <>
              Conflicted files {list && <span className="muted">({list.files.length})</span>}
              {list?.merge && <span className="badge badge-warn">{list.merge.kind || "merge"} in progress</span>}
            </>
          }
          actions={
            <button className="btn-sm" onClick={() => void refreshList()} disabled={loadingList}>
              {loadingList ? "Analysing…" : "Refresh"}
            </button>
          }
        >
          {!list ? (
            <div className="muted">{loadingList ? "Analysing conflicted files…" : "—"}</div>
          ) : list.files.length === 0 ? (
            <Empty>No conflicted files. {list.merge ? "All conflicts are resolved — commit to finish the merge." : ""}</Empty>
          ) : (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th>Path</th>
                    <th>Type</th>
                    <th>Conflicts</th>
                    <th>Categories</th>
                    <th>Auto-merged</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  {list.files.map((f) => (
                    <tr key={f.path}>
                      <td className="mono">{f.path}</td>
                      <td>
                        {f.label} {!f.merge && <span className="badge">no merge support</span>}
                      </td>
                      <td>
                        {f.conflict_count !== undefined ? (
                          <>
                            <strong>{f.unresolved_count}</strong> / {f.conflict_count} unresolved
                          </>
                        ) : (
                          "—"
                        )}
                      </td>
                      <td>
                        <div className="badges">
                          {Object.entries(f.categories ?? {}).map(([k, v]) => (
                            <CatBadge key={k} cat={k} count={v} />
                          ))}
                        </div>
                        {f.error && <div className="error-text small">{f.error}</div>}
                        {f.stages.length < 3 && !f.error && <div className="muted small">stages: {f.stages.join(", ")}</div>}
                      </td>
                      <td>{f.auto_merged ?? "—"}</td>
                      <td>
                        {f.merge && !f.error && (
                          <button className="btn-sm btn-primary" disabled={opening !== null} onClick={() => navigate("merge", { path: f.path })}>
                            {opening === f.path ? "Opening…" : "Resolve"}
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      )}
      {session && (
        <SessionView
          session={session}
          setSession={setSession}
          onClose={closeSession}
          onApplied={() => {
            cache.list = null;
            void refreshApp();
          }}
        />
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------

function SessionView({
  session,
  setSession,
  onClose,
  onApplied,
}: {
  session: MergeSession;
  setSession: (s: MergeSession) => void;
  onClose: () => void;
  onApplied: () => void;
}) {
  const { error, toast, confirm } = useApp();
  const [busy, setBusy] = useState(false);
  const [validation, setValidation] = useState<Validation | null>(null);
  const [validating, setValidating] = useState(false);
  const [autoStage, setAutoStage] = useState(false);
  const [createBackups, setCreateBackups] = useState(true);
  const [showNotes, setShowNotes] = useState(false);
  const [onlyUnresolved, setOnlyUnresolved] = useState(false);
  const [showResult, setShowResult] = useState(false);
  const [resultMode, setResultMode] = useState<"grid" | "changes">("grid");
  const { repo, refresh } = useApp();
  const [lockHint, setLockHint] = useState<string | null>(null);

  // Git LFS: was this file locked by someone, or would locking such files avoid the next conflict?
  useEffect(() => {
    if (!repo || !session.repo) return;
    let alive = true;
    api.locks(repo).then(
      (d) => {
        const h = d.files[session.path];
        if (alive && h && (h.state === "suggest_lockable" || h.state === "locked_by_other")) setLockHint(h.message);
      },
      () => undefined,
    );
    return () => {
      alive = false;
    };
  }, [repo, session.repo, session.path]);

  useEffect(() => {
    api.settings().then(
      (s) => {
        setAutoStage(s.auto_stage_after_resolve);
        setCreateBackups(s.create_backups);
      },
      () => undefined,
    );
  }, []);

  const sid = session.id;

  const run = async (fn: () => Promise<MergeSession>, msg?: (s: MergeSession) => string) => {
    setBusy(true);
    try {
      const s = await fn();
      setSession(s);
      setValidation(null); // decisions changed → must re-validate
      if (msg) toast("success", msg(s));
    } catch (e) {
      error(e);
    } finally {
      setBusy(false);
    }
  };

  const groups = useMemo(() => {
    const m = new Map<string, Conflict[]>();
    for (const c of session.conflicts) {
      if (onlyUnresolved && c.resolution) continue;
      const g = m.get(c.category);
      if (g) g.push(c);
      else m.set(c.category, [c]);
    }
    return [...m.entries()];
  }, [session, onlyUnresolved]);

  const validate = async () => {
    setValidating(true);
    try {
      setValidation(await api.preview(sid));
    } catch (e) {
      error(e, "Validation");
    } finally {
      setValidating(false);
    }
  };

  const canWrite = !!validation?.ok && session.complete && !!session.repo && !session.applied;

  const write = async () => {
    const r = await confirm({
      title: "Write the resolved file?",
      body: (
        <>
          <p>
            The merged and validated result will be written to <code>{session.path}</code> in the working tree.
          </p>
          <p>
            {createBackups ? (
              <>
                A backup of the current working-tree file is saved first under <code>.git/binarygit/backups/</code>.
              </>
            ) : (
              <>The server keeps a backup of the current file under <code>.git/binarygit/backups/</code> before writing.</>
            )}
          </p>
          <p className="muted">
            The conflict is only marked as resolved in Git if you tick the box below. Otherwise run <code>git add</code> yourself after checking the file.
          </p>
        </>
      ),
      confirmLabel: "Write file",
      checkbox: { label: "Also mark as resolved (git add)", initial: autoStage },
    });
    if (!r.ok) return;
    setBusy(true);
    try {
      const res = await api.apply(sid, r.checked);
      setSession(res.session);
      toast("success", `Wrote ${session.path}${res.applied.staged ? " and marked it resolved" : ""}`);
      onApplied();
    } catch (e) {
      error(e, "Write failed");
    } finally {
      setBusy(false);
    }
  };

  const op = session.labels?.operation;
  const opName = op && op !== "conflict" ? op : null;

  const finishOperation = async () => {
    if (!repo || !opName) return;
    const r = await confirm({
      title: `Continue the ${opName}?`,
      body: (
        <>
          <p>
            Git will create the {opName === "merge" ? "merge commit" : "commit"} with its prepared message
            {opName === "rebase" ? " and continue replaying the remaining commits" : ""}.
          </p>
          <p className="muted">Every conflicted file must already be resolved and staged.</p>
        </>
      ),
      confirmLabel: `Continue ${opName}`,
    });
    if (!r.ok) return;
    setBusy(true);
    try {
      await api.continueOp(repo);
      toast("success", `${opName} continued`);
      refresh();
      onApplied();
    } catch (e) {
      error(e, `Continue ${opName}`);
    } finally {
      setBusy(false);
    }
  };

  const abortOperation = async () => {
    if (!repo || !opName) return;
    const r = await confirm({
      title: `Abort the ${opName}?`,
      body: <p>This restores the state before the {opName} started and discards every conflict resolution.</p>,
      confirmLabel: `Abort ${opName}`,
      danger: true,
    });
    if (!r.ok) return;
    setBusy(true);
    try {
      await api.abortOp(repo);
      toast("success", `${opName} aborted`);
      refresh();
      onClose();
    } catch (e) {
      error(e, `Abort ${opName}`);
    } finally {
      setBusy(false);
    }
  };

  const resolvedPct = session.conflict_count ? Math.round(((session.conflict_count - session.unresolved_count) / session.conflict_count) * 100) : 100;

  return (
    <>
      <div className="merge-head">
        <div>
          <button className="link" onClick={onClose}>
            ← All conflicted files
          </button>
          <h2 className="mono">{session.path}</h2>
          <div className="muted small">
            {session.format} · session {session.id}
            {!session.has_base && " · no common ancestor (two-way merge)"}
          </div>
        </div>
        <div className="downloads">
          <a className="btn btn-sm" href={api.sessionDownloadUrl(sid)} download>
            Download merged output
          </a>
          {(["html", "md", "json"] as const).map((f) => (
            <a key={f} className="btn btn-sm" href={api.sessionReportUrl(sid, f)} download>
              Report {f.toUpperCase()}
            </a>
          ))}
        </div>
      </div>

      {session.labels && (session.labels.ours || session.labels.theirs) && (
        <div className="callout callout-info small side-labels">
          {opName && <strong className="op-name">{opName} in progress · </strong>}
          <span>
            <b>ours</b> = {session.labels.ours}
          </span>
          <span>
            <b>theirs</b> = {session.labels.theirs}
          </span>
          {session.labels.base && (
            <span>
              <b>base</b> = {session.labels.base}
            </span>
          )}
          {session.labels.note && <div className="warn-text">⚠ {session.labels.note}</div>}
        </div>
      )}
      {lockHint && <div className="callout callout-info small">🔒 {lockHint}</div>}
      {!!session.restored_decisions && (
        <div className="callout callout-ok small">
          Restored {session.restored_decisions} saved decision{session.restored_decisions === 1 ? "" : "s"} from your previous work on this conflict.
        </div>
      )}

      <div className="summary-bar">
        <div className="sb-item">
          <div className="sb-num">{session.conflict_count}</div>
          <div className="sb-label">conflicts</div>
        </div>
        <div className={cls("sb-item", session.unresolved_count > 0 ? "sb-warn" : "sb-ok")}>
          <div className="sb-num">{session.unresolved_count}</div>
          <div className="sb-label">unresolved</div>
        </div>
        <div className="sb-item">
          <div className="sb-num">{session.notes.length}</div>
          <div className="sb-label">auto-merged</div>
        </div>
        <div className="sb-cats">
          {Object.entries(session.categories).map(([k, v]) => (
            <CatBadge key={k} cat={k} count={v} />
          ))}
        </div>
        <div className="sb-progress">
          <div className="progress">
            <div className="progress-fill" style={{ width: `${resolvedPct}%` }} />
          </div>
          <span className="small muted">{resolvedPct}% resolved</span>
        </div>
      </div>

      {session.whole_file_choice && (
        <div className="callout callout-info">
          Using the <strong>whole file from {session.whole_file_choice}</strong>; individual decisions are ignored.{" "}
          <button className="btn-sm" disabled={busy} onClick={() => void run(() => api.wholeFile(sid, null), () => "Whole-file choice cleared")}>
            Undo
          </button>
        </div>
      )}
      <Warnings items={session.warnings} />

      <div className="merge-toolbar">
        <div className="btn-group">
          <span className="muted small">Resolve all unresolved:</span>
          <button className="btn-sm" disabled={busy || session.unresolved_count === 0} onClick={() => void run(() => api.resolveAll(sid, "ours"), (s) => `${s.changed ?? 0} conflict(s) → ours`)}>
            Ours
          </button>
          <button className="btn-sm" disabled={busy || session.unresolved_count === 0} onClick={() => void run(() => api.resolveAll(sid, "theirs"), (s) => `${s.changed ?? 0} conflict(s) → theirs`)}>
            Theirs
          </button>
        </div>
        <div className="btn-group">
          <span className="muted small">Use whole file:</span>
          <button
            className="btn-sm"
            disabled={busy || session.whole_file_choice === "ours"}
            onClick={() => void run(() => api.wholeFile(sid, "ours"), () => "Using whole file: ours")}
          >
            Ours
          </button>
          <button
            className="btn-sm"
            disabled={busy || session.whole_file_choice === "theirs"}
            onClick={() => void run(() => api.wholeFile(sid, "theirs"), () => "Using whole file: theirs")}
          >
            Theirs
          </button>
        </div>
        <button className="btn-sm" disabled={busy || !session.can_undo} onClick={() => void run(() => api.undo(sid), () => "Last decision undone")} title="Undo the last decision (a whole category or 'resolve all' counts as one)">
          ↶ Undo
        </button>
        <label className="check small">
          <input type="checkbox" checked={onlyUnresolved} onChange={(e) => setOnlyUnresolved(e.target.checked)} /> only unresolved
        </label>
      </div>

      {session.conflict_count === 0 && <div className="callout callout-ok">No conflicts — every change merged automatically. Validate and write the result below.</div>}

      {groups.map(([cat, items]) => (
        <ConflictGroup key={cat} sid={sid} cat={cat} items={items} busy={busy} run={run} total={session.categories[cat] ?? items.length} labels={session.labels} />
      ))}

      <Card
        title={
          <span className="clickable" onClick={() => setShowResult((v) => !v)}>
            {showResult ? "▾" : "▸"} Preview merged result <span className="muted">(updates with every decision)</span>
          </span>
        }
      >
        {showResult && session.format === "excel" && (
          <div className="seg result-mode" role="tablist">
            <button role="tab" aria-selected={resultMode === "grid"} className={cls("btn-sm", resultMode === "grid" && "btn-primary")} onClick={() => setResultMode("grid")}>
              Merged sheets
            </button>
            <button role="tab" aria-selected={resultMode === "changes"} className={cls("btn-sm", resultMode === "changes" && "btn-primary")} onClick={() => setResultMode("changes")}>
              Changes vs. ours / theirs
            </button>
          </div>
        )}
        {showResult && (session.format === "excel" && resultMode === "grid" ? <ResultPreview session={session} /> : <ResultDiff session={session} />)}
      </Card>

      <Card
        title={
          <span className="clickable" onClick={() => setShowNotes((v) => !v)}>
            {showNotes ? "▾" : "▸"} Automatically merged changes <span className="muted">({session.notes.length})</span>
          </span>
        }
      >
        {showNotes &&
          (session.notes.length === 0 ? (
            <div className="muted">None.</div>
          ) : (
            <ul className="notes">
              {session.notes.map((n, i) => (
                <li key={i}>
                  <span className={`side-badge side-${n.side}`}>{n.side}</span> {n.description}
                </li>
              ))}
            </ul>
          ))}
      </Card>

      <section className="card apply-area">
        <header className="card-head">
          <h2>Finish</h2>
        </header>
        <div className="card-body">
          <ol className="steps">
            <li className={cls(session.complete && "done")}>Resolve every conflict ({session.unresolved_count} left{session.whole_file_choice ? ", overridden by whole-file choice" : ""})</li>
            <li className={cls(validation?.ok && "done")}>Validate the merged output</li>
            <li className={cls(!!session.applied && "done")}>Write the resolved file (backup first), optionally mark resolved</li>
          </ol>
          <div className="actions">
            <button onClick={() => void validate()} disabled={validating || busy}>
              {validating ? "Validating…" : "Validate"}
            </button>
            <button className="btn-primary" disabled={!canWrite || busy} onClick={() => void write()} title={canWrite ? "" : "Requires all conflicts resolved and a passing validation"}>
              Write resolved file…
            </button>
          </div>
          {!session.repo && <div className="muted small">This session is not attached to a repository; download the output instead.</div>}
          {validation && (
            <div className={cls("callout", validation.ok ? "callout-ok" : "callout-error")}>
              <strong>{validation.ok ? "Validation passed" : "Validation failed"}</strong>
              {validation.size !== undefined && <span className="muted"> · {Math.round(validation.size / 1024)} KB</span>}
              {validation.errors.length > 0 && (
                <ul className="error-text">
                  {validation.errors.map((x, i) => (
                    <li key={i}>✗ {x}</li>
                  ))}
                </ul>
              )}
              {validation.warnings.length > 0 && (
                <ul className="warn-text">
                  {validation.warnings.map((x, i) => (
                    <li key={i}>⚠ {x}</li>
                  ))}
                </ul>
              )}
              {validation.checks.length > 0 && (
                <ul className="checks">
                  {validation.checks.map((x, i) => (
                    <li key={i}>✓ {x}</li>
                  ))}
                </ul>
              )}
            </div>
          )}
          {opName && session.repo && (
            <div className="op-actions">
              <button className="btn-primary" disabled={busy || !session.applied?.staged} onClick={() => void finishOperation()} title={session.applied?.staged ? "" : "Write the file and mark it resolved first"}>
                Continue {opName}…
              </button>
              <button className="btn-danger" disabled={busy} onClick={() => void abortOperation()}>
                Abort {opName}…
              </button>
              <span className="muted small">Other conflicted files must be resolved too before continuing.</span>
            </div>
          )}
          {session.applied && (
            <div className="callout callout-ok">
              <strong>Resolved file written</strong> ({Math.round(session.applied.bytes / 1024)} KB).
              <div>
                Backup: {session.applied.backup ? <code>{session.applied.backup}</code> : <span className="muted">none (file did not exist)</span>}
              </div>
              <div>{session.applied.staged ? "Marked as resolved (git add)." : "Not marked as resolved — run git add on the file when you are satisfied with it."}</div>
            </div>
          )}
        </div>
      </section>
    </>
  );
}

// ---------------------------------------------------------------------------

function ConflictGroup({
  sid,
  cat,
  items,
  total,
  busy,
  run,
  labels,
}: {
  sid: string;
  cat: string;
  items: Conflict[];
  total: number;
  busy: boolean;
  run: (fn: () => Promise<MergeSession>, msg?: (s: MergeSession) => string) => Promise<void>;
  labels?: MergeSession["labels"];
}) {
  const [limit, setLimit] = useState(GROUP_PAGE);
  const [open, setOpen] = useState(true);
  const unresolved = items.filter((c) => !c.resolution).length;
  return (
    <section className="card conflict-group">
      <header className="card-head">
        <h2 className="clickable" onClick={() => setOpen((v) => !v)}>
          {open ? "▾" : "▸"} <CatBadge cat={cat} /> <span className="muted small">{total} conflict{total === 1 ? "" : "s"}, {unresolved} shown unresolved</span>
        </h2>
        <div className="card-actions">
          <span className="muted small">All in category:</span>
          <button className="btn-sm" disabled={busy} onClick={() => void run(() => api.resolveCategory(sid, cat, "ours"), (s) => `${s.changed ?? 0} → ours`)}>
            Ours
          </button>
          <button className="btn-sm" disabled={busy} onClick={() => void run(() => api.resolveCategory(sid, cat, "theirs"), (s) => `${s.changed ?? 0} → theirs`)}>
            Theirs
          </button>
        </div>
      </header>
      {open && (
        <div className="card-body">
          {items.slice(0, limit).map((c) => (
            <ConflictCard key={c.id} sid={sid} c={c} busy={busy} run={run} labels={labels} />
          ))}
          {items.length > limit && (
            <button className="btn-sm" onClick={() => setLimit((l) => l + GROUP_PAGE)}>
              Show {Math.min(GROUP_PAGE, items.length - limit)} more ({items.length - limit} hidden)
            </button>
          )}
        </div>
      )}
    </section>
  );
}

function isObj(v: Json): v is { [k: string]: Json } {
  return v !== null && typeof v === "object" && !Array.isArray(v);
}

function ConflictCard({
  sid,
  c,
  busy,
  run,
  labels,
}: {
  sid: string;
  c: Conflict;
  busy: boolean;
  run: (fn: () => Promise<MergeSession>, msg?: (s: MergeSession) => string) => Promise<void>;
  labels?: MergeSession["labels"];
}) {
  const [manual, setManual] = useState<string | null>(null);
  const [showGrid, setShowGrid] = useState(false);
  const isCell = !!c.sheet && !!c.ref && isCellRef(c.ref) && CELL_CATEGORIES.has(c.category);

  // property rows: union of keys when values are objects
  const rows: { key: string; base: Json; ours: Json; theirs: Json }[] = [];
  if (isObj(c.base) || isObj(c.ours) || isObj(c.theirs)) {
    const keys = new Set<string>();
    for (const v of [c.base, c.ours, c.theirs]) if (isObj(v)) Object.keys(v).forEach((k) => keys.add(k));
    for (const k of keys) {
      const g = (v: Json): Json => (isObj(v) ? v[k] ?? null : null);
      rows.push({ key: k, base: g(c.base), ours: g(c.ours), theirs: g(c.theirs) });
    }
  } else {
    rows.push({ key: c.category === "formula" ? "content" : "value", base: c.base, ours: c.ours, theirs: c.theirs });
  }

  const choose = (opt: string, value?: string) =>
    run(() => api.resolve(sid, c.id, opt, value), () => `${c.sheet ? c.sheet + "!" : ""}${c.ref ?? c.id} → ${opt}`);

  const same = (a: Json, b: Json) => JSON.stringify(a) === JSON.stringify(b);

  return (
    <div className={cls("conflict", c.resolution ? "resolved" : "unresolved")}>
      <div className="conflict-head">
        <span className="mono conflict-loc">
          {c.sheet && <span>{c.sheet}</span>}
          {c.sheet && c.ref && "!"}
          {c.ref && <strong>{c.ref}</strong>}
        </span>
        <span className="conflict-desc">{c.description}</span>
        {c.resolution ? (
          <span className={`res-badge res-${c.resolution}`}>
            ✓ {c.resolution}
            {c.resolution === "manual" && c.manual_value !== null && <span className="mono">: {c.manual_value}</span>}
          </span>
        ) : (
          <span className="res-badge res-none">unresolved</span>
        )}
      </div>
      <div className="table-wrap">
        <table className="table conflict-table">
          <thead>
            <tr>
              <th>Property</th>
              <th>Base</th>
              <th title={labels?.ours}>Ours</th>
              <th title={labels?.theirs}>Theirs</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.key}>
                <td className="mono">{r.key}</td>
                <td className={cls(c.resolution === "base" && "chosen")}>
                  <ValueView value={r.base} />
                </td>
                <td className={cls(!same(r.ours, r.base) && "side-changed", c.resolution === "ours" && "chosen")}>
                  <ValueView value={r.ours} />
                </td>
                <td className={cls(!same(r.theirs, r.base) && "side-changed", c.resolution === "theirs" && "chosen")}>
                  <ValueView value={r.theirs} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="conflict-actions">
        {c.options.map((o) =>
          o === "manual" ? (
            <button key={o} className={cls("btn-sm", c.resolution === o && "btn-chosen")} disabled={busy} onClick={() => setManual(manual === null ? c.manual_value ?? (typeof c.ours === "string" || typeof c.ours === "number" ? String(c.ours) : "") : null)}>
              Manual…
            </button>
          ) : (
            <button key={o} className={cls("btn-sm", c.resolution === o && "btn-chosen")} disabled={busy} onClick={() => void choose(o)}>
              {OPTION_LABELS[o] ?? `Use ${o}`}
            </button>
          ),
        )}
        {c.resolution && (
          <button className="btn-sm btn-ghost" disabled={busy} onClick={() => void run(() => api.unresolve(sid, c.id), () => "Decision cleared")} title="Clear this decision">
            Clear
          </button>
        )}
        {isCell && (
          <button className="btn-sm btn-ghost" onClick={() => setShowGrid((v) => !v)}>
            {showGrid ? "Hide cells" : "Show cells"}
          </button>
        )}
      </div>
      {manual !== null && (
        <form
          className="manual-form"
          onSubmit={(e) => {
            e.preventDefault();
            void choose("manual", manual).then(() => setManual(null));
          }}
        >
          <input className="mono grow" autoFocus value={manual} onChange={(e) => setManual(e.target.value)} placeholder='Value, or a formula starting with "="' aria-label="Manual value" />
          <button type="submit" className="btn-sm btn-primary" disabled={busy}>
            Apply
          </button>
          <button type="button" className="btn-sm" onClick={() => setManual(null)}>
            Cancel
          </button>
          <span className="muted small">{manual.startsWith("=") ? "formula" : "value"}</span>
        </form>
      )}
      {showGrid && c.sheet && c.ref && <ThreeWayGrid sid={sid} sheet={c.sheet} cellRef={c.ref} />}
    </div>
  );
}

// ---------------------------------------------------------------------------

const RADIUS = 3;

function ThreeWayGrid({ sid, sheet, cellRef }: { sid: string; sheet: string; cellRef: string }) {
  const [data, setData] = useState<Record<string, SheetCells | null>>({});
  const [err, setErr] = useState<string | null>(null);
  const [formulas, setFormulas] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setErr(null);
    Promise.all(
      (["base", "ours", "theirs"] as const).map((side) =>
        api.sessionSheet(sid, sheet, side, cellRef, RADIUS).then(
          (r) => [side, r] as const,
          (e) => {
            if (side === "base") return [side, null] as const;
            throw e;
          },
        ),
      ),
    ).then(
      (res) => !cancelled && setData(Object.fromEntries(res)),
      (e) => !cancelled && setErr(errMsg(e)),
    );
    return () => {
      cancelled = true;
    };
  }, [sid, sheet, cellRef]);

  const p = parseRef(cellRef);
  if (err) return <div className="callout callout-error small">{err}</div>;
  if (!p) return null;
  const [r0, c0] = p;
  const rs: number[] = [];
  const cs: number[] = [];
  for (let r = Math.max(1, r0 - RADIUS); r <= r0 + RADIUS; r++) rs.push(r);
  for (let c = Math.max(1, c0 - RADIUS); c <= c0 + RADIUS; c++) cs.push(c);

  return (
    <div className="threeway">
      <label className="check small">
        <input type="checkbox" checked={formulas} onChange={(e) => setFormulas(e.target.checked)} /> show formulas
      </label>
      <div className="threeway-grids">
        {(["base", "ours", "theirs"] as const).map((side) => {
          const d = data[side];
          return (
            <div key={side} className="mini">
              <div className="mini-title">
                {side}
                {d && d.name !== sheet && <span className="muted small"> ({d.name})</span>}
              </div>
              {d === undefined ? (
                <div className="muted small">Loading…</div>
              ) : d === null || !d.exists ? (
                <div className="muted small">Sheet not present</div>
              ) : (
                <table className="mini-grid">
                  <thead>
                    <tr>
                      <th></th>
                      {cs.map((c) => (
                        <th key={c} className={cls(c === c0 && "hdr-sel")}>
                          {colLetter(c)}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {rs.map((r) => (
                      <tr key={r}>
                        <th className={cls(r === r0 && "hdr-sel")}>{r}</th>
                        {cs.map((c) => {
                          const cell = d.cells[a1(r, c)];
                          const t = cellText(cell, formulas);
                          return (
                            <td key={c} className={cls(r === r0 && c === c0 && "target")} title={cell?.f ?? t}>
                              {t}
                            </td>
                          );
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
