"""History of one worksheet cell across commits ("blame" for a cell).

Walking back from a starting version, the cell is followed through row and
column insertions / deletions (the same alignment the diff uses), sheet
renames (sheets are matched by their stable ``sheetId``) and file renames
(``git log --follow``).  Every version in which the cell's value or formula
changed becomes one entry.  A formula only counts as changed when its
position-independent (R1C1) form changes, so formulas that merely shifted
because rows were inserted above are not reported.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Any

from binarygit.core.errors import BinaryGitError
from binarygit.formats.excel import formula as fx
from binarygit.formats.excel.align import align_sheets
from binarygit.formats.excel.model import Cell, Sheet, Workbook
from binarygit.formats.excel.parser import load_workbook
from binarygit.formats.excel.refs import parse_ref, ref as a1
from binarygit.git.repo import INDEX, WORKTREE, GitRepo

_CACHE: OrderedDict[tuple, Workbook] = OrderedDict()
_CACHE_SIZE = 6


def _load(key: tuple, data: bytes) -> Workbook:
    wb = _CACHE.get(key)
    if wb is None:
        wb = load_workbook(data, key[-1])
        _CACHE[key] = wb
        if len(_CACHE) > _CACHE_SIZE:
            _CACHE.popitem(last=False)
    else:
        _CACHE.move_to_end(key)
    return wb


def _content(cell: Cell | None) -> tuple | None:
    if cell is None or not cell.has_content:
        return None
    if cell.formula is not None:
        try:
            return ("f", fx.to_r1c1(cell.formula, cell.row, cell.col))
        except Exception:  # noqa: BLE001
            return ("f", cell.formula)
    return cell.content_key()


def _show(cell: Cell | None) -> dict:
    if cell is None or not cell.has_content:
        return {"value": None, "formula": None, "type": "empty"}
    return {"value": cell.value if not isinstance(cell.value, (bytes, bytearray)) else str(cell.value),
            "formula": ("=" + cell.formula) if cell.formula is not None else None, "type": cell.vtype}


def _find_sheet(wb: Workbook, sheet_id: str | None, name: str) -> Sheet | None:
    if sheet_id:
        for s in wb.sheets:
            if s.sheet_id == sheet_id:
                return s
    return wb.sheet(name)


def cell_history(repo: GitRepo, path: str, sheet: str, ref: str, start: str = WORKTREE, limit: int = 25) -> dict:
    pos = parse_ref(ref)
    if pos is None:
        raise BinaryGitError(f"{ref!r} is not a cell reference")
    r, c = pos
    limit = max(1, min(int(limit), 200))
    versions: list[dict[str, Any]] = []
    head_data = repo.read("HEAD", path) if repo.head() else None
    if start in (WORKTREE, INDEX):
        data = repo.read(start, path)
        if data is None:
            raise BinaryGitError(f"{path} does not exist in the {start.lower()}")
        if data != head_data:
            versions.append({"label": "Working tree" if start == WORKTREE else "Staged", "rev": start, "path": path,
                             "data": data, "commit": None})
        start_rev = "HEAD"
    else:
        start_rev = start
    commits = repo.log(path, start_rev, limit=limit + 1, follow=True) if repo.head() else []
    more = len(commits) > limit
    commits = commits[:limit]
    for cm in commits:
        versions.append({"label": cm.short, "rev": cm.sha, "path": cm.path or path, "data": None,
                         "commit": {"sha": cm.sha, "short": cm.short, "author": cm.author, "date": cm.date, "subject": cm.subject}})
    if not versions:
        raise BinaryGitError(f"{path} has no history")

    def wb_of(v: dict) -> Workbook | None:
        if v["data"] is None:
            v["data"] = repo.read(v["rev"], v["path"])
        if v["data"] is None:
            return None
        return _load((str(repo.root), v["rev"], v["path"]), v["data"])

    wb = wb_of(versions[0])
    if wb is None:
        raise BinaryGitError(f"cannot read {path}")
    sh = wb.sheet(sheet)
    if sh is None:
        raise BinaryGitError(f"sheet {sheet!r} does not exist in {versions[0]['label']}")
    entries: list[dict] = []
    cur_cell = sh.cells.get((r, c))
    reached_start = False
    for i, v in enumerate(versions):
        older = versions[i + 1] if i + 1 < len(versions) else None
        here = {"version": v["label"], "commit": v["commit"], "path": v["path"], "sheet": sh.name, "ref": a1(r, c),
                **_show(cur_cell)}
        if older is None:
            # oldest version we looked at: either the file's first commit or the limit
            here["kind"] = "created" if not more and _content(cur_cell) is not None else ("present" if _content(cur_cell) is not None else "empty")
            entries.append(here)
            reached_start = not more
            break
        owb = wb_of(older)
        osh = _find_sheet(owb, sh.sheet_id, sh.name) if owb is not None else None
        if osh is None:
            here["kind"] = "created"
            here["note"] = "the sheet was added in this version"
            entries.append(here)
            reached_start = True
            break
        rmap, cmap = align_sheets(osh.cells, sh.cells)
        orow, ocol = rmap.inverse_map(r), cmap.inverse_map(c)
        if orow is None or ocol is None:
            here["kind"] = "created" if _content(cur_cell) is not None else "empty"
            here["note"] = "the row was inserted in this version" if orow is None else "the column was inserted in this version"
            entries.append(here)
            reached_start = True
            break
        old_cell = osh.cells.get((orow, ocol))
        moved = (orow, ocol) != (r, c) or osh.name != sh.name or older["path"] != v["path"]
        if _content(old_cell) != _content(cur_cell):
            here["kind"] = "changed" if _content(old_cell) is not None and _content(cur_cell) is not None else (
                "cleared" if _content(cur_cell) is None else "created")
            here["before"] = _show(old_cell)
            if moved:
                here["moved_from"] = f"{osh.name}!{a1(orow, ocol)}"
            entries.append(here)
        elif moved:
            here["kind"] = "moved"
            here["moved_from"] = f"{osh.name}!{a1(orow, ocol)}"
            entries.append(here)
        sh, r, c, cur_cell = osh, orow, ocol, old_cell
    return {"path": path, "sheet": sheet, "ref": ref.upper(), "start": start, "entries": entries,
            "complete": reached_start, "limit": limit}
