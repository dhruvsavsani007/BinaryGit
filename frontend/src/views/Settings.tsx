import { useEffect, useState } from "react";
import { api } from "../api";
import { useApp } from "../store";
import type { Settings } from "../types";
import { Card, CopyBox } from "../components/common";

export function SettingsView() {
  const { health, error, toast, refreshToken } = useApp();
  const [s, setS] = useState<Settings | null>(null);
  const [saved, setSaved] = useState<Settings | null>(null);
  const [patterns, setPatterns] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    api.settings().then(
      (x) => {
        setS(x);
        setSaved(x);
        setPatterns(x.ignore_patterns.join("\n"));
      },
      (e) => error(e, "Settings"),
    );
  }, [refreshToken, error]);

  const set = <K extends keyof Settings>(k: K, v: Settings[K]) => setS((x) => (x ? { ...x, [k]: v } : x));

  const save = async () => {
    if (!s) return;
    setSaving(true);
    try {
      const { recent_repos: _ignored, ...rest } = s;
      void _ignored;
      const body = {
        ...rest,
        ignore_patterns: patterns
          .split(/\r?\n/)
          .map((x) => x.trim())
          .filter(Boolean),
      };
      const r = await api.saveSettings(body);
      setS(r);
      setSaved(r);
      setPatterns(r.ignore_patterns.join("\n"));
      toast("success", "Settings saved");
    } catch (e) {
      error(e, "Saving settings");
    } finally {
      setSaving(false);
    }
  };

  const dirty =
    s !== null && saved !== null && (JSON.stringify({ ...s, ignore_patterns: [] }) !== JSON.stringify({ ...saved, ignore_patterns: [] }) || patterns !== saved.ignore_patterns.join("\n"));

  return (
    <div className="page">
      <h1>Settings</h1>
      <div className="dash-grid">
        <Card
          title="Preferences"
          actions={
            <button className="btn-primary btn-sm" disabled={!dirty || saving} onClick={() => void save()}>
              {saving ? "Saving…" : "Save"}
            </button>
          }
        >
          {!s ? (
            <div className="muted">Loading…</div>
          ) : (
            <form
              className="settings-form"
              onSubmit={(e) => {
                e.preventDefault();
                void save();
              }}
            >
              <label className="field">
                <span>Git executable</span>
                <input className="mono" value={s.git_path} onChange={(e) => set("git_path", e.target.value)} />
              </label>
              <fieldset>
                <legend>Diff</legend>
                <label className="check">
                  <input type="checkbox" checked={s.ignore_formatting} onChange={(e) => set("ignore_formatting", e.target.checked)} /> Ignore formatting changes
                </label>
                <label className="check">
                  <input type="checkbox" checked={s.ignore_calculated} onChange={(e) => set("ignore_calculated", e.target.checked)} /> Ignore recalculated values
                  of unchanged formulas
                </label>
                <label className="check">
                  <input type="checkbox" checked={s.show_volatile} onChange={(e) => set("show_volatile", e.target.checked)} /> Show volatile document
                  properties (last modified by / timestamps)
                </label>
              </fieldset>
              <fieldset>
                <legend>Merge</legend>
                <label className="field">
                  <span>Working file content when a conflict remains (merge driver)</span>
                  <select value={s.conflict_output} onChange={(e) => set("conflict_output", e.target.value as Settings["conflict_output"])}>
                    <option value="ours">ours — keep our version</option>
                    <option value="partial">partial — auto-merged, conflicts keep ours</option>
                  </select>
                </label>
                <label className="check">
                  <input type="checkbox" checked={s.auto_stage_after_resolve} onChange={(e) => set("auto_stage_after_resolve", e.target.checked)} /> Pre-select “mark
                  as resolved (git add)” after writing a resolved file
                </label>
                <label className="check">
                  <input type="checkbox" checked={s.create_backups} onChange={(e) => set("create_backups", e.target.checked)} /> Create backups before writing
                  resolved files
                </label>
                <label className="field">
                  <span>Verify merged workbooks with LibreOffice (opens and recalculates the file before it can be written)</span>
                  <select value={s.libreoffice_check} onChange={(e) => set("libreoffice_check", e.target.value as Settings["libreoffice_check"])}>
                    <option value="auto">auto — when LibreOffice is installed</option>
                    <option value="required">required — refuse to write if LibreOffice is missing</option>
                    <option value="off">off</option>
                  </select>
                </label>
                <label className="field">
                  <span>LibreOffice path (leave empty to detect automatically)</span>
                  <input className="mono" placeholder="C:\Program Files\LibreOffice\program\soffice.exe" value={s.libreoffice_path ?? ""}
                    onChange={(e) => set("libreoffice_path", e.target.value)} />
                </label>
              </fieldset>
              <label className="field">
                <span>Ignore patterns (one per line, glob)</span>
                <textarea className="mono" rows={4} value={patterns} onChange={(e) => setPatterns(e.target.value)} />
              </label>
              <button type="submit" hidden />
            </form>
          )}
        </Card>

        <Card title="Git integration">
          {health ? (
            <>
              <dl className="kv">
                <div className="kv-row">
                  <dt>BinaryGit</dt>
                  <dd className="mono">v{health.version}</dd>
                </div>
                {health.can_quit && (
                  <div className="kv-row">
                    <dt>Running</dt>
                    <dd>
                      in the background (no console window){" "}
                      <button
                        className="btn-sm"
                        onClick={() =>
                          api.quitApp().then(
                            () => toast("success", "BinaryGit stopped - you can close this tab"),
                            (e) => error(e, "Quit"),
                          )
                        }
                      >
                        Quit BinaryGit
                      </button>
                    </dd>
                  </div>
                )}
                <div className="kv-row">
                  <dt>git</dt>
                  <dd className="mono">{health.git.git}</dd>
                </div>
                <div className="kv-row">
                  <dt>Merge driver</dt>
                  <dd>
                    {health.git.configured ? <span className="badge badge-ok">configured</span> : <span className="badge badge-warn">not configured</span>}{" "}
                    {health.git.merge_driver && <code className="small">{health.git.merge_driver}</code>}
                  </dd>
                </div>
                <div className="kv-row">
                  <dt>Diff textconv</dt>
                  <dd>{health.git.textconv ? <code className="small">{health.git.textconv}</code> : <span className="muted">not configured</span>}</dd>
                </div>
              </dl>
              <h3 className="sub">Install the Git drivers</h3>
              <p className="muted small">For this repository:</p>
              <CopyBox text="binarygit install" />
              <p className="muted small">For all repositories (global Git config):</p>
              <CopyBox text="binarygit install --global" />
              <p className="muted small">
                Then route files through BinaryGit in <code>.gitattributes</code>:
              </p>
              <CopyBox text={"*.xlsx diff=binarygit merge=binarygit\n*.xlsm diff=binarygit merge=binarygit"} />
            </>
          ) : (
            <div className="muted">Loading…</div>
          )}
        </Card>

        <Card title="Supported formats" className="span-2">
          {health && (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th>Plugin</th>
                    <th>Label</th>
                    <th>Extensions</th>
                    <th>Diff</th>
                    <th>Merge</th>
                    <th>Visual</th>
                  </tr>
                </thead>
                <tbody>
                  {health.plugins.map((p) => (
                    <tr key={p.name}>
                      <td className="mono">{p.name}</td>
                      <td>{p.label}</td>
                      <td className="mono">{p.extensions.join(" ") || "—"}</td>
                      <td>{p.diff ? "✓" : "—"}</td>
                      <td>{p.merge ? <span className="badge badge-ok">three-way</span> : "—"}</td>
                      <td>{typeof p.visual === "string" ? p.visual : p.visual ? "✓" : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}
