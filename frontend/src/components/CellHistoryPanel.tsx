import { useEffect, useState } from "react";
import { api, errMsg } from "../api";
import type { CellHistory, CellState } from "../types";
import { cls, fmtDate } from "../util";

function show(c: CellState | undefined): string {
  if (!c) return "";
  if (c.formula) return c.formula;
  if (c.value === null || c.value === undefined || c.value === "") return "(empty)";
  return typeof c.value === "string" ? c.value : JSON.stringify(c.value);
}

const KIND_LABEL: Record<string, string> = {
  changed: "changed",
  created: "created",
  cleared: "cleared",
  moved: "moved",
  present: "earliest looked at",
  empty: "empty",
};

/** Timeline of one cell across commits (follows inserted rows, sheet and file renames). */
export function CellHistoryPanel({
  repo,
  path,
  sheet,
  cellRef,
  start,
}: {
  repo: string | null | undefined;
  path: string;
  sheet: string;
  cellRef: string;
  start: string;
}) {
  const [data, setData] = useState<CellHistory | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [limit, setLimit] = useState(25);

  useEffect(() => {
    let live = true;
    setData(null);
    setErr(null);
    api.cellHistory(repo, path, sheet, cellRef, start, limit).then(
      (h) => live && setData(h),
      (e) => live && setErr(errMsg(e)),
    );
    return () => {
      live = false;
    };
  }, [repo, path, sheet, cellRef, start, limit]);

  if (err) return <div className="callout callout-error small">{err}</div>;
  if (!data) return <div className="muted small">Reading history of {sheet}!{cellRef}…</div>;
  return (
    <div className="cell-history">
      <ol className="ch-list">
        {data.entries.map((e, i) => (
          <li key={i} className={cls("ch-item", `ch-${e.kind}`)}>
            <div className="ch-head">
              <span className={cls("ch-kind", `ch-kind-${e.kind}`)}>{KIND_LABEL[e.kind] ?? e.kind}</span>
              <span className="mono small">
                {e.sheet}!{e.ref}
              </span>
              <span className="muted small ch-when">
                {e.commit ? `${e.commit.short} · ${fmtDate(e.commit.date)} · ${e.commit.author}` : e.version}
              </span>
            </div>
            {e.commit && <div className="small ch-subject">{e.commit.subject}</div>}
            <div className="ch-value">
              {e.before && e.kind !== "moved" && (
                <>
                  <span className="mono delta-old">{show(e.before)}</span> →{" "}
                </>
              )}
              <span className={cls("mono", e.before && "delta-new")}>{show(e)}</span>
            </div>
            {(e.moved_from || e.note) && (
              <div className="muted small">
                {e.moved_from && <>was at {e.moved_from}. </>}
                {e.note}
              </div>
            )}
          </li>
        ))}
      </ol>
      {!data.complete && (
        <button className="btn-sm" onClick={() => setLimit((l) => l + 50)}>
          Look further back
        </button>
      )}
    </div>
  );
}
