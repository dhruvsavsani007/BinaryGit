"""Generic value-grid diff/merge shared by simple tabular plugins (CSV, legacy
Excel readers).  Cells are plain values keyed by (row, col)."""

from __future__ import annotations

from difflib import SequenceMatcher
from typing import Any

from binarygit.core.model import (CAT_ADDED, CAT_DELETED, CAT_MODIFIED, CAT_STRUCTURE, CHOICE_BASE, CHOICE_MANUAL,
                                  CHOICE_OURS, CHOICE_THEIRS, Change, Conflict, FileDiff, MergeNote)
from binarygit.formats.excel.align import AxisMap, _align
from binarygit.formats.excel.refs import ref as a1

Grid = dict[tuple[int, int], Any]


def grid_dims(g: Grid) -> tuple[int, int]:
    return max((r for r, _ in g), default=0), max((c for _, c in g), default=0)


def row_sigs(g: Grid) -> list[tuple]:
    nr, _ = grid_dims(g)
    rows: list[list] = [[] for _ in range(nr)]
    for (r, c), v in g.items():
        if v not in (None, ""):
            rows[r - 1].append((c, v))
    return [tuple(sorted(x)) for x in rows]


def align_rows(old: Grid, new: Grid) -> AxisMap:
    return _align(row_sigs(old), row_sigs(new))


def grid_view(name: str, old: Grid | None, new: Grid | None, rmap: AxisMap, status: str) -> dict:
    from binarygit.formats.excel.diff import _aligned_axis
    o, n = old or {}, new or {}
    no, nn = grid_dims(o), grid_dims(n)
    cols = AxisMap.identity(no[1], nn[1])
    return {
        "name": name, "old_name": name if old is not None else None, "new_name": name if new is not None else None,
        "status": status, "kind": "worksheet",
        "rows": _aligned_axis(rmap, no[0], nn[0]),
        "cols": _aligned_axis(cols, no[1], nn[1]),
        "old_cells": {a1(r, c): {"v": v, "t": "string" if isinstance(v, str) else "number"} for (r, c), v in o.items()},
        "new_cells": {a1(r, c): {"v": v, "t": "string" if isinstance(v, str) else "number"} for (r, c), v in n.items()},
        "merged": {"old": [], "new": []}, "hidden": {}, "truncated": False,
    }


def diff_grids(fd: FileDiff, sheet: str, old: Grid | None, new: Grid | None) -> dict:
    o, n = old or {}, new or {}
    rmap = align_rows(o, n) if old is not None and new is not None else AxisMap.identity(grid_dims(o)[0], grid_dims(n)[0])
    first = len(fd.changes)
    for r in rmap.inserted:
        fd.add(Change("row_inserted", CAT_STRUCTURE, "row", sheet, str(r), None, r, {}, f"{sheet}: row {r} inserted"))
    for r in rmap.deleted:
        fd.add(Change("row_deleted", CAT_STRUCTURE, "row", sheet, str(r), r, None, {}, f"{sheet}: row {r} deleted"))
    seen = set()
    for (r, c), v in o.items():
        nr = rmap.map(r)
        if nr is None:
            continue
        seen.add((nr, c))
        w = n.get((nr, c))
        if v != w:
            ref = a1(nr, c)
            if v in (None, ""):
                fd.add(Change("cell_added", CAT_ADDED, "cell", sheet, ref, None, w, {}, f"{sheet}!{ref} added"))
            elif w in (None, ""):
                fd.add(Change("cell_deleted", CAT_DELETED, "cell", sheet, ref, v, None, {}, f"{sheet}!{ref} cleared"))
            else:
                fd.add(Change("value_changed", CAT_MODIFIED, "cell", sheet, ref, v, w, {}, f"{sheet}!{ref} {v!r} -> {w!r}"))
    for (r, c), w in n.items():
        if (r, c) in seen or w in (None, ""):
            continue
        orr = rmap.inverse_map(r)
        if orr is not None and (orr, c) in o:
            continue
        fd.add(Change("cell_added", CAT_ADDED, "cell", sheet, a1(r, c), None, w, {}, f"{sheet}!{a1(r, c)} added"))
    status = "added" if old is None else "deleted" if new is None else ("modified" if len(fd.changes) > first else "unchanged")
    v = grid_view(sheet, old, new, rmap, status)
    v["change_count"] = len(fd.changes) - first
    return v


def merge_grids(base: Grid, ours: Grid, theirs: Grid, sheet: str, conflicts: list[Conflict], notes: list[MergeNote],
                out: Grid) -> bool:
    """Cell-level three-way merge with row alignment.  Returns False if both
    sides changed the row structure differently (caller must treat the whole
    grid as conflicting)."""
    rm_o, rm_t = align_rows(base, ours), align_rows(base, theirs)
    so, st = not rm_o.is_identity, not rm_t.is_identity
    if so and st and rm_o.signature() != rm_t.signature():
        return False
    T = "t" if st and not so else "o"
    rmT = rm_t if T == "t" else rm_o
    keys = set(base)
    for side, g, rm in (("o", ours, rm_o), ("t", theirs, rm_t)):
        for (r, c) in g:
            br = rm.inverse_map(r)
            if br is not None:
                keys.add((br, c))
            elif side == T:
                out[(r, c)] = g[(r, c)]
    for k in sorted(keys):
        ro, rt, rT = rm_o.map(k[0]), rm_t.map(k[0]), rmT.map(k[0])
        b = base.get(k)
        o = ours.get((ro, k[1])) if ro else None
        t = theirs.get((rt, k[1])) if rt else None
        if rT is None:
            n_val, n_pos = (t, rt) if T == "o" else (o, ro)
            if n_pos is not None and n_val != b:
                conflicts.append(Conflict(category="structure", sheet=sheet, ref=a1(k[0], k[1]),
                                          description=f"Row deleted on one branch but cell modified on the other",
                                          base=b, ours=o, theirs=t, options=[CHOICE_OURS, CHOICE_THEIRS]))
            continue
        pos = (rT, k[1])
        if o == t:
            val = o
        elif o == b:
            val = t
            notes.append(MergeNote("theirs", f"{sheet}!{a1(*pos)}: {b!r} -> {t!r}", sheet, a1(*pos)))
        elif t == b:
            val = o
        else:
            val = o
            c = Conflict(category="cell_value", sheet=sheet, ref=a1(*pos),
                         description=f"{sheet}!{a1(*pos)} changed differently on both branches",
                         base=b, ours=o, theirs=t, options=[CHOICE_OURS, CHOICE_THEIRS, CHOICE_BASE, CHOICE_MANUAL])

            def apply(ch, mv, pos=pos, b=b, o=o, t=t):
                v = {"ours": o, "theirs": t, "base": b}.get(ch, mv)
                if v in (None, ""):
                    out.pop(pos, None)
                else:
                    out[pos] = v
            c.apply = apply
            conflicts.append(c)
        if val not in (None, ""):
            out[pos] = val
        else:
            out.pop(pos, None)
    return True


def seq_ratio(a: list, b: list) -> float:
    return SequenceMatcher(None, a, b).ratio()
