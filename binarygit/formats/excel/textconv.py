"""Line-oriented text rendering of a workbook for ``git diff`` (textconv).

One fact per line, so ordinary line diffs become meaningful:

    [sheet "Data"]
    A1 = "Header"
    C2 = =B2*2  -> 40
    B2 {numFmt=0.00, font.b=1}
"""

from __future__ import annotations

from binarygit.formats.excel.model import Workbook
from binarygit.formats.excel.parser import norm_row_attrs
from binarygit.formats.excel.refs import col_letter, ref as a1

_STYLE_KEYS = ("numFmt", "font.b", "font.i", "font.u", "font.strike", "font.color.rgb", "font.sz", "font.name",
               "fill.patternFill.fgColor.rgb", "alignment.horizontal", "alignment.wrapText")


def _v(v):
    if isinstance(v, str):
        return '"' + v.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"') + '"'
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
        return str(int(v))
    return repr(v) if not isinstance(v, bool) else ("TRUE" if v else "FALSE")


def workbook_to_text(wb: Workbook, include_styles: bool = True) -> str:
    out: list[str] = [f"# BinaryGit textconv ({wb.fmt}) - {len(wb.sheets)} sheet(s)"]
    if wb.features:
        out.append("# features: " + ", ".join(f"{k}={v}" for k, v in sorted(wb.features.items())))
    out.append("[workbook]")
    out.append("sheets = " + ", ".join(f"{s.name}" + (f" ({s.state})" if s.state != "visible" else "") for s in wb.sheets))
    for (_n, scope), d in sorted(wb.names.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")):
        out.append(f"name {d.name}{f' [{scope}]' if scope else ''} = {d.value}")
    if wb.wb_protection:
        out.append("workbook protection = " + ", ".join(f"{k}={v}" for k, v in sorted(wb.wb_protection.items())))
    for k in ("title", "subject", "creator", "keywords", "description", "category"):
        if wb.core_props.get(k):
            out.append(f"property {k} = {_v(wb.core_props[k])}")
    for p, h in sorted(wb.opaque_parts.items()):
        out.append(f"part {p} sha1={h[:12]}")
    default = wb.styles.resolved(0)
    for s in wb.sheets:
        out.append("")
        out.append(f'[sheet "{s.name}"]' + (f" kind={s.kind}" if s.kind != "worksheet" else ""))
        if s.kind != "worksheet":
            continue
        for (r, c) in sorted(s.cells):
            cell = s.cells[(r, c)]
            ref = a1(r, c)
            line = None
            if cell.formula is not None:
                line = f"{ref} = ={cell.formula}"
                if cell.value is not None:
                    line += f"  -> {_v(cell.value)}"
            elif cell.has_content:
                line = f"{ref} = {_v(cell.value)}"
            if include_styles:
                st = cell.style_flat()
                diff = {k: st.get(k) for k in _STYLE_KEYS if st.get(k) != default.get(k)}
                if diff:
                    fmt = "{" + ", ".join(f"{k}={v}" for k, v in diff.items()) + "}"
                    line = f"{line}  {fmt}" if line else f"{ref} {fmt}"
            if line:
                out.append(line)
        for m in sorted(s.merged):
            out.append(f"merged {m}")
        for sq, rs in sorted(s.cond_formats.items()):
            out.append(f"conditional format {sq}: {rs.desc}")
        for sq, rs in sorted(s.validations.items()):
            out.append(f"data validation {sq}: {rs.desc}")
        for r, a in sorted(s.rows.items()):
            n = norm_row_attrs(a, wb)
            if n.get("hidden") in ("1", "true"):
                out.append(f"row {r} hidden")
        for c, a in sorted(s.cols.items()):
            n = norm_row_attrs(a, wb)
            if n.get("hidden") in ("1", "true"):
                out.append(f"column {col_letter(c)} hidden")
        if s.protection:
            out.append("sheet protection = on")
        for t in s.tables:
            out.append(f"table {t.name} {t.ref} columns={','.join(t.columns)}")
    return "\n".join(out) + "\n"
