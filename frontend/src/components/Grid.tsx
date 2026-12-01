import { forwardRef, useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import type { AxisPair, ViewCell } from "../types";
import { a1, cellText, cls, colLetter, parseRef } from "../util";

export const ROW_H = 22;
export const COL_W = 104;
export const HDR_W = 52;
export const HDR_H = 22;
const OVERSCAN = 4;

export interface GridHandle {
  scrollTo: (top: number, left: number) => void;
  revealCell: (r: number, c: number) => void;
}

export interface GridProps {
  label: string;
  sublabel?: string;
  side: 0 | 1; // index into the aligned [old, new] pairs
  rows: AxisPair[];
  cols: AxisPair[];
  cells: Record<string, ViewCell>;
  /** category per display cell, key `${r}:${c}` */
  highlights: Map<string, string>;
  selected: { r: number; c: number } | null;
  flashKey?: number;
  showFormulas: boolean;
  hiddenRows?: Set<number>;
  hiddenCols?: Set<number>;
  missing?: string | null; // sheet does not exist on this side
  onSelect: (r: number, c: number) => void;
  onScrollSync?: (top: number, left: number) => void;
  /** merged ranges in this side's coordinates (e.g. "A1:C1") */
  merged?: string[];
  /** ranges to outline (conditional formats, validations, tables ...), this side's coordinates */
  ranges?: GridRange[];
  /** extra CSS class per display cell, key `${r}:${c}` (e.g. merge-result origin) */
  cellClass?: Map<string, string>;
}

export interface GridRange {
  ref: string;
  cat: string;
  label: string;
}

interface Box {
  r0: number;
  c0: number;
  r1: number;
  c1: number;
}

const MAX_MERGE_AREA = 20000;

function styleOf(c: ViewCell | undefined): CSSProperties | undefined {
  const s = c?.s;
  if (!s) return undefined;
  const st: CSSProperties = {};
  if (s.b) st.fontWeight = 600;
  if (s.i) st.fontStyle = "italic";
  if (s.u) st.textDecoration = "underline";
  if (s.color && s.color.toUpperCase() !== "#000000") st.color = s.color;
  if (s.bg && s.bg.toUpperCase() !== "#FFFFFF") st.backgroundColor = s.bg;
  if (s.align === "center" || s.align === "centerContinuous") st.textAlign = "center";
  else if (s.align === "right") st.textAlign = "right";
  else if (s.align === "left") st.textAlign = "left";
  return st;
}

export const Grid = forwardRef<GridHandle, GridProps>(function Grid(props, ref) {
  const { rows, cols, cells, side, highlights, selected, showFormulas, onSelect, onScrollSync, merged, ranges, cellClass } = props;
  const bodyRef = useRef<HTMLDivElement>(null);
  const [scroll, setScroll] = useState({ top: 0, left: 0 });
  const [size, setSize] = useState({ w: 600, h: 400 });
  const suppress = useRef(false);

  useLayoutEffect(() => {
    const el = bodyRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setSize({ w: el.clientWidth, h: el.clientHeight }));
    ro.observe(el);
    setSize({ w: el.clientWidth, h: el.clientHeight });
    return () => ro.disconnect();
  }, []);

  const scrollTo = useCallback((top: number, left: number) => {
    const el = bodyRef.current;
    if (!el) return;
    if (Math.abs(el.scrollTop - top) < 1 && Math.abs(el.scrollLeft - left) < 1) return;
    suppress.current = true;
    el.scrollTop = top;
    el.scrollLeft = left;
    setScroll({ top: el.scrollTop, left: el.scrollLeft });
  }, []);

  useImperativeHandle(
    ref,
    () => ({
      scrollTo,
      revealCell: (r: number, c: number) => {
        const el = bodyRef.current;
        if (!el) return;
        const top = Math.max(0, r * ROW_H - el.clientHeight / 2 + ROW_H / 2);
        const left = Math.max(0, c * COL_W - el.clientWidth / 2 + COL_W / 2);
        el.scrollTop = top;
        el.scrollLeft = left;
        setScroll({ top: el.scrollTop, left: el.scrollLeft });
        onScrollSync?.(el.scrollTop, el.scrollLeft);
      },
    }),
    [scrollTo, onScrollSync],
  );

  const onScroll = () => {
    const el = bodyRef.current;
    if (!el) return;
    setScroll({ top: el.scrollTop, left: el.scrollLeft });
    if (suppress.current) {
      suppress.current = false;
      return;
    }
    onScrollSync?.(el.scrollTop, el.scrollLeft);
  };

  // reset scroll when the sheet changes
  useEffect(() => {
    const el = bodyRef.current;
    if (el) {
      el.scrollTop = 0;
      el.scrollLeft = 0;
    }
    setScroll({ top: 0, left: 0 });
  }, [rows, cols]);

  const nRows = Math.max(rows.length, 1);
  const nCols = Math.max(cols.length, 1);
  const totalH = nRows * ROW_H;
  const totalW = nCols * COL_W;
  const r0 = Math.max(0, Math.floor(scroll.top / ROW_H) - OVERSCAN);
  const r1 = Math.min(rows.length, Math.ceil((scroll.top + size.h) / ROW_H) + OVERSCAN);
  const c0 = Math.max(0, Math.floor(scroll.left / COL_W) - OVERSCAN);
  const c1 = Math.min(cols.length, Math.ceil((scroll.left + size.w) / COL_W) + OVERSCAN);

  // display index lookup for this side's row / column numbers
  const { rowIdx, colIdx } = useMemo(() => {
    const rowIdx = new Map<number, number>();
    const colIdx = new Map<number, number>();
    rows.forEach((p, i) => {
      if (p[side] !== null) rowIdx.set(p[side] as number, i);
    });
    cols.forEach((p, i) => {
      if (p[side] !== null) colIdx.set(p[side] as number, i);
    });
    return { rowIdx, colIdx };
  }, [rows, cols, side]);

  const boxOf = useCallback(
    (ref: string): Box | null => {
      const [a, b] = ref.split(":");
      const p = parseRef(a);
      const q = parseRef(b ?? a);
      if (!p || !q) return null;
      // the grid only has rows/columns that hold cells: clamp a range's far
      // edge to the last displayed row/column inside it
      const atMost = (m: Map<number, number>, n: number, lo: number) => {
        for (let v = n; v >= lo && v > n - 500; v--) {
          const i = m.get(v);
          if (i !== undefined) return i;
        }
        return undefined;
      };
      const rLo = Math.min(p[0], q[0]);
      const cLo = Math.min(p[1], q[1]);
      const r0 = rowIdx.get(rLo);
      const c0 = colIdx.get(cLo);
      const r1 = atMost(rowIdx, Math.max(p[0], q[0]), rLo);
      const c1 = atMost(colIdx, Math.max(p[1], q[1]), cLo);
      if (r0 === undefined || r1 === undefined || c0 === undefined || c1 === undefined) return null;
      return { r0, c0, r1, c1 };
    },
    [rowIdx, colIdx],
  );

  // merged ranges: one anchor cell spans the range, the covered cells are not drawn
  const mergeInfo = useMemo(() => {
    const anchors = new Map<string, Box>();
    const covered = new Map<string, string>();
    for (const rng of merged ?? []) {
      const b = boxOf(rng);
      if (!b || (b.r1 - b.r0 + 1) * (b.c1 - b.c0 + 1) > MAX_MERGE_AREA) continue;
      const key = `${b.r0}:${b.c0}`;
      anchors.set(key, b);
      for (let r = b.r0; r <= b.r1; r++) for (let c = b.c0; c <= b.c1; c++) if (r !== b.r0 || c !== b.c0) covered.set(`${r}:${c}`, key);
    }
    return { anchors, covered };
  }, [merged, boxOf]);

  const rangeBoxes = useMemo(() => {
    const out: { box: Box; cat: string; label: string; key: string }[] = [];
    (ranges ?? []).forEach((rg, i) => {
      rg.ref.split(/\s+/).forEach((part, j) => {
        const b = boxOf(part);
        if (b) out.push({ box: b, cat: rg.cat, label: rg.label, key: `${i}-${j}` });
      });
    });
    return out;
  }, [ranges, boxOf]);

  const body: JSX.Element[] = [];
  const rowHdr: JSX.Element[] = [];
  const colHdr: JSX.Element[] = [];
  const neededAnchors = new Set<string>();

  for (let c = c0; c < c1; c++) {
    const ci = cols[c][side];
    const other = cols[c][side === 0 ? 1 : 0];
    colHdr.push(
      <div
        key={c}
        className={cls(
          "g-colhdr",
          ci === null && "gutter",
          ci !== null && other === null && (side === 0 ? "hdr-del" : "hdr-ins"),
          ci !== null && props.hiddenCols?.has(ci) && "hdr-hidden",
          selected?.c === c && "hdr-sel",
        )}
        style={{ left: c * COL_W - scroll.left, width: COL_W }}
      >
        {ci !== null ? colLetter(ci) : ""}
      </div>,
    );
  }

  for (let r = r0; r < r1; r++) {
    const ri = rows[r][side];
    const otherR = rows[r][side === 0 ? 1 : 0];
    const rowState = ri === null ? "gutter" : otherR === null ? (side === 0 ? "row-del" : "row-ins") : "";
    rowHdr.push(
      <div
        key={r}
        className={cls(
          "g-rowhdr",
          ri === null && "gutter",
          rowState === "row-del" && "hdr-del",
          rowState === "row-ins" && "hdr-ins",
          ri !== null && props.hiddenRows?.has(ri) && "hdr-hidden",
          selected?.r === r && "hdr-sel",
        )}
        style={{ top: r * ROW_H - scroll.top, height: ROW_H }}
      >
        {ri ?? ""}
      </div>,
    );
    for (let c = c0; c < c1; c++) {
      const ci = cols[c][side];
      const pos: CSSProperties = { top: r * ROW_H, left: c * COL_W, width: COL_W, height: ROW_H };
      const isSel = selected !== null && selected.r === r && selected.c === c;
      if (ri === null || ci === null) {
        body.push(<div key={`${r}:${c}`} className={cls("g-cell gutter", isSel && "sel")} style={pos} onClick={() => onSelect(r, c)} />);
        continue;
      }
      const key = `${r}:${c}`;
      const anchorKey = mergeInfo.anchors.has(key) ? key : mergeInfo.covered.get(key);
      if (anchorKey) {
        neededAnchors.add(anchorKey);
        continue;
      }
      body.push(renderCell(r, c, pos, rowState));
    }
  }
  // merged ranges are drawn once, spanning their area (even when the anchor is scrolled away)
  for (const key of neededAnchors) {
    const b = mergeInfo.anchors.get(key)!;
    const pos: CSSProperties = {
      top: b.r0 * ROW_H,
      left: b.c0 * COL_W,
      width: (b.c1 - b.c0 + 1) * COL_W,
      height: (b.r1 - b.r0 + 1) * ROW_H,
    };
    body.push(renderCell(b.r0, b.c0, pos, "", true));
  }

  function renderCell(r: number, c: number, pos: CSSProperties, rowState: string, isMerged = false): JSX.Element {
    const ri = rows[r][side] as number;
    const ci = cols[c][side] as number;
    const otherC = cols[c][side === 0 ? 1 : 0];
    const isSel = selected !== null && selected.r === r && selected.c === c;
    const cell = cells[a1(ri, ci)];
    const hl = highlights.get(`${r}:${c}`);
    const colState = otherC === null ? (side === 0 ? "row-del" : "row-ins") : "";
    const text = cellText(cell, showFormulas);
    const st = styleOf(cell);
    return (
      <div
        key={`${r}:${c}`}
        className={cls(
          "g-cell",
          rowState,
          colState,
          isMerged && "merged",
          hl && `hl-${hl}`,
          cellClass?.get(`${r}:${c}`),
          cell && typeof cell.v === "number" && !showFormulas && "num",
          showFormulas && cell?.f && "fx",
          isSel && "sel",
          isSel && props.flashKey !== undefined && `flash-${props.flashKey % 2}`,
        )}
        style={st ? { ...pos, ...st } : pos}
        title={cell ? (cell.f ? `${cell.f}
= ${cellText(cell, false)}` : text) : undefined}
        onClick={() => onSelect(r, c)}
      >
        {text}
      </div>
    );
  }

  return (
    <div className="grid">
      <div className="grid-title">
        <strong>{props.label}</strong>
        {props.sublabel && <span className="muted"> {props.sublabel}</span>}
      </div>
      <div className="grid-frame">
        <div className="g-corner" style={{ width: HDR_W, height: HDR_H }} />
        <div className="g-colhdrs" style={{ left: HDR_W, height: HDR_H }}>
          {colHdr}
        </div>
        <div className="g-rowhdrs" style={{ top: HDR_H, width: HDR_W }}>
          {rowHdr}
        </div>
        <div className="g-body" ref={bodyRef} onScroll={onScroll} style={{ left: HDR_W, top: HDR_H }}>
          <div className="g-sizer" style={{ width: totalW, height: totalH }}>
            {body}
            {rangeBoxes.map(({ box, cat, label, key }) => (
              <div
                key={`rg-${key}`}
                className={cls("g-range", `rg-${cat}`)}
                title={label}
                style={{
                  top: box.r0 * ROW_H,
                  left: box.c0 * COL_W,
                  width: (box.c1 - box.c0 + 1) * COL_W,
                  height: (box.r1 - box.r0 + 1) * ROW_H,
                }}
              />
            ))}
          </div>
          {props.missing && <div className="g-missing">{props.missing}</div>}
          {!props.missing && rows.length === 0 && <div className="g-missing">Empty sheet</div>}
        </div>
      </div>
    </div>
  );
});
