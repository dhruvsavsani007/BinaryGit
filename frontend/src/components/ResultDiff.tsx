import { useEffect, useState } from "react";
import { api } from "../api";
import { useApp } from "../store";
import type { FileDiff, MergeSession } from "../types";
import { cls } from "../util";
import { DiffBody } from "../views/DiffViewer";

type Against = "ours" | "theirs" | "base";
type ResultDiffData = FileDiff & { unresolved: number; against: string; size: number };

/**
 * The merged file as it will be written (current decisions; unresolved
 * conflicts keep ours for now), shown as a diff against ours, theirs or base
 * with the format's own viewer - documents, grids, images, data files.
 */
export function ResultDiff({ session }: { session: MergeSession }) {
  const { error } = useApp();
  const [against, setAgainst] = useState<Against>("ours");
  const [data, setData] = useState<ResultDiffData | null>(null);
  const [loading, setLoading] = useState(false);

  // reload whenever decisions change (the session object is replaced after each one)
  useEffect(() => {
    let alive = true;
    setLoading(true);
    api.resultDiff(session.id, against).then(
      (d) => {
        if (alive) setData(d);
      },
      (e) => error(e, "Merged result"),
    ).finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [session, against, error]);

  const options: Against[] = session.has_base ? ["ours", "theirs", "base"] : ["ours", "theirs"];
  return (
    <div className="result-diff">
      <div className="toolbar">
        <span className="muted small">Changes in the merged result compared with</span>
        <div className="seg" role="tablist">
          {options.map((o) => (
            <button key={o} role="tab" aria-selected={against === o} className={cls("btn-sm", against === o && "btn-primary")} onClick={() => setAgainst(o)}>
              {session.labels?.[o] ?? o}
            </button>
          ))}
        </div>
        {loading && <span className="muted small">updating…</span>}
      </div>
      {data && data.unresolved > 0 && (
        <div className="callout callout-warn small">
          {data.unresolved} unresolved conflict{data.unresolved === 1 ? "" : "s"}: the result keeps ours there for now.
        </div>
      )}
      {data && data.identical && <div className="callout callout-info small">The merged result is identical to {session.labels?.[against] ?? against}.</div>}
      {data && !data.identical && <DiffBody key={`${against}:${data.size}:${data.changes.length}`} data={data} req={null} uploadName={null} />}
    </div>
  );
}
