import { useEffect, useRef } from "react";
import type { DocRow, DocSection } from "../types";
import { cls } from "../util";

/** Side-by-side view of a text-like file (JSON, XML, Word, PowerPoint):
 *  aligned rows, word-level highlights, unchanged runs collapsed by the server. */
export function DocView({
  section,
  mode,
  oldLabel,
  newLabel,
  selectedRow,
  revealKey,
  onSelectRow,
}: {
  section: DocSection;
  mode: string;
  oldLabel: string;
  newLabel: string;
  selectedRow: number | null;
  revealKey: number;
  onSelectRow: (row: number) => void;
}) {
  const rowRefs = useRef<(HTMLTableRowElement | null)[]>([]);

  useEffect(() => {
    if (selectedRow === null) return;
    rowRefs.current[selectedRow]?.scrollIntoView({ block: "center", behavior: "smooth" });
  }, [selectedRow, revealKey]);

  const missingOld = section.status === "added";
  const missingNew = section.status === "deleted";
  const unit = mode === "code" ? "line" : mode === "slides" ? "item" : "paragraph";

  return (
    <div className={cls("docview", `docview-${mode}`)}>
      <table className="doc-table">
        <colgroup>
          <col className="doc-ln" />
          <col className="doc-text" />
          <col className="doc-ln" />
          <col className="doc-text" />
        </colgroup>
        <thead>
          <tr>
            <th />
            <th>
              {oldLabel}
              {missingOld && <span className="muted small"> (not present)</span>}
            </th>
            <th />
            <th>
              {newLabel}
              {missingNew && <span className="muted small"> (not present)</span>}
            </th>
          </tr>
        </thead>
        <tbody>
          {section.rows.length === 0 && (
            <tr>
              <td colSpan={4} className="muted doc-empty">
                No text in this {mode === "slides" ? "slide" : "section"}.
              </td>
            </tr>
          )}
          {section.rows.map((r, i) =>
            r.s === "skip" ? (
              <tr key={i} className="doc-skip" ref={(el) => (rowRefs.current[i] = el)}>
                <td colSpan={4}>
                  ⋯ {r.count} unchanged {unit}
                  {r.count === 1 ? "" : "s"} ⋯
                </td>
              </tr>
            ) : (
              <tr
                key={i}
                ref={(el) => (rowRefs.current[i] = el)}
                className={cls("doc-row", `doc-${r.s}`, r.fmt && "doc-fmt", selectedRow === i && "sel")}
                onClick={() => onSelectRow(i)}
              >
                <td className="doc-ln mono muted">{r.ol ?? ""}</td>
                <td className={cls("doc-cell", r.o === null && "doc-none", r.s === "deleted" && "doc-del", r.s === "modified" && "doc-mod")}>
                  {r.o !== null && <Cell row={r} side="o" />}
                </td>
                <td className="doc-ln mono muted">{r.nl ?? ""}</td>
                <td className={cls("doc-cell", r.n === null && "doc-none", r.s === "added" && "doc-add", r.s === "modified" && "doc-mod")}>
                  {r.n !== null && <Cell row={r} side="n" />}
                </td>
              </tr>
            ),
          )}
        </tbody>
      </table>
    </div>
  );
}

function Cell({ row, side }: { row: DocRow; side: "o" | "n" }) {
  const text = side === "o" ? row.o : row.n;
  const segs = side === "o" ? row.os : row.ns;
  return (
    <>
      {row.tag && <span className="doc-tag">{row.tag}</span>}
      {row.fmt && side === "n" && <span className="doc-tag doc-tag-fmt">formatting</span>}
      <span className="doc-txt">
        {segs
          ? segs.map(([t, changed], k) =>
              changed ? (
                <mark key={k} className={side === "o" ? "seg-del" : "seg-add"}>
                  {t}
                </mark>
              ) : (
                <span key={k}>{t}</span>
              ),
            )
          : text || <span className="muted">(empty)</span>}
      </span>
    </>
  );
}
