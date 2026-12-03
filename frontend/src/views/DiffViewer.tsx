import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, downloadBlob, errMsg, loadDiff, type DiffParams, type JobProgress } from "../api";
import { useApp } from "../store";
import { CATEGORIES, type Category, type Change, type DocSection, type FileDiff, type ViewCell, type ViewSheet } from "../types";
import { a1, CATEGORY_PRIORITY, cellText, cls, colNumber, isCellRef, parseRef, revLabel, scalarText, shortJson } from "../util";
import { Grid, type GridHandle, type GridRange } from "../components/Grid";
import { VirtualList } from "../components/VirtualList";
import { DocView } from "../components/DocView";
import { CellHistoryPanel } from "../components/CellHistoryPanel";
import { ImageView, type ImageViewData } from "../components/ImageView";
import { CatBadge, Empty, ProgressBar, ValueView, Warnings } from "../components/common";

interface Loc {
  sheet: number;
  r: number;
  c: number;
}

interface SheetIndex {
  rowOld: Map<number, number>;
  rowNew: Map<number, number>;
  colOld: Map<number, number>;
  colNew: Map<number, number>;
}

const WORKBOOK_SCOPES = new Set(["workbook", "part", "file"]);

function buildIndex(s: ViewSheet): SheetIndex {
  const idx: SheetIndex = { rowOld: new Map(), rowNew: new Map(), colOld: new Map(), colNew: new Map() };
  s.rows.forEach(([o, n], i) => {
    if (o !== null) idx.rowOld.set(o, i);
    if (n !== null) idx.rowNew.set(n, i);
  });
  s.cols.forEach(([o, n], i) => {
    if (o !== null) idx.colOld.set(o, i);
    if (n !== null) idx.colNew.set(n, i);
  });
  return idx;
}

/** Locate a change on the aligned display grid of its sheet. */
function locate(ch: Change, sheets: ViewSheet[], indexes: SheetIndex[], sheetByName: Map<string, number>): Loc | null {
  if (WORKBOOK_SCOPES.has(ch.scope) || ch.sheet === null) return null;
  const si = sheetByName.get(ch.sheet);
  if (si === undefined) return null;
  const s = sheets[si];
  const ix = indexes[si];
  const useOld = s.status === "deleted";
  const rowMap = useOld ? ix.rowOld : ix.rowNew;
  const colMap = useOld ? ix.colOld : ix.colNew;
  if (ch.scope === "row" && ch.ref) {
    const n = parseInt(ch.ref, 10);
    const r = (ch.kind === "row_deleted" ? ix.rowOld : rowMap).get(n);
    return r === undefined ? null : { sheet: si, r, c: 0 };
  }
  if (ch.scope === "column" && ch.ref) {
    const n = colNumber(ch.ref);
    const c = (ch.kind === "column_deleted" ? ix.colOld : colMap).get(n);
    return c === undefined ? null : { sheet: si, r: 0, c };
  }
  if (ch.ref) {
    const first = ch.ref.split(":")[0].split(" ")[0];
    const p = parseRef(first);
    if (p) {
      let r = rowMap.get(p[0]);
      let c = colMap.get(p[1]);
      if ((r === undefined || c === undefined) && typeof ch.detail.old_ref === "string") {
        const q = parseRef(ch.detail.old_ref);
        if (q) {
          r = r ?? ix.rowOld.get(q[0]);
          c = c ?? ix.colOld.get(q[1]);
        }
      }
      if (r === undefined || c === undefined) {
        r = r ?? ix.rowOld.get(p[0]);
        c = c ?? ix.colOld.get(p[1]);
      }
      if (r !== undefined && c !== undefined) return { sheet: si, r, c };
    }
  }
  return { sheet: si, r: -1, c: -1 };
}

/** Locate a change in a document view (section + aligned row). */
function docLocate(ch: Change, secByName: Map<string, number>): Loc | null {
  const name = typeof ch.detail.section === "string" ? ch.detail.section : ch.sheet;
  const si = name ? secByName.get(name) : undefined;
  if (si === undefined) return null;
  return { sheet: si, r: typeof ch.detail.row === "number" ? ch.detail.row : -1, c: 0 };
}

const RANGE_KINDS = new Set(["conditional_format", "data_validation", "table", "hyperlink", "autofilter", "merged_cells"]);

type SortKey = "id" | "sheet" | "ref" | "category";

function refSortKey(ref: string | null): [number, number, string] {
  const p = parseRef(ref);
  if (p) return [p[0], p[1], ""];
  return [Number.MAX_SAFE_INTEGER, 0, ref ?? ""];
}

function csvEscape(v: unknown): string {
  const s = v === null || v === undefined ? "" : typeof v === "string" ? v : JSON.stringify(v);
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

function exportClientSide(data: FileDiff, name: string, format: "json" | "csv" | "md") {
  const stem = name.replace(/\.[^.]+$/, "");
  if (format === "json") {
    downloadBlob(`${stem}-diff.json`, JSON.stringify(data, null, 2), "application/json");
  } else if (format === "csv") {
    const lines = ["id,category,kind,scope,sheet,ref,old,new,description"];
    for (const c of data.changes)
      lines.push([c.id, c.category, c.kind, c.scope, c.sheet, c.ref, c.old, c.new, c.description].map(csvEscape).join(","));
    downloadBlob(`${stem}-diff.csv`, lines.join("\r\n"), "text/csv");
  } else {
    const out = [`# Diff report: ${data.path}`, "", `Comparing **${data.old_label}** → **${data.new_label}**`, "", `Total changes: ${data.summary.total}`, ""];
    for (const [k, v] of Object.entries(data.summary.by_category)) if (v) out.push(`- ${k}: ${v}`);
    out.push("", "| # | Category | Sheet | Ref | Description |", "|---|---|---|---|---|");
    for (const c of data.changes)
      out.push(`| ${c.id} | ${c.category} | ${c.sheet ?? ""} | ${c.ref ?? ""} | ${c.description.replace(/\|/g, "\\|")} |`);
    if (data.warnings.length) out.push("", "## Warnings", ...data.warnings.map((w) => `- ${w}`));
    downloadBlob(`${stem}-diff.md`, out.join("\n"), "text/markdown");
  }
}

export function DiffViewer() {
  const { params, repo, uploadedDiff, showUploadedDiff, navigate, error } = useApp();

  const isUpload = params.get("upload") === "1";
  // a comparison prepared by `binarygit difftool`
  const preset = params.get("preset");
  useEffect(() => {
    if (!preset) return;
    api
      .diffPreset(preset)
      .then((r) => showUploadedDiff(r.name, r.diff))
      .catch((e) => error(e, "Cannot load the comparison"));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [preset]);
  const reqParams: DiffParams | null = useMemo(() => {
    const path = params.get("path");
    if (isUpload || !path) return null;
    return { repo, path, old: params.get("old") ?? "HEAD", new: params.get("new") ?? "WORKTREE", old_path: params.get("old_path") };
  }, [params, repo, isUpload]);
  const reqKey = reqParams ? JSON.stringify(reqParams) : isUpload ? "upload" : "";

  const [data, setData] = useState<FileDiff | null>(null);
  const [progress, setProgress] = useState<JobProgress | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const loadSeq = useRef(0);

  const load = useCallback(async () => {
    if (!reqParams) return;
    const seq = ++loadSeq.current;
    setProgress({ stage: "connecting", percent: 2 });
    setLoadError(null);
    setData(null);
    try {
      const d = await loadDiff(reqParams, (p) => seq === loadSeq.current && setProgress(p));
      if (seq !== loadSeq.current) return;
      setData(d);
    } catch (e) {
      if (seq !== loadSeq.current) return;
      setLoadError(errMsg(e));
      error(e, "Diff failed");
    } finally {
      if (seq === loadSeq.current) setProgress(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reqKey]);

  useEffect(() => {
    if (isUpload) {
      loadSeq.current++;
      setProgress(null);
      setLoadError(null);
      setData(uploadedDiff?.data ?? null);
    } else if (reqParams && reqParams.repo) {
      void load();
    } else {
      setData(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reqKey, uploadedDiff, repo]);

  if (preset && !isUpload) {
    return (
      <div className="page">
        <h1>Diff Viewer</h1>
        <Empty>Loading the comparison…</Empty>
      </div>
    );
  }
  if (!reqParams && !isUpload) {
    return (
      <div className="page">
        <h1>Diff Viewer</h1>
        <Empty>
          Nothing selected. Pick a changed file in <button className="link" onClick={() => navigate("changes")}>Changes</button>, a commit in{" "}
          <button className="link" onClick={() => navigate("history")}>History</button>, or compare two local files from the{" "}
          <button className="link" onClick={() => navigate("dashboard")}>Dashboard</button>.
        </Empty>
      </div>
    );
  }
  if (isUpload && !uploadedDiff) {
    return (
      <div className="page">
        <h1>Diff Viewer</h1>
        <Empty>
          The uploaded comparison is no longer in memory. <button className="link" onClick={() => navigate("dashboard")}>Upload the files again</button>.
        </Empty>
      </div>
    );
  }
  if (reqParams && !reqParams.repo) {
    return (
      <div className="page">
        <h1>Diff Viewer</h1>
        <Empty>Open a repository first.</Empty>
      </div>
    );
  }

  return (
    <div className="page diff-page">
      {progress && (
        <div className="diff-loading">
          <h2>Comparing {reqParams?.path}</h2>
          <ProgressBar percent={progress.percent} label={progress.stage} />
        </div>
      )}
      {loadError && !progress && (
        <div className="callout callout-error">
          <strong>Could not compute the diff.</strong> {loadError}{" "}
          <button className="btn-sm" onClick={() => void load()}>
            Retry
          </button>
        </div>
      )}
      {data && <DiffBody key={reqKey} data={data} req={reqParams} uploadName={isUpload ? uploadedDiff?.name ?? data.path : null} />}
    </div>
  );
}

export function DiffBody({ data, req, uploadName }: { data: FileDiff; req: DiffParams | null; uploadName: string | null }) {
  const sheets = useMemo(() => (data.view.kind === "grid" && Array.isArray(data.view.sheets) ? data.view.sheets : []), [data]);
  const indexes = useMemo(() => sheets.map(buildIndex), [sheets]);
  const isDoc = data.view.kind === "document";
  const sections = useMemo<DocSection[]>(() => (isDoc && Array.isArray(data.view.sections) ? data.view.sections : []), [data, isDoc]);
  const secByName = useMemo(() => new Map(sections.map((s, i) => [s.name, i] as [string, number])), [sections]);
  const sheetByName = useMemo(() => {
    const m = new Map<string, number>();
    sheets.forEach((s, i) => {
      m.set(s.name, i);
      if (s.old_name && !m.has(s.old_name)) m.set(s.old_name, i);
      if (s.new_name && !m.has(s.new_name)) m.set(s.new_name, i);
    });
    // exact names win
    sheets.forEach((s, i) => m.set(s.name, i));
    return m;
  }, [sheets]);
  const locs = useMemo(() => {
    const m = new Map<number, Loc | null>();
    for (const ch of data.changes) m.set(ch.id, isDoc ? docLocate(ch, secByName) : locate(ch, sheets, indexes, sheetByName));
    return m;
  }, [data, sheets, indexes, sheetByName, isDoc, secByName]);

  // tabs: worksheets / tables, or document sections (slides, headers ...)
  const tabs = useMemo(
    () =>
      isDoc
        ? sections.map((s) => ({ name: s.name, status: s.status, change_count: s.change_count, old_name: null as string | null, new_name: null as string | null, title: s.title }))
        : sheets.map((s) => ({ ...s, title: undefined as string | undefined })),
    [isDoc, sections, sheets],
  );
  const firstChanged = Math.max(0, tabs.findIndex((s) => s.change_count > 0));
  const [sheetIdx, setSheetIdx] = useState(firstChanged);
  const [cats, setCats] = useState<Set<Category>>(() => new Set(CATEGORIES));
  const [search, setSearch] = useState("");
  const [showFormulas, setShowFormulas] = useState(false);
  const [selected, setSelected] = useState<{ r: number; c: number } | null>(null);
  const [selectedChange, setSelectedChange] = useState<number | null>(null);
  const [flash, setFlash] = useState(0);
  const [reveal, setReveal] = useState<{ r: number; c: number; n: number } | null>(null);
  const [sort, setSort] = useState<{ key: SortKey; asc: boolean }>({ key: "id", asc: true });
  const [sheetOnly, setSheetOnly] = useState(false);
  const [showWorkbook, setShowWorkbook] = useState(true);
  const findPos = useRef(0);

  const oldGrid = useRef<GridHandle>(null);
  const newGrid = useRef<GridHandle>(null);

  const sheet: ViewSheet | undefined = sheets[sheetIdx];

  // highlights for the current sheet
  const { hlOld, hlNew, cellChanges } = useMemo(() => {
    const hlOld = new Map<string, string>();
    const hlNew = new Map<string, string>();
    const cellChanges = new Map<string, Change[]>();
    const put = (m: Map<string, string>, k: string, cat: string) => {
      const prev = m.get(k);
      if (!prev || (CATEGORY_PRIORITY[cat] ?? 0) > (CATEGORY_PRIORITY[prev] ?? 0)) m.set(k, cat);
    };
    for (const ch of data.changes) {
      const l = locs.get(ch.id);
      if (!l || l.sheet !== sheetIdx || l.r < 0) continue;
      if (ch.scope !== "cell") continue;
      const k = `${l.r}:${l.c}`;
      const list = cellChanges.get(k);
      if (list) list.push(ch);
      else cellChanges.set(k, [ch]);
      if (!cats.has(ch.category)) continue;
      if (ch.category !== "added") put(hlOld, k, ch.category);
      if (ch.category !== "deleted") put(hlNew, k, ch.category);
    }
    return { hlOld, hlNew, cellChanges };
  }, [data, locs, sheetIdx, cats]);

  // range-level changes outlined on the grids (conditional formats, validations, tables ...)
  const { rangesOld, rangesNew } = useMemo(() => {
    const rangesOld: GridRange[] = [];
    const rangesNew: GridRange[] = [];
    if (!sheet) return { rangesOld, rangesNew };
    for (const ch of data.changes) {
      if (ch.scope !== "sheet" || !ch.ref || ch.sheet !== sheet.name || !RANGE_KINDS.has(ch.kind)) continue;
      if (!cats.has(ch.category)) continue;
      const action = String(ch.detail.action ?? "modified");
      const r: GridRange = { ref: ch.ref, cat: ch.category, label: ch.description };
      if (action === "removed" || action === "unmerged") rangesOld.push(r);
      else if (action === "added" || action === "merged") rangesNew.push(r);
      else {
        rangesOld.push(r);
        rangesNew.push(r);
      }
    }
    return { rangesOld, rangesNew };
  }, [data, sheet, cats]);

  const catCounts = useMemo(() => {
    const m: Record<string, number> = {};
    for (const ch of data.changes) m[ch.category] = (m[ch.category] ?? 0) + 1;
    return m;
  }, [data]);

  const workbookChanges = useMemo(
    () => (isDoc ? data.changes.filter((c) => !locs.get(c.id)) : data.changes.filter((c) => WORKBOOK_SCOPES.has(c.scope) || c.sheet === null)),
    [data, isDoc, locs],
  );

  // filtered + sorted change list
  const list = useMemo(() => {
    const q = search.trim().toLowerCase();
    let xs = data.changes.filter((c) => cats.has(c.category));
    if (sheetOnly && sheet) xs = xs.filter((c) => locs.get(c.id)?.sheet === sheetIdx);
    if (q) {
      xs = xs.filter((c) => {
        const hay = `${c.sheet ?? ""}!${c.ref ?? ""} ${c.description} ${shortJson(c.old, 400)} ${shortJson(c.new, 400)} ${c.kind}`.toLowerCase();
        return hay.includes(q);
      });
    }
    const dir = sort.asc ? 1 : -1;
    const sorted = [...xs];
    sorted.sort((a, b) => {
      let d = 0;
      if (sort.key === "sheet") d = (a.sheet ?? "").localeCompare(b.sheet ?? "");
      else if (sort.key === "category") d = a.category.localeCompare(b.category);
      else if (sort.key === "ref") {
        d = (a.sheet ?? "").localeCompare(b.sheet ?? "");
        if (!d) {
          const ka = refSortKey(a.ref);
          const kb = refSortKey(b.ref);
          d = ka[0] - kb[0] || ka[1] - kb[1] || ka[2].localeCompare(kb[2]);
        }
      }
      return (d || a.id - b.id) * dir;
    });
    return sorted;
  }, [data, cats, search, sort, sheetOnly, sheet, sheetIdx, locs]);

  const navigable = useMemo(() => list.filter((c) => locs.get(c.id)), [list, locs]);

  // reveal after sheet switches (parent effects run after the grids reset their scroll)
  useEffect(() => {
    if (!reveal) return;
    oldGrid.current?.revealCell(Math.max(0, reveal.r), Math.max(0, reveal.c));
    newGrid.current?.revealCell(Math.max(0, reveal.r), Math.max(0, reveal.c));
  }, [reveal, sheetIdx]);

  const goTo = useCallback((sheetI: number, r: number, c: number) => {
    setSheetIdx(sheetI);
    if (r >= 0 && c >= 0) {
      setSelected({ r, c });
      setFlash((f) => f + 1);
      setReveal((p) => ({ r, c, n: (p?.n ?? 0) + 1 }));
    } else {
      setSelected(null);
    }
  }, []);

  const selectChange = useCallback(
    (ch: Change) => {
      setSelectedChange(ch.id);
      const l = locs.get(ch.id);
      if (l) goTo(l.sheet, l.r, l.c);
    },
    [locs, goTo],
  );

  const step = (dir: 1 | -1) => {
    if (navigable.length === 0) return;
    const cur = navigable.findIndex((c) => c.id === selectedChange);
    let next: number;
    if (cur < 0) next = dir === 1 ? 0 : navigable.length - 1;
    else next = (cur + dir + navigable.length) % navigable.length;
    selectChange(navigable[next]);
  };

  // keyboard shortcuts: n / p (or j / k) for next / previous change
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT")) return;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "n" || e.key === "j" || (e.key === "F8" && !e.shiftKey)) {
        e.preventDefault();
        step(1);
      } else if (e.key === "p" || e.key === "k" || (e.key === "F8" && e.shiftKey)) {
        e.preventDefault();
        step(-1);
      }
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  });

  const onSearchEnter = () => {
    const q = search.trim();
    if (isDoc) {
      const sec = sections[sheetIdx];
      if (!q || !sec) return;
      const needle = q.toLowerCase();
      const hits: number[] = [];
      sec.rows.forEach((r, i) => {
        if (`${r.o ?? ""} ${r.n ?? ""} ${r.tag ?? ""}`.toLowerCase().includes(needle)) hits.push(i);
      });
      if (hits.length === 0) return;
      const h = hits[findPos.current % hits.length];
      findPos.current++;
      goTo(sheetIdx, h, 0);
      return;
    }
    if (!q || !sheet) return;
    const ix = indexes[sheetIdx];
    if (isCellRef(q)) {
      const p = parseRef(q)!;
      const r = ix.rowNew.get(p[0]) ?? ix.rowOld.get(p[0]);
      const c = ix.colNew.get(p[1]) ?? ix.colOld.get(p[1]);
      if (r !== undefined && c !== undefined) {
        goTo(sheetIdx, r, c);
        const hit = cellChanges.get(`${r}:${c}`);
        setSelectedChange(hit?.[0]?.id ?? null);
      }
      return;
    }
    // find cells whose value contains the text (new side first, then old)
    const needle = q.toLowerCase();
    const hits: { r: number; c: number }[] = [];
    const seen = new Set<string>();
    const scan = (cells: Record<string, ViewCell>, rows: Map<number, number>, cols: Map<number, number>) => {
      for (const [ref, cell] of Object.entries(cells)) {
        const txt = `${cellText(cell, false)} ${cell.f ?? ""}`.toLowerCase();
        if (!txt.includes(needle)) continue;
        const p = parseRef(ref);
        if (!p) continue;
        const r = rows.get(p[0]);
        const c = cols.get(p[1]);
        if (r === undefined || c === undefined) continue;
        const k = `${r}:${c}`;
        if (seen.has(k)) continue;
        seen.add(k);
        hits.push({ r, c });
      }
    };
    scan(sheet.new_cells, ix.rowNew, ix.colNew);
    scan(sheet.old_cells, ix.rowOld, ix.colOld);
    if (hits.length === 0) return;
    hits.sort((a, b) => a.r - b.r || a.c - b.c);
    const h = hits[findPos.current % hits.length];
    findPos.current++;
    goTo(sheetIdx, h.r, h.c);
  };

  const onSelectCell = useCallback(
    (r: number, c: number) => {
      setSelected({ r, c });
      const hit = cellChanges.get(`${r}:${c}`);
      setSelectedChange(hit?.[0]?.id ?? null);
    },
    [cellChanges],
  );

  const syncFromOld = useCallback((t: number, l: number) => newGrid.current?.scrollTo(t, l), []);
  const syncFromNew = useCallback((t: number, l: number) => oldGrid.current?.scrollTo(t, l), []);

  const hidden = useMemo(
    () => ({
      oldRows: new Set(sheet?.hidden?.old_rows ?? []),
      newRows: new Set(sheet?.hidden?.new_rows ?? []),
      oldCols: new Set(sheet?.hidden?.old_cols ?? []),
      newCols: new Set(sheet?.hidden?.new_cols ?? []),
    }),
    [sheet],
  );

  const selChange = selectedChange !== null ? data.changes.find((c) => c.id === selectedChange) ?? null : null;
  const selIndexInList = selChange ? list.findIndex((c) => c.id === selChange.id) : -1;
  const navPos = selChange ? navigable.findIndex((c) => c.id === selChange.id) : -1;
  const exportName = uploadName ?? data.path;

  const toggleCat = (c: Category) =>
    setCats((s) => {
      const n = new Set(s);
      if (n.has(c)) n.delete(c);
      else n.add(c);
      return n;
    });

  const sortBy = (key: SortKey) => setSort((s) => ({ key, asc: s.key === key ? !s.asc : true }));
  const arrow = (key: SortKey) => (sort.key === key ? (sort.asc ? " ▲" : " ▼") : "");

  return (
    <>
      <div className="diff-header">
        <div className="diff-title">
          <h1 className="mono">{uploadName ?? data.path}</h1>
          <div className="muted">
            <span className="rev old">{req ? revLabel(req.old ?? "HEAD") : data.old_label}</span>
            {req?.old_path && req.old_path !== req.path && <span className="mono"> ({req.old_path})</span>}
            <span> → </span>
            <span className="rev new">{req ? revLabel(req.new ?? "WORKTREE") : data.new_label}</span>
            <span> · {data.format}</span>
            <span> · {data.summary.total} change{data.summary.total === 1 ? "" : "s"}</span>
          </div>
        </div>
        <div className="diff-export">
          <span className="muted">Export:</span>
          {req
            ? (["html", "csv", "json", "md"] as const).map((f) => (
                <a key={f} className="btn btn-sm" href={api.diffReportUrl(req, f)} download>
                  {f.toUpperCase()}
                </a>
              ))
            : (["json", "csv", "md"] as const).map((f) => (
                <button key={f} className="btn-sm" onClick={() => exportClientSide(data, exportName, f)}>
                  {f.toUpperCase()}
                </button>
              ))}
        </div>
      </div>

      <Warnings items={data.warnings} />
      {data.identical && <div className="callout callout-ok">The two versions are identical (no differences detected).</div>}

      <div className="diff-toolbar">
        <div className="chips" role="group" aria-label="Filter by category">
          {CATEGORIES.map((c) => (
            <label key={c} className={cls("chip", `chip-${c}`, cats.has(c) && "on", !catCounts[c] && "zero")}>
              <input type="checkbox" checked={cats.has(c)} onChange={() => toggleCat(c)} />
              <span className="chip-dot" />
              {c}
              <span className="chip-count">{catCounts[c] ?? 0}</span>
            </label>
          ))}
        </div>
        <div className="diff-tools">
          <input
            className="search"
            type="search"
            placeholder="Search: B12, text… (Enter jumps)"
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
              findPos.current = 0;
            }}
            onKeyDown={(e) => e.key === "Enter" && onSearchEnter()}
          />
          <button onClick={() => step(-1)} disabled={navigable.length === 0} title="Previous change (p)">
            ◀ Prev
          </button>
          <span className="nav-pos muted">
            {navPos >= 0 ? navPos + 1 : "–"}/{navigable.length}
          </span>
          <button onClick={() => step(1)} disabled={navigable.length === 0} title="Next change (n)">
            Next ▶
          </button>
          {!isDoc && (
            <label className="check">
              <input type="checkbox" checked={showFormulas} onChange={(e) => setShowFormulas(e.target.checked)} /> Show formulas
            </label>
          )}
        </div>
      </div>

      {workbookChanges.length > 0 && (
        <section className="card workbook-panel">
          <header className="card-head clickable" onClick={() => setShowWorkbook((v) => !v)}>
            <h2>
              {showWorkbook ? "▾" : "▸"} {EXCEL_FORMATS.has(data.format) ? "Workbook" : "File"}{" "}
              <span className="muted">
                ({workbookChanges.length} {EXCEL_FORMATS.has(data.format) ? "workbook" : "file"}-level change{workbookChanges.length === 1 ? "" : "s"})
              </span>
            </h2>
          </header>
          {showWorkbook && (
            <div className="card-body wb-list">
              {workbookChanges.map((c) => (
                <div key={c.id} className="wb-item">
                  <CatBadge cat={c.category} />
                  <span className="wb-desc">{c.description}</span>
                  {(c.old !== null || c.new !== null) && c.kind !== "part_modified" && (
                    <div className="wb-vals">
                      <div>
                        <span className="muted">old</span> <ValueView value={c.old} />
                      </div>
                      <div>
                        <span className="muted">new</span> <ValueView value={c.new} />
                      </div>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {tabs.length > (isDoc ? 1 : 0) && (
        <div className="sheet-tabs" role="tablist">
          {tabs.map((s, i) => (
            <button
              key={i}
              role="tab"
              aria-selected={i === sheetIdx}
              className={cls("sheet-tab", i === sheetIdx && "active", `st-${s.status}`)}
              onClick={() => {
                setSheetIdx(i);
                setSelected(null);
                setSelectedChange(null);
              }}
              title={s.old_name && s.new_name && s.old_name !== s.new_name ? `${s.old_name} → ${s.new_name}` : s.title ? `${s.name}: ${s.title}` : s.name}
            >
              <span className="sheet-name">{s.name}</span>
              {s.status !== "unchanged" && s.status !== "modified" && <span className={`st-badge st-${s.status}`}>{s.status}</span>}
              {s.change_count > 0 && <span className="sheet-count">{s.change_count}</span>}
            </button>
          ))}
        </div>
      )}

      <div className="diff-main">
        <div className="diff-grids-wrap">
          {sheet ? (
            <>
              {sheet.truncated && (
                <div className="callout callout-warn small">This sheet is large; the grid shows a truncated subset of cells. All changes are still listed.</div>
              )}
              {sheet.kind && sheet.kind !== "worksheet" && sheet.kind !== "table" && (
                <div className="callout small">This is a {sheet.kind}; only its structure is compared.</div>
              )}
              <div className="diff-grids">
                <Grid
                  ref={oldGrid}
                  label={req ? revLabel(req.old ?? "HEAD") : data.old_label}
                  sublabel={sheet.old_name ?? ""}
                  side={0}
                  rows={sheet.rows}
                  cols={sheet.cols}
                  cells={sheet.old_cells}
                  highlights={hlOld}
                  selected={selected}
                  flashKey={flash}
                  showFormulas={showFormulas}
                  hiddenRows={hidden.oldRows}
                  hiddenCols={hidden.oldCols}
                  merged={sheet.merged?.old}
                  ranges={rangesOld}
                  missing={sheet.status === "added" ? "Sheet does not exist in this version" : null}
                  onSelect={onSelectCell}
                  onScrollSync={syncFromOld}
                />
                <Grid
                  ref={newGrid}
                  label={req ? revLabel(req.new ?? "WORKTREE") : data.new_label}
                  sublabel={sheet.new_name ?? ""}
                  side={1}
                  rows={sheet.rows}
                  cols={sheet.cols}
                  cells={sheet.new_cells}
                  highlights={hlNew}
                  selected={selected}
                  flashKey={flash}
                  showFormulas={showFormulas}
                  hiddenRows={hidden.newRows}
                  hiddenCols={hidden.newCols}
                  merged={sheet.merged?.new}
                  ranges={rangesNew}
                  missing={sheet.status === "deleted" ? "Sheet does not exist in this version" : null}
                  onSelect={onSelectCell}
                  onScrollSync={syncFromNew}
                />
              </div>
              <div className="legend">
                <span className="lg lg-range">range change (dashed)</span>
                <span className="lg lg-added">added</span>
                <span className="lg lg-deleted">deleted</span>
                <span className="lg lg-modified">modified</span>
                <span className="lg lg-formula">formula</span>
                <span className="lg lg-format">format</span>
                <span className="lg lg-gutter">inserted / removed row or column</span>
                <span className="muted">Keys: n / p = next / previous change</span>
              </div>
            </>
          ) : isDoc && sections[sheetIdx] ? (
            <DocView
              section={sections[sheetIdx]}
              mode={String(data.view.mode ?? "code")}
              oldLabel={req ? revLabel(req.old ?? "HEAD") : data.old_label}
              newLabel={req ? revLabel(req.new ?? "WORKTREE") : data.new_label}
              selectedRow={selected?.r ?? null}
              revealKey={reveal?.n ?? 0}
              onSelectRow={(i) => {
                setSelected({ r: i, c: 0 });
                const hit = data.changes.find((c) => {
                  const l = locs.get(c.id);
                  return l && l.sheet === sheetIdx && l.r === i;
                });
                setSelectedChange(hit?.id ?? null);
              }}
            />
          ) : data.view.kind === "image" ? (
            <ImageView
              view={data.view as unknown as ImageViewData}
              oldLabel={req ? revLabel(req.old ?? "HEAD") : data.old_label}
              newLabel={req ? revLabel(req.new ?? "WORKTREE") : data.new_label}
            />
          ) : (
            data.view.kind !== "grid" && (
              <Empty>
                No visual view for this format ({String(data.view.plugin ?? data.format)}). See the change list for details.
              </Empty>
            )
          )}
        </div>

        <aside className="diff-side">
          <DetailsPanel
            sheet={sheet}
            selected={isDoc ? null : selected}
            cellChanges={selected && !isDoc ? cellChanges.get(`${selected.r}:${selected.c}`) ?? [] : []}
            change={selChange}
            history={req && EXCEL_FORMATS.has(data.format) && sheet?.kind !== "table" ? { repo: req.repo, path: req.path, start: req.new ?? "WORKTREE" } : null}
          />
          <section className="card change-list">
            <header className="card-head">
              <h2>
                Changes <span className="muted">({list.length})</span>
              </h2>
              <label className="check small">
                <input type="checkbox" checked={sheetOnly} onChange={(e) => setSheetOnly(e.target.checked)} /> this sheet only
              </label>
            </header>
            <div className="cl-head">
              <button className="cl-c-id" onClick={() => sortBy("id")}>#{arrow("id")}</button>
              <button className="cl-c-cat" onClick={() => sortBy("category")}>Cat{arrow("category")}</button>
              <button className="cl-c-ref" onClick={() => sortBy("ref")}>Location{arrow("ref")}</button>
              <button className="cl-c-sheet" onClick={() => sortBy("sheet")}>Sheet{arrow("sheet")}</button>
            </div>
            {list.length === 0 ? (
              <Empty>No changes match.</Empty>
            ) : (
              <VirtualList
                className="cl-body"
                items={list}
                rowHeight={46}
                scrollToIndex={selIndexInList}
                render={(c) => (
                  <button className={cls("cl-row", c.id === selectedChange && "sel", !locs.get(c.id) && "noloc")} onClick={() => selectChange(c)}>
                    <span className="cl-line1">
                      <span className="cl-id muted">{c.id}</span>
                      <span className={`dot dot-${c.category}`} title={c.category} />
                      <span className="mono cl-ref">{c.ref ?? c.scope}</span>
                      <span className="cl-sheet muted">{c.sheet ?? ""}</span>
                    </span>
                    <span className="cl-desc">{c.description}</span>
                  </button>
                )}
              />
            )}
          </section>
        </aside>
      </div>
    </>
  );
}

const EXCEL_FORMATS = new Set(["xlsx", "xlsm", "xltx", "xltm", "excel"]);

function DetailsPanel({
  sheet,
  selected,
  cellChanges,
  change,
  history,
}: {
  sheet: ViewSheet | undefined;
  selected: { r: number; c: number } | null;
  cellChanges: Change[];
  change: Change | null;
  history: { repo?: string | null; path: string; start: string } | null;
}) {
  const [showHistory, setShowHistory] = useState(false);
  let oldRef: string | null = null;
  let newRef: string | null = null;
  let oc: ViewCell | undefined;
  let nc: ViewCell | undefined;
  if (sheet && selected && sheet.rows[selected.r] && sheet.cols[selected.c]) {
    const [ro, rn] = sheet.rows[selected.r];
    const [co, cn] = sheet.cols[selected.c];
    if (ro !== null && co !== null) {
      oldRef = a1(ro, co);
      oc = sheet.old_cells[oldRef];
    }
    if (rn !== null && cn !== null) {
      newRef = a1(rn, cn);
      nc = sheet.new_cells[newRef];
    }
  }
  const changes = cellChanges.length ? cellChanges : change ? [change] : [];
  const histSheet = sheet ? sheet.new_name ?? sheet.old_name ?? sheet.name : null;
  const histRef = newRef ?? null;
  return (
    <section className="card details">
      <header className="card-head">
        <h2>Details</h2>
        {(oldRef || newRef) && (
          <span className="mono muted">
            {oldRef === newRef ? newRef : `${oldRef ?? "—"} → ${newRef ?? "—"}`}
          </span>
        )}
      </header>
      <div className="card-body">
        {!selected && !change && <div className="muted">Select a cell or a change.</div>}
        {selected && (
          <table className="details-table">
            <tbody>
              <tr>
                <th></th>
                <th>Old</th>
                <th>New</th>
              </tr>
              <tr>
                <th>Value</th>
                <td className={cls(scalarText(oc?.v) !== scalarText(nc?.v) && "delta-old")}>{oc ? scalarText(oc.v) || <span className="null">(empty)</span> : <span className="null">—</span>}</td>
                <td className={cls(scalarText(oc?.v) !== scalarText(nc?.v) && "delta-new")}>{nc ? scalarText(nc.v) || <span className="null">(empty)</span> : <span className="null">—</span>}</td>
              </tr>
              <tr>
                <th>Formula</th>
                <td className={cls("mono", oc?.f !== nc?.f && "delta-old")}>{oc?.f ?? <span className="null">—</span>}</td>
                <td className={cls("mono", oc?.f !== nc?.f && "delta-new")}>{nc?.f ?? <span className="null">—</span>}</td>
              </tr>
              <tr>
                <th>Type</th>
                <td>{oc?.t ?? "—"}</td>
                <td>{nc?.t ?? "—"}</td>
              </tr>
              {(oc?.s?.nf || nc?.s?.nf) && (
                <tr>
                  <th>Number format</th>
                  <td className="mono">{oc?.s?.nf ?? "General"}</td>
                  <td className="mono">{nc?.s?.nf ?? "General"}</td>
                </tr>
              )}
            </tbody>
          </table>
        )}
        {history && histSheet && histRef && sheet?.status !== "deleted" && (
          <div className="detail-history">
            <button className="btn-sm" onClick={() => setShowHistory((v) => !v)} title="Every commit that changed this cell">
              {showHistory ? "Hide history" : `History of ${histRef}`}
            </button>
            {showHistory && <CellHistoryPanel repo={history.repo} path={history.path} sheet={histSheet} cellRef={histRef} start={history.start} />}
          </div>
        )}
        {changes.map((ch) => (
          <div key={ch.id} className="detail-change">
            <div className="detail-change-head">
              <CatBadge cat={ch.category} /> <span className="mono small">{ch.kind}</span>
            </div>
            <div className="small">{ch.description}</div>
            {ch.scope !== "cell" && (ch.old !== null || ch.new !== null) && (
              <div className="wb-vals">
                <div>
                  <span className="muted">old</span> <ValueView value={ch.old} />
                </div>
                <div>
                  <span className="muted">new</span> <ValueView value={ch.new} />
                </div>
              </div>
            )}
            {ch.kind === "number_format" && (
              <div className="small mono">
                {String(ch.old)} → {String(ch.new)}
              </div>
            )}
            {typeof ch.detail.old_ref === "string" && <div className="small muted">moved from {ch.detail.old_ref}</div>}
            {"old_value" in ch.detail || "new_value" in ch.detail ? (
              <div className="small muted">
                calculated: {scalarText(ch.detail.old_value ?? null) || "—"} → {scalarText(ch.detail.new_value ?? null) || "—"}
              </div>
            ) : null}
            {Array.isArray(ch.detail.cross_sheet) && <div className="small muted">references sheets: {ch.detail.cross_sheet.join(", ")}</div>}
            {ch.detail.hardcoded === true && <div className="small warn-text">Formula replaced by a hard-coded value</div>}
            {ch.detail.properties && typeof ch.detail.properties === "object" && !Array.isArray(ch.detail.properties) && (
              <table className="props-table">
                <thead>
                  <tr>
                    <th>Property</th>
                    <th>Old</th>
                    <th>New</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(ch.detail.properties as Record<string, unknown>).map(([k, v]) => {
                    const pair = Array.isArray(v) ? v : [null, v];
                    return (
                      <tr key={k}>
                        <td className="mono">{k}</td>
                        <td className="mono delta-old">{pair[0] === null || pair[0] === undefined ? "—" : String(pair[0])}</td>
                        <td className="mono delta-new">{pair[1] === null || pair[1] === undefined ? "—" : String(pair[1])}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>
        ))}
      </div>
    </section>
  );
}
