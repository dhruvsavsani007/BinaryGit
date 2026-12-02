"""Diff of keyed tables (SQLite tables, Parquet files): rows are matched by
key, columns by name.  Produces Changes and a grid view compatible with the
Excel / CSV viewer.  For big tables the view keeps only changed rows (plus a
little context) so the payload stays small; every change is still listed."""

from __future__ import annotations

import hashlib
from typing import Any

from binarygit.core.model import CAT_ADDED, CAT_DELETED, CAT_MODIFIED, CAT_STRUCTURE, Change, FileDiff
from binarygit.formats.excel.refs import ref as a1

VIEW_CONTEXT = 2
VIEW_HEAD_ROWS = 30
MAX_VIEW_ROWS = 3000
MAX_CHANGES = 20_000


def show(v: Any) -> Any:
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        return f"<blob {len(b)} bytes {hashlib.sha1(b).hexdigest()[:8]}>"
    if isinstance(v, float) and v != v:
        return "NaN"
    if v is None or isinstance(v, (int, float, str, bool)):
        return v
    return str(v)


def fmt_key(key: tuple) -> str:
    return ", ".join(str(show(k)) for k in key)


def _cell(v: Any) -> dict:
    s = show(v)
    return {"v": s, "t": "number" if isinstance(s, (int, float)) and not isinstance(s, bool) else
            "bool" if isinstance(s, bool) else "string" if s is not None else "empty"}


def diff_table(fd: FileDiff, name: str, old_cols: list[str] | None, old_rows: dict[tuple, tuple] | None,
               new_cols: list[str] | None, new_rows: dict[tuple, tuple] | None, key_desc: str = "key",
               order_old: list[tuple] | None = None, order_new: list[tuple] | None = None) -> dict:
    """Compare one table.  ``*_rows`` map key -> values (in ``*_cols`` order);
    ``order_*`` give the display order of keys (default: sorted)."""
    oc, nc = old_cols or [], new_cols or []
    orows, nrows = old_rows or {}, new_rows or {}
    first = len(fd.changes)
    if old_cols is None or new_cols is None:
        status = "added" if old_cols is None else "deleted"
        fd.add(Change("table_" + status, CAT_ADDED if status == "added" else CAT_DELETED, "sheet", name, None, None, None,
                      {"rows": len(nrows or orows)}, f"Table {name} {status} ({len(nrows or orows)} rows)"))
    else:
        for c in oc:
            if c not in nc:
                fd.add(Change("column_removed", CAT_STRUCTURE, "column", name, c, c, None, {}, f"{name}: column {c} removed"))
        for c in nc:
            if c not in oc:
                fd.add(Change("column_added", CAT_STRUCTURE, "column", name, c, None, c, {}, f"{name}: column {c} added"))
    # display order and positions
    ko = order_old if order_old is not None else _sorted(orows)
    kn = order_new if order_new is not None else _sorted(nrows)
    pos_o = {k: i + 2 for i, k in enumerate(ko)}       # row 1 = column names
    pos_n = {k: i + 2 for i, k in enumerate(kn)}
    cols = list(nc) + [c for c in oc if c not in nc]
    ci_o = {c: i for i, c in enumerate(oc)}
    ci_n = {c: i for i, c in enumerate(nc)}
    col_pos_o = {c: i + 1 for i, c in enumerate(oc)}
    col_pos_n = {c: i + 1 for i, c in enumerate(nc)}
    changed_o: set[int] = set()
    changed_n: set[int] = set()
    truncated = False
    if old_cols is not None and new_cols is not None:
        for k in kn:
            if len(fd.changes) - first >= MAX_CHANGES:
                truncated = True
                break
            if k not in orows:
                fd.add(Change("row_inserted", CAT_ADDED, "row", name, str(pos_n[k]), None, [show(v) for v in nrows[k]],
                              {"key": fmt_key(k)}, f"{name}: row {key_desc}={fmt_key(k)} added"))
                changed_n.add(pos_n[k])
                continue
            ov, nv = orows[k], nrows[k]
            if ov == nv and oc == nc:
                continue
            for c in nc:
                if c not in ci_o:
                    continue
                a, b = ov[ci_o[c]], nv[ci_n[c]]
                if a == b and type(a) is type(b):
                    continue
                if a == b and isinstance(a, (int, float)) and isinstance(b, (int, float)):
                    continue
                ref = a1(pos_n[k], col_pos_n[c])
                fd.add(Change("value_changed", CAT_MODIFIED, "cell", name, ref, show(a), show(b),
                              {"key": fmt_key(k), "column": c},
                              f"{name}[{key_desc}={fmt_key(k)}].{c}: {_short(a)} → {_short(b)}"))
                changed_n.add(pos_n[k])
                changed_o.add(pos_o[k])
        for k in ko:
            if k not in nrows:
                if len(fd.changes) - first >= MAX_CHANGES:
                    truncated = True
                    break
                fd.add(Change("row_deleted", CAT_DELETED, "row", name, str(pos_o[k]), [show(v) for v in orows[k]], None,
                              {"key": fmt_key(k)}, f"{name}: row {key_desc}={fmt_key(k)} removed"))
                changed_o.add(pos_o[k])
    if truncated:
        fd.warnings.append(f"{name}: more than {MAX_CHANGES} changes; the list is truncated")
    # ---- grid view ----------------------------------------------------------
    rows_axis: list[list[int | None]] = [[1 if old_cols is not None else None, 1 if new_cols is not None else None]]
    merged_order = _merge_orders(ko, kn, orows, nrows)
    keep_all = len(merged_order) <= MAX_VIEW_ROWS
    for idx, k in enumerate(merged_order):
        po, pn = pos_o.get(k) if k in orows else None, pos_n.get(k) if k in nrows else None
        if not keep_all:
            near = idx < VIEW_HEAD_ROWS or (po in changed_o) or (pn in changed_n)
            if not near:
                # context rows next to a change
                near = any((pos_n.get(x) in changed_n) or (pos_o.get(x) in changed_o)
                           for x in merged_order[max(0, idx - VIEW_CONTEXT): idx + VIEW_CONTEXT + 1])
            if not near:
                continue
        rows_axis.append([po, pn])
    cols_axis = []
    for c in cols:
        cols_axis.append([col_pos_o.get(c), col_pos_n.get(c)])
    old_cells: dict[str, dict] = {}
    new_cells: dict[str, dict] = {}
    for c in oc:
        old_cells[a1(1, col_pos_o[c])] = {"v": c, "t": "string", "s": {"b": True}}
    for c in nc:
        new_cells[a1(1, col_pos_n[c])] = {"v": c, "t": "string", "s": {"b": True}}
    by_pos_o = {p: k for k, p in pos_o.items()}
    by_pos_n = {p: k for k, p in pos_n.items()}
    for po, pn in rows_axis[1:]:
        if po is not None:
            vals = orows[by_pos_o[po]]
            for c, i in ci_o.items():
                if vals[i] is not None:
                    old_cells[a1(po, col_pos_o[c])] = _cell(vals[i])
        if pn is not None:
            vals = nrows[by_pos_n[pn]]
            for c, i in ci_n.items():
                if vals[i] is not None:
                    new_cells[a1(pn, col_pos_n[c])] = _cell(vals[i])
    status = ("added" if old_cols is None else "deleted" if new_cols is None
              else "modified" if len(fd.changes) > first else "unchanged")
    return {"name": name, "old_name": name if old_cols is not None else None,
            "new_name": name if new_cols is not None else None, "status": status, "kind": "table",
            "rows": rows_axis, "cols": cols_axis, "old_cells": old_cells, "new_cells": new_cells,
            "merged": {"old": [], "new": []}, "hidden": {}, "truncated": not keep_all,
            "change_count": len(fd.changes) - first}


def _sorted(rows: dict) -> list[tuple]:
    try:
        return sorted(rows)
    except TypeError:
        return sorted(rows, key=lambda k: tuple((type(x).__name__, str(x)) for x in k))


def _merge_orders(ko: list, kn: list, orows: dict, nrows: dict) -> list:
    """Display order: new order, with removed rows placed after their old predecessor."""
    out = list(kn)
    if not any(k not in nrows for k in ko):
        return out
    result: list = []
    inserted_after: dict = {}
    prev = None
    for k in ko:
        if k in nrows:
            prev = k
        else:
            inserted_after.setdefault(prev, []).append(k)
    result.extend(inserted_after.get(None, []))
    for k in out:
        result.append(k)
        result.extend(inserted_after.get(k, []))
    return result


def _short(v: Any) -> str:
    s = repr(show(v))
    return s if len(s) <= 40 else s[:37] + "…"
