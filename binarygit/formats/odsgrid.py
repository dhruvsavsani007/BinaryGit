"""Row and column alignment for LibreOffice spreadsheets (.ods).

A sheet (``table:table``) changed on both branches is merged as a grid, with
the same engine as Excel workbooks:

1. Every version is expanded into rows x columns.  LibreOffice compresses
   identical neighbours (``number-rows-repeated`` / ``number-columns-repeated``)
   and pads every sheet to its full size with one huge repeated empty row and
   cell; those padding tails are kept aside.
2. Rows and columns are aligned base -> ours and base -> theirs
   (``excel.align.align_sheets``), and the two alignments are combined into
   one output layout (``excel.space.combine_axis``): rows or columns inserted
   or deleted on one branch shift the other branch's cells with them.
3. Cells are merged one by one in output coordinates.  Formulas are
   translated into output coordinates first (``[.A5]`` becomes ``[.A6]`` when
   the other branch inserted a row above), so a formula only one branch
   changed is not a conflict, and a formula theirs added still points at the
   right cells after ours inserted rows.
4. The merged grid is written back compressed, with the padding tails.

Sheets that use row groups, header rows or column groups, or that have
large repeated blocks in the middle of the data, are left to the generic
element merge (``None``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from binarygit.core.model import CHOICE_BASE, CHOICE_MANUAL, CHOICE_OURS, CHOICE_THEIRS, Conflict, MergeNote
from binarygit.core.xmltree import XNode
from binarygit.formats.excel.align import AxisMap, align_sheets
from binarygit.formats.excel.refs import col_index, col_letter, ref as a1
from binarygit.formats.excel.space import combine_axis
from binarygit.formats.odfwords import canon

ROW, COL = "table:table-row", "table:table-column"
CELLS = ("table:table-cell", "table:covered-table-cell")
ROWS_REP, COLS_REP = "table:number-rows-repeated", "table:number-columns-repeated"
GROUPS = {"table:table-header-rows", "table:table-rows", "table:table-row-group", "table:table-columns",
          "table:table-header-columns", "table:table-column-group"}
BIG = 1000                 # a repeat larger than this is padding up to the sheet's full size
MAX_CELLS = 3_000_000


def _rep(n: XNode, attr: str) -> int:
    try:
        return max(1, int(n.attrs.get(attr, "1") or 1))
    except ValueError:
        return 1


def _bare(n: XNode, attr: str) -> XNode:
    """A copy of a row / column / cell without its repeat count."""
    c = n.copy()
    c.attrs.pop(attr, None)
    c.tail = ""
    return c


def _blank(n: XNode | None) -> bool:
    return n is None or (n.tag == "table:table-cell" and not n.attrs and not n.kids() and not (n.text or "").strip())


def _empty_cell_el(c: XNode) -> bool:
    return not c.kids() and not (c.text or "").strip() and not (c.attrs.keys() - {COLS_REP, "table:style-name"})


@dataclass
class Row:
    tmpl: XNode                         # the row element without cells
    cells: list                         # XNode | None per column
    tail: list = field(default_factory=list)    # padding cells (the first one is the huge repeat)
    used: int = 0                       # columns before the padding


@dataclass
class Grid:
    cols: list[XNode] = field(default_factory=list)
    col_tail: list = field(default_factory=list)
    rows: list[Row] = field(default_factory=list)
    row_tail: list = field(default_factory=list)


def _split(nodes: list[XNode], attr: str, blank: Callable[[XNode], bool]) -> tuple[list, list] | None:
    """(data, padding): padding starts at the first huge repeat and must be empty."""
    i = next((k for k, n in enumerate(nodes) if _rep(n, attr) > BIG), len(nodes))
    tail = nodes[i:]
    if not all(blank(n) for n in tail):
        return None
    out = []
    for n in tail:
        c = n.copy()
        c.tail = ""
        out.append(c)
    return nodes[:i], out


def _tail_out(tail: list[XNode], attr: str, delta: int) -> list[XNode]:
    """The padding again, its first block shortened by the ``delta`` rows /
    columns the merge added (so the sheet keeps its size)."""
    out = [n.copy() for n in tail]
    if out:
        out[0].attrs[attr] = str(max(1, _rep(out[0], attr) - delta))
    return out


def expand(table: XNode) -> Grid | None:
    g = Grid()
    kids = [c for c in table.kids() if c.kind == "el"]
    if any(c.tag in GROUPS for c in kids):
        return None
    sp = _split([c for c in kids if c.tag == COL], COLS_REP, lambda n: True)
    if sp is None:
        return None
    for c in sp[0]:
        g.cols += [_bare(c, COLS_REP)] * _rep(c, COLS_REP)
    g.col_tail = sp[1]
    rows = [c for c in kids if c.tag == ROW]
    if any(c.kind == "el" and c.tag not in CELLS for r in rows for c in r.kids()):
        return None
    sp = _split(rows, ROWS_REP, lambda r: all(c.kind != "el" or _empty_cell_el(c) for c in r.kids()))
    if sp is None:
        return None
    g.row_tail = sp[1]
    n_cells = 0
    for r in sp[0]:
        k = _rep(r, ROWS_REP)
        cells = [c for c in r.kids() if c.kind == "el"]
        csp = _split(cells, COLS_REP, _empty_cell_el)
        if csp is None:
            return None
        row = Row(XNode("el", ROW, {a: v for a, v in r.attrs.items() if a != ROWS_REP}), [], csp[1])
        for c in csp[0]:
            b = _bare(c, COLS_REP)
            row.cells += [None if _blank(b) else b] * _rep(c, COLS_REP)
        row.used = len(row.cells)
        while row.cells and row.cells[-1] is None:
            row.cells.pop()
        n_cells += k * len(row.cells)
        if n_cells > MAX_CELLS:
            return None
        g.rows += [row] * k
    return g


# --------------------------------------------------------------------------- alignment

_REFS = re.compile(r"\[[^\[\]]*\]")


class _Sig:
    __slots__ = ("formula", "key")

    def __init__(self, key):
        self.formula = None
        self.key = key

    def content_key(self):
        return self.key


def _signatures(g: Grid, value: Callable[[XNode], object]) -> dict:
    out = {}
    for r, row in enumerate(g.rows, 1):
        for c, cell in enumerate(row.cells, 1):
            if cell is None:
                continue
            f = cell.attrs.get("table:formula")
            if f:
                out[(r, c)] = _Sig(("f", _REFS.sub("§", f)))
            else:
                v = value(cell)
                if v not in (None, ""):
                    out[(r, c)] = _Sig(("v", repr(v)))
                else:
                    # shapes, charts and comments anchored in an empty cell
                    objs = tuple((x.tag, x.attrs.get("draw:name", "")) for x in cell.kids()
                                 if x.kind == "el" and x.tag != "text:p")
                    if objs:
                        out[(r, c)] = _Sig(("x", objs))
    return out


# --------------------------------------------------------------------------- formulas

_TOKENS = re.compile(r'"(?:[^"]|"")*"|\[[^\[\]]*\]')
_PART = re.compile(r"^(?P<sheet>\$?(?:'(?:[^']|'')*'|[^.'\[\]]+))?\.(?P<cd>\$?)(?P<col>[A-Za-z]{1,3})(?P<rd>\$?)(?P<row>\d+)$")


def _sheet_name(s: str) -> str:
    s = s.lstrip("$")
    if s.startswith("'") and s.endswith("'"):
        s = s[1:-1].replace("''", "'")
    return s


class _Deleted(Exception):
    pass


def _map_index(m: AxisMap, i: int, limit: int, direction: int) -> int:
    """Index i through m; a deleted index moves to its nearest surviving
    neighbour in ``direction`` (range ends), or fails (direction 0)."""
    j = m.map(i)
    if j is not None:
        return j
    if direction == 0:
        raise _Deleted
    k = i + direction
    while 1 <= k <= limit:
        j = m.map(k)
        if j is not None:
            return j
        k += direction
    raise _Deleted


def translate(formula: str, sheet: str, maps: dict[str, tuple[AxisMap, AxisMap]]) -> str | None:
    """The formula with every cell reference moved through ``maps``
    ({sheet name: (row map, column map)}); None if a single cell it refers to
    was deleted."""
    if not any(not (r.is_identity and c.is_identity) for r, c in maps.values()):
        return formula

    def one(tok: re.Match) -> str:
        t = tok.group(0)
        if t.startswith('"'):
            return t
        inner = t[1:-1]
        parts = inner.split(":")
        if len(parts) > 2:
            return t
        ms = [_PART.match(p) for p in parts]
        if not all(ms):
            return t
        cur = sheet
        out = []
        for k, m in enumerate(ms):
            if m.group("sheet"):
                cur = _sheet_name(m.group("sheet"))
            mp = maps.get(cur)
            if mp is None:
                out.append(parts[k])
                continue
            rm, cm = mp
            r, c = int(m.group("row")), col_index(m.group("col").upper())
            d = 0 if len(parts) == 1 else (1 if k == 0 else -1)
            nr = _map_index(rm, r, max(rm.n_old, r), d)
            nc = _map_index(cm, c, max(cm.n_old, c), d)
            out.append(f"{m.group('sheet') or ''}.{m.group('cd')}{col_letter(nc)}{m.group('rd')}{nr}")
        return "[" + ":".join(out) + "]"

    try:
        return _TOKENS.sub(one, formula)
    except _Deleted:
        return None


# --------------------------------------------------------------------------- merge

@dataclass
class SheetPlan:
    """One sheet merged as a grid: the new column and row elements."""
    name: str
    cols: list[XNode]
    rows: list[XNode]
    notes: list[MergeNote]
    conflicts: list[Conflict]


class GridMerge:
    """All sheets of one .ods content.xml merged on aligned grids."""

    def __init__(self, ignore: Callable[[str], bool], value: Callable[[XNode], object]):
        self.ign = ignore
        self.value = value
        self.taken: dict[str, int] = {}
        self.recalc = False

    def key(self, n: XNode | None) -> str:
        return "" if n is None else canon(n, self.ign)

    def plan(self, names: list[str], tb: dict[str, XNode], to: dict[str, XNode], tt: dict[str, XNode],
             changed_o: set[str], changed_t: set[str]) -> dict[str, SheetPlan]:
        """Grid merges for the sheets both branches changed - and, when rows or
        columns moved anywhere, for every changed sheet (its formulas may point
        at the moved cells)."""
        grids, spaces = {}, {}
        for n in names:
            if n not in changed_o and n not in changed_t:
                continue
            gs = [expand(x[n]) for x in (tb, to, tt)]
            if any(g is None for g in gs):
                continue
            gb, go, gt = gs
            sb, so, st = (_signatures(g, self.value) for g in gs)
            rm_o, cm_o = align_sheets(sb, so, same=n not in changed_o)
            rm_t, cm_t = align_sheets(sb, st, same=n not in changed_t)
            rows, cols = combine_axis(rm_o, rm_t, self._same(go, gt, 0)), combine_axis(cm_o, cm_t, self._same(go, gt, 1))
            if rows.conflicting_gaps or cols.conflicting_gaps:
                continue                          # both inserted at the same place: element merge decides
            if self._deleted_but_changed(gb, go, gt, rm_o, cm_o, rm_t, cm_t):
                continue                          # element merge reports it as a conflict
            grids[n], spaces[n] = gs, (rows, cols)
        moved = any(not (sp[0].b2out.is_identity and sp[1].b2out.is_identity) for sp in spaces.values())
        targets = [n for n in spaces if moved or (n in changed_o and n in changed_t)]
        # formula translation needs every sheet's maps, including sheets merged the generic way
        ident = (AxisMap.identity(0), AxisMap.identity(0))
        to_out = {s: {n: ((sp[0].b2out, sp[1].b2out) if s == "b" else (sp[0].o2out, sp[1].o2out) if s == "o"
                          else (sp[0].t2out, sp[1].t2out)) for n, sp in spaces.items()} for s in "bot"}
        for s in "bot":
            for n in names:
                to_out[s].setdefault(n, ident)
        return {n: self._sheet(n, *grids[n], *spaces[n], to_out) for n in targets}

    def _cell_at(self, g: Grid, r: int | None, c: int | None) -> str:
        if r is None or c is None or r > len(g.rows) or c > len(g.rows[r - 1].cells):
            return ""
        return self.key(_uncached(g.rows[r - 1].cells[c - 1]))

    def _deleted_but_changed(self, gb: Grid, go: Grid, gt: Grid, rm_o, cm_o, rm_t, cm_t) -> bool:
        """A row or column one branch deleted in which the other changed a cell."""
        width = max([len(r.cells) for r in gb.rows] + [0])
        for (rd, cd), (rk, ck), g in (((rm_o, cm_o), (rm_t, cm_t), gt), ((rm_t, cm_t), (rm_o, cm_o), go)):
            for i in rd.deleted:
                j = rk.map(i)
                if j is not None and any(self._cell_at(gb, i, c) != self._cell_at(g, j, ck.map(c))
                                         for c in range(1, width + 1) if ck.map(c) is not None):
                    return True
            for c in cd.deleted:
                k = ck.map(c)
                if k is not None and any(self._cell_at(gb, r, c) != self._cell_at(g, rk.map(r), k)
                                         for r in range(1, len(gb.rows) + 1) if rk.map(r) is not None):
                    return True
        return False

    def _same(self, go: Grid, gt: Grid, axis: int):
        def same(oi: list[int], ti: list[int]) -> bool:
            if len(oi) != len(ti):
                return False
            if axis == 0:
                return all(self._row_key(go.rows[a - 1]) == self._row_key(gt.rows[b - 1])
                           for a, b in zip(oi, ti, strict=True) if a <= len(go.rows) and b <= len(gt.rows))
            return all(self.key(go.cols[a - 1] if a <= len(go.cols) else None) ==
                       self.key(gt.cols[b - 1] if b <= len(gt.cols) else None) for a, b in zip(oi, ti, strict=True))
        return same

    def _row_key(self, r: Row) -> tuple:
        return (self.key(r.tmpl),) + tuple(self.key(c) for c in r.cells)

    def _sheet(self, name: str, gb: Grid, go: Grid, gt: Grid, rows, cols, to_out) -> SheetPlan:
        plan = SheetPlan(name, [], [], [], [])
        sides = (("b", gb, rows.b2out, cols.b2out), ("o", go, rows.o2out, cols.o2out), ("t", gt, rows.t2out, cols.t2out))

        def extent(n: int, m: AxisMap) -> int:
            return max((j for j in (m.map(i) for i in range(1, n + 1)) if j is not None), default=0)
        n_rows = max(extent(len(g.rows), rm) for _, g, rm, _ in sides)
        width = max(extent(max((len(r.cells) for r in g.rows), default=0), cm) for _, g, _, cm in sides)
        n_cols = max([width] + [extent(len(g.cols), cm) for _, g, _, cm in sides])

        def back(m: AxisMap, j: int, n: int) -> int | None:
            i = m.inverse_map(j)
            return i if i is not None and 1 <= i <= n else None
        widths = [max([len(g.cols)] + [len(r.cells) for r in g.rows]) for _, g, _, _ in sides]
        col_src = [[back(cm, c, w) for (_, _, _, cm), w in zip(sides, widths, strict=True)]
                   for c in range(1, max(n_cols, width) + 1)]

        # columns
        for c in range(1, n_cols + 1):
            src = [g.cols[i - 1] if i is not None and i <= len(g.cols) else None
                   for (_, g, _, _), i in zip(sides, col_src[c - 1], strict=True)]
            plan.cols.append(self._attrs3(*src, COL) or XNode("el", COL))
        plan.cols = _compress(plan.cols, COLS_REP, self.key, set())
        src = go if go.col_tail else gt
        plan.cols += _tail_out(src.col_tail, COLS_REP, n_cols - len(src.cols))

        # rows and cells
        unique: set[int] = set()
        out_rows: list[XNode] = []
        for r in range(1, n_rows + 1):
            rs = [back(rm, r, len(g.rows)) for _, g, rm, _ in sides]
            srows = [g.rows[i - 1] if i is not None else None for (_, g, _, _), i in zip(sides, rs, strict=True)]
            tmpl = self._attrs3(*(x.tmpl if x is not None else None for x in srows), ROW) or XNode("el", ROW)
            cells: list[XNode | None] = []
            for c in range(1, width + 1):
                vals = []
                for (_s, _g, _, _), row, ci in zip(sides, srows, col_src[c - 1], strict=True):
                    vals.append(row.cells[ci - 1] if row is not None and ci is not None and ci <= len(row.cells) else None)
                cells.append(self._cell(name, r, c, *vals, to_out, plan, unique))
            while cells and cells[-1] is None:
                cells.pop()
            row = tmpl
            for n_ in _compress([x if x is not None else _empty_cell() for x in cells], COLS_REP, self.key, unique):
                row.children.append(n_)
            src = next((x for x in (srows[1], srows[2], srows[0]) if x is not None and x.tail), None)
            if src is not None:
                row.children += _tail_out(src.tail, COLS_REP, len(cells) - src.used)
            row.empty = not row.children
            if any(id(x) in unique for x in row.children):
                unique.add(id(row))
            out_rows.append(row)
        plan.rows = _compress(out_rows, ROWS_REP, self.key, unique)
        if self.taken.get(name):
            plan.notes.append(MergeNote("theirs", f"{name}: took {self.taken[name]} cell change(s) from theirs", name))
        moved = [d for d, sp in (("rows", rows), ("columns", cols)) if not sp.b2out.is_identity]
        if moved:
            plan.notes.append(MergeNote("both", f"{name}: {' and '.join(moved)} inserted or deleted on one branch "
                                                f"moved the other branch's cells and formulas with them", name))
        src = go if go.row_tail else gt
        plan.rows += _tail_out(src.row_tail, ROWS_REP, n_rows - len(src.rows))
        return plan

    def _attrs3(self, b: XNode | None, o: XNode | None, t: XNode | None, tag: str) -> XNode | None:
        """Row / column element: attributes merged one by one (ours wins a clash)."""
        if o is None and t is None:
            return b.copy() if b is not None else None
        if o is None or t is None:
            x = o if o is not None else t
            return XNode("el", tag, dict(x.attrs))
        bb = b.attrs if b is not None else {}
        out = {}
        for k in list(o.attrs) + [k for k in t.attrs if k not in o.attrs]:
            bv, ov, tv = bb.get(k), o.attrs.get(k), t.attrs.get(k)
            v = tv if ov == bv else ov
            if v is not None:
                out[k] = v
        return XNode("el", tag, out)

    def _cell(self, sheet: str, r: int, c: int, b, o, t, to_out, plan: SheetPlan, unique: set) -> XNode | None:
        if b is None and o is None and t is None:
            return None
        vb, vo, vt = (self._moved(x, sheet, to_out[s]) for x, s in ((b, "b"), (o, "o"), (t, "t")))
        # a formula's cached result is derived data, not an edit
        kb, ko, kt = (self.key(_rounded(_uncached(x))) if x is not False else "#deleted" for x in (vb, vo, vt))
        if ko == kt or kt == kb:
            if vo is not False:
                return self._fresh(vo, vo, vt)
        elif ko == kb and vt is not False:
            self.taken[sheet] = self.taken.get(sheet, 0) + 1
            return self._fresh(vt, vo, vt)
        # conflict: ours stays until resolved
        slot = (vo.copy() if vo not in (None, False) else _empty_cell())
        unique.add(id(slot))
        val = self.value
        desc = (f"Cell {a1(r, c)} changed differently on both branches" if False not in (vo, vt)
                else f"Cell {a1(r, c)}: a formula refers to a row or column the other branch deleted")
        choices = {CHOICE_OURS: o, CHOICE_THEIRS: t, CHOICE_BASE: b}

        def show(x):
            if x is None:
                return None
            return x.attrs.get("table:formula") or val(x)

        def apply(ch, mv, slot=slot, choices=choices, keep=o):
            if ch == CHOICE_MANUAL:
                src = _typed_cell(keep, mv or "")
            else:
                src = choices.get(ch)
                src = src.copy() if src is not None else _empty_cell()
            slot.attrs, slot.children, slot.text, slot.empty = dict(src.attrs), src.children, src.text, src.empty
            slot.slots = None
        plan.conflicts.append(Conflict(category="cell", description=desc, sheet=sheet, ref=a1(r, c),
                                       base=show(b), ours=show(o), theirs=show(t),
                                       options=[CHOICE_OURS, CHOICE_THEIRS] + ([CHOICE_BASE] if b is not None else [])
                                       + [CHOICE_MANUAL], apply=apply))
        return slot

    def _fresh(self, x: XNode | None, o, t) -> XNode | None:
        """A formula cell whose result ours and theirs computed differently
        loses its cached result: LibreOffice calculates it when it opens the file."""
        if x is None or "table:formula" not in x.attrs or o in (None, False) or t in (None, False):
            return x
        if self.key(o) == self.key(t) or "table:formula" not in o.attrs or "table:formula" not in t.attrs:
            return x
        self.recalc = True
        return _uncached(x)

    def _moved(self, x: XNode | None, sheet: str, maps) -> XNode | None | bool:
        """The cell with its formula - and the cell addresses of shapes and
        charts anchored in it - in output coordinates (False: the formula
        refers to a deleted cell)."""
        if x is None:
            return None
        y = x
        f = x.attrs.get("table:formula")
        if f:
            nf = translate(f, sheet, maps)
            if nf is None:
                return False
            if nf != f:
                y = x.copy()
                y.attrs["table:formula"] = nf
        if any(c.kind == "el" and c.tag != "text:p" for c in x.kids()) and                 any(ADDRESS_ATTRS & n.attrs.keys() for n in x.iter()):
            y = x.copy() if y is x else y
            for n in y.iter():
                for k in ADDRESS_ATTRS & n.attrs.keys():
                    n.attrs[k] = " ".join((translate("[" + a + "]", sheet, maps) or "[" + a + "]")[1:-1]
                                          for a in n.attrs[k].split())
        return y


CACHE_ATTRS = {"office:value", "office:date-value", "office:time-value", "office:boolean-value",
               "office:string-value", "office:currency", "office:value-type", "calcext:value-type"}


def _uncached(x: XNode | None) -> XNode | None:
    """A formula cell without its last calculated result."""
    if x is None or "table:formula" not in x.attrs:
        return x
    y = XNode("el", x.tag, {k: v for k, v in x.attrs.items() if k not in CACHE_ATTRS})
    y.children = [c for c in x.kids() if not (c.kind == "el" and c.tag == "text:p")]
    y.empty = not y.children
    return y


ADDRESS_ATTRS = {"table:end-cell-address", "draw:notify-on-update-of-ranges"}
GEOMETRY = {"svg:x", "svg:y", "svg:width", "svg:height", "table:end-x", "table:end-y"}
_LEN = re.compile(r"^(-?[\d.]+)(mm|cm|in|pt|pc|px)?$")
_MM = {"mm": 1.0, "cm": 10.0, "in": 25.4, "pt": 25.4 / 72, "pc": 25.4 / 6, "px": 25.4 / 96, None: 1.0}


def _rounded(x: XNode | None) -> XNode | None:
    """For comparing: shape positions and sizes in whole millimetres
    (LibreOffice moves shapes by hundredths of a millimetre on every save)."""
    if x is None or not any(c.kind == "el" and c.tag != "text:p" for c in x.kids()):
        return x
    y = x.copy()
    for n in y.iter():
        for k in GEOMETRY & n.attrs.keys():
            m = _LEN.match(n.attrs[k])
            if m:
                n.attrs[k] = f"{round(float(m.group(1)) * _MM[m.group(2)])}mm"
    return y


def _empty_cell() -> XNode:
    n = XNode("el", "table:table-cell")
    n.empty = True
    return n


def _typed_cell(like: XNode | None, value: str) -> XNode:
    n = XNode("el", "table:table-cell")
    if like is not None and "table:style-name" in like.attrs:
        n.attrs["table:style-name"] = like.attrs["table:style-name"]
    if value == "":
        n.empty = True
        return n
    try:
        float(value)
        n.attrs["office:value-type"] = "float"
        n.attrs["office:value"] = value
        n.attrs["calcext:value-type"] = "float"
    except ValueError:
        n.attrs["office:value-type"] = "string"
        n.attrs["calcext:value-type"] = "string"
    p = XNode("el", "text:p", {}, text=value)
    n.children.append(p)
    return n


def _compress(nodes: list[XNode], attr: str, key: Callable, unique: set) -> list[XNode]:
    """Consecutive identical elements written once with a repeat count."""
    out: list[XNode] = []
    prev_key = None
    for n in nodes:
        k = None if id(n) in unique else key(n)
        if k is not None and k == prev_key:
            last = out[-1]
            last.attrs[attr] = str(_rep(last, attr) + 1)
            continue
        c = n if id(n) in unique else n.copy()
        c.tail = ""
        if id(n) in unique:
            unique.add(id(c))
        out.append(c)
        prev_key = k
    return out
