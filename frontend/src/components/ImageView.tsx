import { useState } from "react";
import { cls } from "../util";

interface ImageSide {
  src: string;
  width: number;
  height: number;
  format?: string;
  mode?: string;
  frames?: number;
}

export interface ImageViewData {
  old: ImageSide | null;
  new: ImageSide | null;
  highlight: string | null;
}

type Mode = "side" | "changes" | "overlay";

function Side({ label, img }: { label: string; img: ImageSide | null }) {
  return (
    <figure className="imgv-side">
      <figcaption>
        <b>{label}</b>
        {img ? (
          <span className="muted">
            {" "}
            {img.width}×{img.height} · {img.format ?? "?"} · {img.mode ?? "?"}
            {img.frames && img.frames > 1 ? ` · ${img.frames} frames` : ""}
          </span>
        ) : (
          <span className="muted"> (none)</span>
        )}
      </figcaption>
      <div className="imgv-frame">{img ? <img src={img.src} alt={label} /> : <span className="muted">No image</span>}</div>
    </figure>
  );
}

/** Before / after / changed pixels of an image diff. */
export function ImageView({ view, oldLabel, newLabel }: { view: ImageViewData; oldLabel: string; newLabel: string }) {
  const sameSize = !!view.old && !!view.new && view.old.width === view.new.width && view.old.height === view.new.height;
  const [mode, setMode] = useState<Mode>(view.highlight ? "changes" : "side");
  const [blend, setBlend] = useState(50);
  return (
    <div className="imgv">
      <div className="imgv-modes" role="tablist">
        <button role="tab" aria-selected={mode === "side"} className={cls("btn-sm", mode === "side" && "btn-primary")} onClick={() => setMode("side")}>
          Side by side
        </button>
        <button role="tab" aria-selected={mode === "changes"} className={cls("btn-sm", mode === "changes" && "btn-primary")} disabled={!view.highlight} onClick={() => setMode("changes")}>
          Changed pixels
        </button>
        <button role="tab" aria-selected={mode === "overlay"} className={cls("btn-sm", mode === "overlay" && "btn-primary")} disabled={!sameSize} onClick={() => setMode("overlay")}>
          Overlay
        </button>
      </div>
      {mode === "side" && (
        <div className="imgv-pair">
          <Side label={oldLabel} img={view.old} />
          <Side label={newLabel} img={view.new} />
        </div>
      )}
      {mode === "changes" && view.highlight && (
        <figure className="imgv-side imgv-wide">
          <figcaption>
            <b>Changed pixels</b> <span className="muted">in red, over a faded copy of {newLabel}</span>
          </figcaption>
          <div className="imgv-frame">
            <img src={view.highlight} alt="changed pixels" />
          </div>
        </figure>
      )}
      {mode === "overlay" && view.old && view.new && (
        <figure className="imgv-side imgv-wide">
          <figcaption>
            <b>Overlay</b>{" "}
            <label className="muted">
              {oldLabel}{" "}
              <input type="range" min={0} max={100} value={blend} onChange={(e) => setBlend(Number(e.target.value))} aria-label="blend" />{" "}
              {newLabel}
            </label>
          </figcaption>
          <div className="imgv-frame imgv-stack">
            <img src={view.old.src} alt={oldLabel} />
            <img src={view.new.src} alt={newLabel} style={{ opacity: blend / 100 }} />
          </div>
        </figure>
      )}
    </div>
  );
}
