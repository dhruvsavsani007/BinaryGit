import type { ReactNode } from "react";
import type { Json } from "../types";
import { useApp } from "../store";
import { CATEGORY_LABEL } from "../util";

/** Renders an arbitrary JSON value: scalars inline, objects as key/value lists. */
export function ValueView({ value, depth = 0 }: { value: Json | undefined; depth?: number }) {
  if (value === null || value === undefined) return <span className="null">—</span>;
  if (typeof value === "boolean") return <span className="mono">{value ? "true" : "false"}</span>;
  if (typeof value === "number") return <span className="mono">{String(value)}</span>;
  if (typeof value === "string") {
    if (value === "") return <span className="null">(empty)</span>;
    return <span className={value.startsWith("=") ? "mono formula-text" : "val-text"}>{value}</span>;
  }
  if (Array.isArray(value)) {
    if (value.length === 0) return <span className="null">[]</span>;
    if (value.every((x) => x === null || typeof x !== "object") && value.length <= 12)
      return <span className="mono">{value.map((x) => (x === null ? "—" : String(x))).join(", ")}</span>;
    if (depth > 3) return <span className="mono">{JSON.stringify(value)}</span>;
    return (
      <ol className="kv-list">
        {value.map((x, i) => (
          <li key={i}>
            <ValueView value={x} depth={depth + 1} />
          </li>
        ))}
      </ol>
    );
  }
  const keys = Object.keys(value);
  if (keys.length === 0) return <span className="null">{"{}"}</span>;
  if (depth > 3) return <span className="mono">{JSON.stringify(value)}</span>;
  return (
    <dl className="kv">
      {keys.map((k) => (
        <div key={k} className="kv-row">
          <dt>{k}</dt>
          <dd>
            <ValueView value={value[k]} depth={depth + 1} />
          </dd>
        </div>
      ))}
    </dl>
  );
}

export function CatBadge({ cat, count }: { cat: string; count?: number }) {
  return (
    <span className={`cat-badge cat-${cat}`}>
      {CATEGORY_LABEL[cat] ?? cat.replace(/_/g, " ")}
      {count !== undefined && <span className="cat-count">{count}</span>}
    </span>
  );
}

export function ProgressBar({ percent, label }: { percent: number; label?: string }) {
  return (
    <div className="progress-wrap" role="progressbar" aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100}>
      <div className="progress">
        <div className="progress-fill" style={{ width: `${Math.max(2, Math.min(100, percent))}%` }} />
      </div>
      {label && <div className="progress-label">{label}</div>}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function NeedRepo() {
  const { navigate } = useApp();
  return (
    <Empty>
      No repository is open. <button className="link" onClick={() => navigate("dashboard")}>Open one from the Dashboard</button>.
    </Empty>
  );
}

export function Card({ title, actions, children, className }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`card ${className ?? ""}`}>
      {(title || actions) && (
        <header className="card-head">
          {title && <h2>{title}</h2>}
          {actions && <div className="card-actions">{actions}</div>}
        </header>
      )}
      <div className="card-body">{children}</div>
    </section>
  );
}

export function Warnings({ items, title = "Warnings" }: { items: string[] | undefined; title?: string }) {
  if (!items || items.length === 0) return null;
  return (
    <div className="callout callout-warn">
      <strong>{title}</strong>
      <ul>
        {items.map((w, i) => (
          <li key={i}>{w}</li>
        ))}
      </ul>
    </div>
  );
}

export function CopyBox({ text }: { text: string }) {
  const { toast } = useApp();
  return (
    <div className="copybox">
      <pre className="mono">{text}</pre>
      <button
        className="btn-sm"
        onClick={() => {
          navigator.clipboard?.writeText(text).then(
            () => toast("success", "Copied to clipboard"),
            () => toast("error", "Clipboard not available"),
          );
        }}
      >
        Copy
      </button>
    </div>
  );
}

export function ChangeKind({ kind }: { kind: string }) {
  return <span className={`kind-badge kind-${kind}`}>{kind}</span>;
}
