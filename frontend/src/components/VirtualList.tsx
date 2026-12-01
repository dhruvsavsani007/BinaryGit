import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";

interface Props<T> {
  items: T[];
  rowHeight: number;
  render: (item: T, index: number) => ReactNode;
  className?: string;
  /** index to keep in view (e.g. the selected item) */
  scrollToIndex?: number | null;
}

/** Fixed-row-height virtual list: only visible rows are mounted. */
export function VirtualList<T>({ items, rowHeight, render, className, scrollToIndex }: Props<T>) {
  const ref = useRef<HTMLDivElement>(null);
  const [top, setTop] = useState(0);
  const [h, setH] = useState(300);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setH(el.clientHeight));
    ro.observe(el);
    setH(el.clientHeight);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    const el = ref.current;
    if (!el || scrollToIndex === null || scrollToIndex === undefined || scrollToIndex < 0) return;
    const y = scrollToIndex * rowHeight;
    if (y < el.scrollTop || y + rowHeight > el.scrollTop + el.clientHeight) {
      el.scrollTop = Math.max(0, y - el.clientHeight / 2);
    }
  }, [scrollToIndex, rowHeight]);

  const start = Math.max(0, Math.floor(top / rowHeight) - 5);
  const end = Math.min(items.length, Math.ceil((top + h) / rowHeight) + 5);
  const out: ReactNode[] = [];
  for (let i = start; i < end; i++) {
    out.push(
      <div key={i} className="vl-row" style={{ position: "absolute", top: i * rowHeight, height: rowHeight, left: 0, right: 0 }}>
        {render(items[i], i)}
      </div>,
    );
  }
  return (
    <div ref={ref} className={`vl ${className ?? ""}`} onScroll={(e) => setTop(e.currentTarget.scrollTop)}>
      <div style={{ position: "relative", height: items.length * rowHeight }}>{out}</div>
    </div>
  );
}
