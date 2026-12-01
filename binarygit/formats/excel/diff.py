"""Structured workbook diff."""

from __future__ import annotations

from binarygit.core.model import (CAT_ADDED, CAT_DELETED, CAT_FORMAT, CAT_FORMULA, CAT_METADATA,
                                  CAT_MODIFIED, CAT_STRUCTURE, Change, FileDiff)
from binarygit.core.xmlutil import canon
from binarygit.formats.excel import formula as fx
from binarygit.formats.excel.align import AxisMap, align_sheets
from binarygit.formats.excel.model import Cell, Sheet, Workbook
from binarygit.formats.excel.parser import _VOLATILE_CORE, norm_row_attrs
from binarygit.formats.excel.refs import col_letter, parse_range, ref as a1
from binarygit.formats.excel.styles import style_delta

VIEW_CELL_LIMIT = 60_000
_PART_KINDS = [("vbaproject", "macros"), ("/charts/", "chart"), ("/drawings/", "drawing"),
               ("/media/", "image"), ("/pivottables/", "pivot table"), ("/pivotcache", "pivot cache"),
               ("/externallinks/", "external link"), ("/tables/", "table"), ("comments", "comments"),
               ("/theme/", "theme"), ("/slicer", "slicer"), ("/customxml", "custom XML"),
               ("/ctrlprops/", "form control"), ("/activex", "ActiveX control"),
               ("docprops/custom", "custom properties"), ("connections", "data connection"),
               ("/querytables/", "query table")]


def part_kind(path: str) -> str:
    low = path.lower()
    for needle, kind in _PART_KINDS:
        if needle in low:
            return kind
    return "package part"


# ---------------------------------------------------------------------------
# sheet matching (handles renames)
# ---------------------------------------------------------------------------

def _content_set(s: Sheet) -> set:
    return {(k, c.content_key()) for k, c in s.cells.items() if c.has_content}


def similarity(a: Sheet, b: Sheet) -> float:
    if a.kind != b.kind:
        return 0.0
    sa, sb = _content_set(a), _content_set(b)
    if not sa and not sb:
        return 1.0 if a.skeleton == b.skeleton else 0.5
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def match_sheets(old: list[Sheet], new: list[Sheet], threshold: float = 0.5) -> list[tuple[Sheet | None, Sheet | None]]:
    """Pair sheets of two versions.  Exact name matches first, then renamed
    sheets are detected by sheetId + content similarity."""
    pairs: list[tuple[Sheet | None, Sheet | None]] = []
    new_by_name = {s.name: s for s in new}
    used_new: set[int] = set()
    unmatched_old = []
    for s in old:
        n = new_by_name.get(s.name)
        if n is not None:
            pairs.append((s, n))
            used_new.add(id(n))
        else:
            unmatched_old.append(s)
    unmatched_new = [s for s in new if id(s) not in used_new]
    candidates = []
    for o in unmatched_old:
        for n in unmatched_new:
            sim = similarity(o, n)
            bonus = 0.25 if o.sheet_id and o.sheet_id == n.sheet_id else 0.0
            if sim >= threshold or (bonus and sim >= 0.25):
                candidates.append((sim + bonus, o, n))
    candidates.sort(key=lambda t: -t[0])
    taken_o, taken_n = set(), set()
    for _, o, n in candidates:
        if id(o) in taken_o or id(n) in taken_n:
            continue
        pairs.append((o, n))
        taken_o.add(id(o))
        taken_n.add(id(n))
    for o in unmatched_old:
        if id(o) not in taken_o:
            pairs.append((o, None))
    for n in unmatched_new:
        if id(n) not in taken_n:
            pairs.append((None, n))
    return pairs


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _fmt(v):
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
        return int(v)
    return v


def describe_cell(c: Cell | None):
    if c is None or not c.has_content:
        return None
    return "=" + c.formula if c.formula is not None else _fmt(c.value)


def cell_changes(o: Cell | None, n: Cell | None, sheet: str, ref: str, old_ref: str | None,
                 opts: dict) -> list[Change]:
    out: list[Change] = []
    ok = o.content_key() if o is not None else None
    nk = n.content_key() if n is not None else None
    detail = {"old_ref": old_ref} if old_ref and old_ref != ref else {}
    if ok != nk:
        if ok is None:
            out.append(Change("cell_added", CAT_ADDED, "cell", sheet, ref, None, describe_cell(n), dict(detail),
                              f"{sheet}!{ref} added: {describe_cell(n)!r}"))
        elif nk is None:
            out.append(Change("cell_deleted", CAT_DELETED, "cell", sheet, ref, describe_cell(o), None, dict(detail),
                              f"{sheet}!{ref} cleared (was {describe_cell(o)!r})"))
        elif o.formula is not None and n.formula is not None:
            d = dict(detail, old_value=_fmt(o.value), new_value=_fmt(n.value))
            xs = fx.referenced_sheets(n.formula) | fx.referenced_sheets(o.formula)
            if xs:
                d["cross_sheet"] = sorted(xs)
            out.append(Change("formula_changed", CAT_FORMULA, "cell", sheet, ref, "=" + o.formula, "=" + n.formula, d,
                              f"{sheet}!{ref} formula ={o.formula} -> ={n.formula}"))
        elif o.formula is not None:
            out.append(Change("formula_to_value", CAT_FORMULA, "cell", sheet, ref, "=" + o.formula, _fmt(n.value),
                              dict(detail, old_value=_fmt(o.value), hardcoded=True),
                              f"{sheet}!{ref} formula ={o.formula} replaced by hard-coded value {_fmt(n.value)!r}"))
        elif n.formula is not None:
            out.append(Change("value_to_formula", CAT_FORMULA, "cell", sheet, ref, _fmt(o.value), "=" + n.formula,
                              dict(detail, new_value=_fmt(n.value)),
                              f"{sheet}!{ref} value {_fmt(o.value)!r} replaced by formula ={n.formula}"))
        else:
            out.append(Change("value_changed", CAT_MODIFIED, "cell", sheet, ref, _fmt(o.value), _fmt(n.value),
                              dict(detail, old_type=o.vtype, new_type=n.vtype),
                              f"{sheet}!{ref} {_fmt(o.value)!r} -> {_fmt(n.value)!r}"))
    elif o is not None and n is not None and o.formula is not None and o.value != n.value \
            and not opts.get("ignore_calculated"):
        out.append(Change("calculated_value_changed", CAT_MODIFIED, "cell", sheet, ref, _fmt(o.value), _fmt(n.value),
                          dict(detail, formula="=" + n.formula, derived=True),
                          f"{sheet}!{ref} calculated result {_fmt(o.value)!r} -> {_fmt(n.value)!r} (formula unchanged)"))
    if not opts.get("ignore_formatting"):
        os_ = o.style_flat() if o is not None else (n.src.styles.resolved(0) if n is not None else {})
        ns_ = n.style_flat() if n is not None else (o.src.styles.resolved(0) if o is not None else {})
        if os_ != ns_:
            delta = style_delta(os_, ns_)
            nf = delta.pop("numFmt", None)
            if nf:
                out.append(Change("number_format", CAT_FORMAT, "cell", sheet, ref, nf[0], nf[1], dict(detail),
                                  f"{sheet}!{ref} number format {nf[0]!r} -> {nf[1]!r}"))
            if delta:
                groups = sorted({k.split(".", 1)[0] for k in delta})
                out.append(Change("cell_format", CAT_FORMAT, "cell", sheet, ref, None, None,
                                  dict(detail, properties=delta, groups=groups),
                                  f"{sheet}!{ref} formatting changed ({', '.join(groups)})"))
    return out


def _keyed_diff(fd: FileDiff, sheet: str, old: dict, new: dict, kind: str, label: str):
    for k in sorted(set(old) | set(new)):
        a, b = old.get(k), new.get(k)
        if a is None:
            fd.add(Change(kind, CAT_ADDED if kind != "conditional_format" else CAT_FORMAT, "sheet", sheet, k, None, b.desc,
                          {"action": "added"}, f"{sheet}: {label} added on {k}: {b.desc}"))
        elif b is None:
            fd.add(Change(kind, CAT_DELETED if kind != "conditional_format" else CAT_FORMAT, "sheet", sheet, k, a.desc, None,
                          {"action": "removed"}, f"{sheet}: {label} removed from {k}"))
        elif a.sig != b.sig:
            fd.add(Change(kind, CAT_FORMAT if kind == "conditional_format" else CAT_MODIFIED, "sheet", sheet, k, a.desc,
                          b.desc, {"action": "modified"}, f"{sheet}: {label} on {k} changed"))


# ---------------------------------------------------------------------------
# main entry
# ---------------------------------------------------------------------------

def diff_workbooks(old: Workbook, new: Workbook, path: str = "", opts: dict | None = None,
                   old_label: str = "old", new_label: str = "new") -> FileDiff:
    opts = opts or {}
    fd = FileDiff(path=path, format=new.fmt, old_label=old_label, new_label=new_label)
    view_sheets = []
    pairs = match_sheets(old.sheets, new.sheets)

    # ---- workbook structure -----------------------------------------
    for o, n in pairs:
        if o is None:
            fd.add(Change("sheet_added", CAT_ADDED, "workbook", n.name, None, None, n.name,
                          {"kind": n.kind}, f"Sheet '{n.name}' added"))
        elif n is None:
            fd.add(Change("sheet_deleted", CAT_DELETED, "workbook", o.name, None, o.name, None,
                          {"kind": o.kind}, f"Sheet '{o.name}' deleted"))
        else:
            if o.name != n.name:
                fd.add(Change("sheet_renamed", CAT_STRUCTURE, "workbook", n.name, None, o.name, n.name, {},
                              f"Sheet '{o.name}' renamed to '{n.name}'"))
            if o.state != n.state:
                fd.add(Change("sheet_visibility", CAT_STRUCTURE, "workbook", n.name, None, o.state, n.state, {},
                              f"Sheet '{n.name}' visibility {o.state} -> {n.state}"))
    common_old = [o.name for o, n in pairs if o and n]
    old_order = [o.name for o in old.sheets if o.name in common_old]
    rename = {o.name: n.name for o, n in pairs if o and n}
    new_order_names = [s.name for s in new.sheets]
    old_order_mapped = [rename[x] for x in old_order]
    new_order_common = [x for x in new_order_names if x in set(old_order_mapped)]
    if old_order_mapped != new_order_common:
        fd.add(Change("sheet_order", CAT_STRUCTURE, "workbook", None, None, [s.name for s in old.sheets],
                      new_order_names, {}, "Sheet order changed"))

    # defined names
    for k in sorted(set(old.names) | set(new.names), key=lambda t: (t[0], t[1] or "")):
        a, b = old.names.get(k), new.names.get(k)
        label = (b or a).name + (f" (scope: {k[1]})" if k[1] else "")
        if a is None:
            fd.add(Change("defined_name", CAT_ADDED, "workbook", k[1], None, None, b.value, {"name": b.name, "action": "added"},
                          f"Named range {label} added = {b.value}"))
        elif b is None:
            fd.add(Change("defined_name", CAT_DELETED, "workbook", k[1], None, a.value, None, {"name": a.name, "action": "removed"},
                          f"Named range {label} removed"))
        elif a.sig() != b.sig():
            fd.add(Change("defined_name", CAT_METADATA, "workbook", k[1], None, a.value, b.value,
                          {"name": a.name, "action": "modified"}, f"Named range {label}: {a.value} -> {b.value}"))
    # workbook properties
    for label, a, b in (("workbook properties", old.wb_props, new.wb_props),
                        ("workbook protection", old.wb_protection or {}, new.wb_protection or {})):
        if a != b:
            fd.add(Change("workbook_metadata", CAT_METADATA, "workbook", None, None, a, b, {"group": label},
                          f"{label.capitalize()} changed"))
    core_keys = set(old.core_props) | set(new.core_props)
    for k in sorted(core_keys):
        if opts.get("show_volatile") is not True and k in _VOLATILE_CORE:
            continue
        if old.core_props.get(k) != new.core_props.get(k):
            fd.add(Change("document_property", CAT_METADATA, "workbook", None, None, old.core_props.get(k),
                          new.core_props.get(k), {"property": k}, f"Document property '{k}' changed"))
    # opaque parts (charts, images, macros, pivots ...)
    for p in sorted(set(old.opaque_parts) | set(new.opaque_parts)):
        a, b = old.opaque_parts.get(p), new.opaque_parts.get(p)
        if a == b:
            continue
        kind = part_kind(p)
        action = "added" if a is None else "removed" if b is None else "modified"
        cat = CAT_ADDED if a is None else CAT_DELETED if b is None else CAT_METADATA
        fd.add(Change("part_" + action, cat, "part", None, p, a, b, {"part_kind": kind},
                      f"{kind.capitalize()} part {p} {action}"))

    # ---- per sheet --------------------------------------------------
    for o, n in pairs:
        view_sheets.append(_diff_sheet(fd, o, n, opts))

    fd.identical = not fd.changes
    fd.view = {
        "kind": "grid",
        "sheets": view_sheets,
        "features": {"old": old.features, "new": new.features},
        "format": {"old": old.fmt, "new": new.fmt},
    }
    for w in old.warnings + new.warnings:
        fd.warnings.append(w)
    return fd


def _diff_sheet(fd: FileDiff, o: Sheet | None, n: Sheet | None, opts: dict) -> dict:
    name = n.name if n is not None else o.name
    status = "added" if o is None else "deleted" if n is None else (
        "renamed" if o.name != n.name else "modified")
    view: dict = {"name": name, "old_name": o.name if o else None, "new_name": n.name if n else None,
                  "status": status, "kind": (n or o).kind}
    old_cells = o.cells if o is not None else {}
    new_cells = n.cells if n is not None else {}
    if o is not None and n is not None and o.kind == "worksheet":
        rmap, cmap = align_sheets(old_cells, new_cells)
    else:
        rmap = AxisMap.identity(max((r for r, _ in old_cells), default=0), max((r for r, _ in new_cells), default=0))
        cmap = AxisMap.identity(max((c for _, c in old_cells), default=0), max((c for _, c in new_cells), default=0))
    first = len(fd.changes)

    if o is not None and n is not None:
        if o.kind != "worksheet":
            if o.skeleton != n.skeleton:
                fd.add(Change("sheet_content", CAT_MODIFIED, "sheet", name, None, None, None, {"kind": o.kind},
                              f"{o.kind.capitalize()} '{name}' changed"))
        for r in rmap.inserted:
            fd.add(Change("row_inserted", CAT_STRUCTURE, "row", name, str(r), None, r, {}, f"{name}: row {r} inserted"))
        for r in rmap.deleted:
            fd.add(Change("row_deleted", CAT_STRUCTURE, "row", name, str(r), r, None, {}, f"{name}: row {r} deleted"))
        for c in cmap.inserted:
            fd.add(Change("column_inserted", CAT_STRUCTURE, "column", name, col_letter(c), None, col_letter(c), {},
                          f"{name}: column {col_letter(c)} inserted"))
        for c in cmap.deleted:
            fd.add(Change("column_deleted", CAT_STRUCTURE, "column", name, col_letter(c), col_letter(c), None, {},
                          f"{name}: column {col_letter(c)} deleted"))

    # cells
    if o is not None and n is not None:
        seen_new = set()
        for (r, c), oc in old_cells.items():
            nr, nc = rmap.map(r), cmap.map(c)
            if nr is None or nc is None:
                continue  # in a deleted row/col: reported structurally
            nk = (nr, nc)
            seen_new.add(nk)
            for ch in cell_changes(oc, new_cells.get(nk), name, a1(nr, nc), a1(r, c), opts):
                fd.add(ch)
        ins_r, ins_c = set(rmap.inserted), set(cmap.inserted)
        for (r, c), nc_ in new_cells.items():
            if (r, c) in seen_new:
                continue
            old_ref = None
            if r not in ins_r and c not in ins_c:
                orr, occ = rmap.inverse_map(r), cmap.inverse_map(c)
                if orr is not None and occ is not None and (orr, occ) in old_cells:
                    continue  # already handled
                old_ref = a1(orr, occ) if orr and occ else None
            for ch in cell_changes(None, nc_, name, a1(r, c), old_ref, opts):
                fd.add(ch)

        # sheet-level collections
        if o.kind == "worksheet":
            identity = rmap.is_identity and cmap.is_identity
            if o.merged != n.merged:
                for rng in sorted(n.merged - o.merged):
                    fd.add(Change("merged_cells", CAT_FORMAT, "sheet", name, rng, None, rng, {"action": "merged"},
                                  f"{name}: cells {rng} merged"))
                for rng in sorted(o.merged - n.merged):
                    fd.add(Change("merged_cells", CAT_FORMAT, "sheet", name, rng, rng, None, {"action": "unmerged"},
                                  f"{name}: cells {rng} unmerged"))
            _keyed_diff(fd, name, o.cond_formats, n.cond_formats, "conditional_format", "conditional formatting")
            _keyed_diff(fd, name, o.validations, n.validations, "data_validation", "data validation")
            if (o.protection or {}) != (n.protection or {}):
                fd.add(Change("sheet_protection", CAT_METADATA, "sheet", name, None, o.protection, n.protection, {},
                              f"{name}: sheet protection " + ("added" if not o.protection else
                                                                "removed" if not n.protection else "changed")))
            # hidden rows / columns, sizes
            _axis_attr_diff(fd, name, "row", o.rows, n.rows, rmap, o.src, n.src, str)
            _axis_attr_diff(fd, name, "column", o.cols, n.cols, cmap, o.src, n.src, col_letter)
            ot = {t.name: t for t in o.tables}
            nt = {t.name: t for t in n.tables}
            for t in sorted(set(ot) | set(nt)):
                a, b = ot.get(t), nt.get(t)
                if a is None:
                    fd.add(Change("table", CAT_ADDED, "sheet", name, b.ref, None, b.ref, {"table": t, "columns": b.columns},
                                  f"{name}: table {t} added ({b.ref})"))
                elif b is None:
                    fd.add(Change("table", CAT_DELETED, "sheet", name, a.ref, a.ref, None, {"table": t},
                                  f"{name}: table {t} removed"))
                elif a.sig() != b.sig():
                    fd.add(Change("table", CAT_MODIFIED, "sheet", name, b.ref, {"ref": a.ref, "columns": a.columns, "style": a.style},
                                  {"ref": b.ref, "columns": b.columns, "style": b.style}, {"table": t},
                                  f"{name}: table {t} changed"))
            _keyed_diff(fd, name, o.hyperlinks, n.hyperlinks, "hyperlink", "hyperlink")
            if canon(o.autofilter) != canon(n.autofilter):
                oref = o.autofilter.get("ref") if o.autofilter is not None else None
                nref = n.autofilter.get("ref") if n.autofilter is not None else None
                action = "added" if oref is None and o.autofilter is None else (
                    "removed" if n.autofilter is None else "changed")
                fd.add(Change("autofilter", CAT_METADATA, "sheet", name, nref or oref, oref, nref, {"action": action},
                              f"{name}: autofilter {action}" + (f" ({nref})" if nref else "")))
            if o.skeleton != n.skeleton and identity is not None:
                fd.add(Change("sheet_objects", CAT_METADATA, "sheet", name, None, None, None, {},
                              f"{name}: sheet layout/objects changed (drawings, hyperlinks, page setup, filters or extensions)"))
    elif n is not None:
        for (r, c), cell in new_cells.items():
            if cell.has_content:
                fd.add(Change("cell_added", CAT_ADDED, "cell", name, a1(r, c), None, describe_cell(cell), {"sheet_added": True},
                              f"{name}!{a1(r, c)} added"))
    elif o is not None:
        for (r, c), cell in old_cells.items():
            if cell.has_content:
                fd.add(Change("cell_deleted", CAT_DELETED, "cell", name, a1(r, c), describe_cell(cell), None,
                              {"sheet_deleted": True}, f"{name}!{a1(r, c)} removed with sheet"))

    sheet_changes = fd.changes[first:]
    view["change_count"] = len(sheet_changes)
    if status == "modified" and not sheet_changes:
        view["status"] = "unchanged"
    # aligned grid for side-by-side rendering
    (orows, ocols), (nrows, ncols) = _extent(o), _extent(n)
    view["rows"] = _aligned_axis(rmap, orows, nrows)
    view["cols"] = _aligned_axis(cmap, ocols, ncols)
    truncated = len(old_cells) + len(new_cells) > VIEW_CELL_LIMIT
    view["truncated"] = truncated
    lim = VIEW_CELL_LIMIT // 2
    view["old_cells"] = {a1(r, c): cell.to_view() for i, ((r, c), cell) in enumerate(old_cells.items()) if i < lim}
    view["new_cells"] = {a1(r, c): cell.to_view() for i, ((r, c), cell) in enumerate(new_cells.items()) if i < lim}
    view["merged"] = {"old": sorted(o.merged) if o else [], "new": sorted(n.merged) if n else []}
    view["hidden"] = {
        "old_rows": sorted(r for r, a in (o.rows if o else {}).items() if a.get("hidden") in ("1", "true")),
        "new_rows": sorted(r for r, a in (n.rows if n else {}).items() if a.get("hidden") in ("1", "true")),
        "old_cols": sorted(c for c, a in (o.cols if o else {}).items() if a.get("hidden") in ("1", "true")),
        "new_cols": sorted(c for c, a in (n.cols if n else {}).items() if a.get("hidden") in ("1", "true")),
    }
    return view


def _extent(s: Sheet | None) -> tuple[int, int]:
    """Rows/columns the viewer must show: cells plus merged ranges (whose
    covered cells usually hold no value)."""
    if s is None:
        return 0, 0
    mr = max((r for r, _ in s.cells), default=0)
    mc = max((c for _, c in s.cells), default=0)
    for rng in s.merged:
        try:
            _, _, r2, c2 = parse_range(rng)
        except ValueError:
            continue
        if r2 < 100_000 and c2 < 1_000:
            mr, mc = max(mr, r2), max(mc, c2)
    return mr, mc


def _axis_attr_diff(fd, sheet, axis, old: dict, new: dict, amap: AxisMap, owb, nwb, label):
    for i in sorted(set(old) | {amap.inverse_map(j) or -j for j in new}):
        if i < 0:   # new-only (inserted) index
            j = -i
            a, b = {}, norm_row_attrs(new.get(j), nwb)
        else:
            j = amap.map(i)
            if j is None:
                continue
            a, b = norm_row_attrs(old.get(i), owb), norm_row_attrs(new.get(j), nwb)
        if a == b:
            continue
        ha, hb = a.get("hidden") in ("1", "true"), b.get("hidden") in ("1", "true")
        if ha != hb:
            fd.add(Change(f"{axis}_hidden", CAT_STRUCTURE, axis, sheet, label(j), ha, hb, {},
                          f"{sheet}: {axis} {label(j)} {'hidden' if hb else 'unhidden'}"))
        rest_a = {k: v for k, v in a.items() if k != "hidden"}
        rest_b = {k: v for k, v in b.items() if k != "hidden"}
        if rest_a != rest_b:
            fd.add(Change(f"{axis}_format", CAT_FORMAT, axis, sheet, label(j), rest_a, rest_b, {},
                          f"{sheet}: {axis} {label(j)} size/format changed"))


def _aligned_axis(m: AxisMap, n_old: int, n_new: int, limit: int = 5000) -> list:
    """List of [old_index|None, new_index|None] in display order."""
    out = []
    if m.is_identity:
        # positional: a row beyond one version's last used row is just empty there,
        # not inserted (only a real alignment produces inserted/deleted rows)
        for i in range(1, min(max(n_old, n_new), limit) + 1):
            out.append([i, i])
        return out
    inserted = set(m.inserted)
    i, j = 1, 1
    while (i <= n_old or j <= n_new) and len(out) < limit:
        if j <= n_new and j in inserted:
            out.append([None, j])
            j += 1
        elif i <= n_old and m.map(i) is None:
            out.append([i, None])
            i += 1
        elif i <= n_old:
            out.append([i, m.map(i)])
            j = (m.map(i) or j) + 1
            i += 1
        else:
            out.append([None, j])
            j += 1
    return out
