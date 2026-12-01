import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import { useApp } from "../store";
import type { AxisPair, MergeResultSheet, MergeSession } from "../types";
import { parseRef } from "../util";
import { Grid } from "./Grid";

/**
 * The merged workbook as it will be written, using the current decisions
 * (unresolved conflicts show "ours" provisionally).  Cells are coloured by
 * where they came from; conflict cells are outlined.
 */
export function ResultPreview({ session }: { session: MergeSession }) {
  const { error } = useApp();
  const [sheetName, setSheetName] = useState<string | null>(null);
  const [data, setData] = useState<MergeResultSheet | null>(null);
  const [selected, setSelected] = useState<{ r: number; c: number } | null>(null);
  const [showFormulas, setShowFormulas] = useState(false);

  // reload whenever decisions change
  useEffect(() => {
    let alive = true;
    api.result(session.id, sheetName).then(
      (d) => {
        if (alive) setData(d);
      },
      (e) => error(e, "Result preview"),
    );
    return () => {
      alive = false;
    };
  }, [session, sheetName, error]);

  const { rows, cols, cellClass } = useMemo(() => {
    let maxR = 0;
    let maxC = 0;
    for (const ref of Object.keys(data?.cells ?? {})) {
      const p = parseRef(ref);
      if (p) {
        maxR = Math.max(maxR, p[0]);
        maxC = Math.max(maxC, p[1]);
      }
    }
    for (const c of data?.conflicts ?? []) {
      const p = parseRef(c.ref.split(":")[0]);
      if (p) {
        maxR = Math.max(maxR, p[0]);
        maxC = Math.max(maxC, p[1]);
      }
    }
    const rows: AxisPair[] = Array.from({ length: Math.min(maxR + 2, 5000) }, (_, i) => [i + 1, i + 1]);
    const cols: AxisPair[] = Array.from({ length: Math.min(maxC + 1, 300) }, (_, i) => [i + 1, i + 1]);
    const cellClass = new Map<string, string>();
    for (const [ref, cell] of Object.entries(data?.cells ?? {})) {
      const p = parseRef(ref);
      if (!p) continue;
      const cls = cell.o === "t" ? "org-theirs" : cell.o === "m" ? "org-manual" : null;
      if (cls) cellClass.set(`${p[0] - 1}:${p[1] - 1}`, cls);
    }
    for (const c of data?.conflicts ?? []) {
      const [a, b] = c.ref.split(":");
      const p = parseRef(a);
      const q = parseRef(b ?? a);
      if (!p || !q) continue;
      for (let r = p[0]; r <= q[0]; r++)
        for (let col = p[1]; col <= q[1]; col++) cellClass.set(`${r - 1}:${col - 1}`, c.resolved ? "org-resolved" : "org-conflict");
    }
    return { rows, cols, cellClass };
  }, [data]);

  if (!data) return <div className="muted">Loading result…</div>;
  const unresolved = data.conflicts.filter((c) => !c.resolved).length;

  return (
    <div className="result-preview">
      <div className="toolbar">
        <div className="tabs">
          {data.sheets.map((s) => (
            <button
              key={s.name}
              className={s.name === data.name ? "tab active" : "tab"}
              onClick={() => setSheetName(s.name)}
              title={s.removed ? "This sheet will be deleted" : undefined}
            >
              {s.removed ? <s>{s.name}</s> : s.name}
            </button>
          ))}
        </div>
        <label className="check small">
          <input type="checkbox" checked={showFormulas} onChange={(e) => setShowFormulas(e.target.checked)} /> formulas
        </label>
      </div>
      {data.whole_file && <div className="callout callout-info small">Showing the whole {data.whole_file} file (whole-file choice).</div>}
      {data.removed && <div className="callout callout-warn small">This sheet will be deleted in the result.</div>}
      {unresolved > 0 && (
        <div className="callout callout-warn small">
          {unresolved} unresolved conflict{unresolved === 1 ? "" : "s"} on this sheet show ours for now (red outline).
        </div>
      )}
      <div className="result-grid">
        <Grid
          label="Merged result"
          sublabel={data.name ?? ""}
          side={1}
          rows={rows}
          cols={cols}
          cells={data.cells}
          highlights={new Map()}
          cellClass={cellClass}
          merged={data.merged}
          selected={selected}
          showFormulas={showFormulas}
          onSelect={(r, c) => setSelected({ r, c })}
        />
      </div>
      <div className="legend">
        <span className="lg">ours / unchanged</span>
        <span className="lg lg-theirs">from theirs</span>
        <span className="lg lg-manual">manual value</span>
        <span className="lg lg-conflict">unresolved conflict</span>
        <span className="lg lg-resolved">resolved conflict</span>
      </div>
    </div>
  );
}
