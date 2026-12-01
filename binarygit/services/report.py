"""Export diff and merge reports (JSON, HTML, Markdown, CSV)."""

from __future__ import annotations

import csv
import html
import io
import json
import time

from binarygit.core.model import FileDiff

_COLORS = {"added": "#1a7f37", "deleted": "#cf222e", "modified": "#9a6700", "formula": "#0969da",
           "format": "#8250df", "structure": "#57606a", "metadata": "#57606a"}


def _s(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, default=str)
    return str(v)


def diff_report(fd: FileDiff, fmt: str = "html") -> tuple[bytes, str]:
    d = fd.to_dict()
    d.pop("view", None)
    if fmt == "json":
        return json.dumps(d, indent=2, default=str).encode(), "application/json"
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["id", "category", "kind", "sheet", "ref", "old", "new", "description"])
        for c in fd.changes:
            w.writerow([c.id, c.category, c.kind, c.sheet or "", c.ref or "", _s(c.old), _s(c.new), c.description])
        return buf.getvalue().encode("utf-8-sig"), "text/csv"
    if fmt in ("md", "markdown"):
        lines = [f"# Diff report: {fd.path}", "", f"{fd.old_label} → {fd.new_label}", "",
                 "| Category | Count |", "|---|---|"]
        for k, v in d["summary"]["by_category"].items():
            if v:
                lines.append(f"| {k} | {v} |")
        lines += ["", "| # | Category | Sheet | Ref | Old | New | Description |", "|---|---|---|---|---|---|---|"]
        for c in fd.changes:
            row = [str(c.id), c.category, c.sheet or "", c.ref or "", _s(c.old), _s(c.new), c.description]
            lines.append("| " + " | ".join(x.replace("|", "\\|").replace("\n", " ") for x in row) + " |")
        return ("\n".join(lines) + "\n").encode(), "text/markdown"
    # html
    rows = []
    for c in fd.changes:
        col = _COLORS.get(c.category, "#57606a")
        rows.append(f"<tr><td>{c.id}</td><td><span class=tag style='background:{col}'>{html.escape(c.category)}</span></td>"
                    f"<td>{html.escape(c.kind)}</td><td>{html.escape(c.sheet or '')}</td><td><code>{html.escape(c.ref or '')}</code></td>"
                    f"<td class=old>{html.escape(_s(c.old))}</td><td class=new>{html.escape(_s(c.new))}</td>"
                    f"<td>{html.escape(c.description)}</td></tr>")
    summary = " ".join(f"<span class=tag style='background:{_COLORS.get(k, '#555')}'>{k}: {v}</span>"
                       for k, v in d["summary"]["by_category"].items() if v)
    body = f"""<!doctype html><html><head><meta charset=utf-8><title>Diff report - {html.escape(fd.path)}</title>
<style>body{{font:14px system-ui,sans-serif;margin:24px;color:#1f2328}}table{{border-collapse:collapse;width:100%}}
td,th{{border-bottom:1px solid #d0d7de;padding:6px 8px;text-align:left;vertical-align:top}}th{{background:#f6f8fa}}
.tag{{color:#fff;border-radius:10px;padding:1px 8px;font-size:12px;margin-right:4px}}.old{{color:#cf222e}}.new{{color:#1a7f37}}
code{{font-family:ui-monospace,monospace}}</style></head><body>
<h1>Diff report</h1><p><b>{html.escape(fd.path)}</b> — {html.escape(fd.old_label)} → {html.escape(fd.new_label)}
<br><small>Generated {time.strftime('%Y-%m-%d %H:%M:%S')} by BinaryGit</small></p><p>{summary or 'No differences'}</p>
{''.join(f'<p>⚠ {html.escape(w)}</p>' for w in fd.warnings)}
<table><tr><th>#</th><th>Category</th><th>Kind</th><th>Sheet</th><th>Ref</th><th>Old</th><th>New</th><th>Description</th></tr>
{''.join(rows)}</table></body></html>"""
    return body.encode(), "text/html"


def merge_report(session_dict: dict, fmt: str = "html") -> tuple[bytes, str]:
    if fmt == "json":
        return json.dumps(session_dict, indent=2, default=str).encode(), "application/json"
    conflicts = session_dict.get("conflicts", [])
    notes = session_dict.get("notes", [])
    if fmt in ("md", "markdown"):
        lines = [f"# Merge report: {session_dict.get('path')}", "",
                 f"Conflicts: {len(conflicts)} (unresolved: {session_dict.get('unresolved_count')})", "",
                 "| Category | Location | Base | Ours | Theirs | Resolution |", "|---|---|---|---|---|---|"]
        for c in conflicts:
            loc = f"{c.get('sheet') or ''}!{c.get('ref') or ''}".strip("!")
            lines.append(f"| {c['category']} | {loc} | {_s(c['base'])} | {_s(c['ours'])} | {_s(c['theirs'])} | "
                         f"{c.get('resolution') or 'UNRESOLVED'} {_s(c.get('manual_value'))} |")
        lines += ["", "## Automatically merged", ""] + [f"- ({n['side']}) {n['description']}" for n in notes]
        return ("\n".join(lines) + "\n").encode(), "text/markdown"
    rows = "".join(
        f"<tr><td>{html.escape(c['category'])}</td><td>{html.escape((c.get('sheet') or '') + ('!' + c['ref'] if c.get('ref') else ''))}</td>"
        f"<td>{html.escape(_s(c['base']))}</td><td>{html.escape(_s(c['ours']))}</td><td>{html.escape(_s(c['theirs']))}</td>"
        f"<td>{html.escape(c.get('resolution') or 'UNRESOLVED')} {html.escape(_s(c.get('manual_value')))}</td></tr>"
        for c in conflicts)
    note_rows = "".join(f"<li><b>{html.escape(n['side'])}</b>: {html.escape(n['description'])}</li>" for n in notes)
    body = f"""<!doctype html><html><head><meta charset=utf-8><title>Merge report</title>
<style>body{{font:14px system-ui,sans-serif;margin:24px}}table{{border-collapse:collapse;width:100%}}
td,th{{border-bottom:1px solid #d0d7de;padding:6px 8px;text-align:left}}th{{background:#f6f8fa}}</style></head><body>
<h1>Merge report: {html.escape(str(session_dict.get('path')))}</h1>
<p>{len(conflicts)} conflict(s), {session_dict.get('unresolved_count')} unresolved.</p>
{''.join(f'<p>⚠ {html.escape(w)}</p>' for w in session_dict.get('warnings', []))}
<table><tr><th>Category</th><th>Location</th><th>Base</th><th>Ours</th><th>Theirs</th><th>Resolution</th></tr>{rows}</table>
<h2>Automatically merged</h2><ul>{note_rows}</ul></body></html>"""
    return body.encode(), "text/html"
