"""Three-way workbook merge.

Algorithm (see docs/ARCHITECTURE.md for the long version)
---------------------------------------------------------
1. Parse base (common ancestor), ours and theirs into ``Workbook`` models.
2. Match sheets base<->ours and base<->theirs (names, then sheetId+content
   similarity to detect renames) and build sheet *triples*.
3. Per sheet triple:
   a. align rows/columns base->ours and base->theirs.  If both sides changed
      the structure differently -> one sheet-level "structure" conflict.
      Otherwise the side that changed structure (if any) defines the output
      coordinate space and the other side's edits are translated into it.
   b. merge every cell on two independent facets (content, style) with the
      classic rule: unchanged on one side -> take the other; changed on both
      identically -> take it; otherwise -> conflict.
   c. merge keyed collections (merged ranges, conditional formats, data
      validations, row/column attributes, protection) the same way.
   d. choose the XML skeleton (drawings, hyperlinks, page setup ...) from the
      side that changed it; changed on both -> conflict.
4. Merge sheet existence/name/visibility/order, defined names, workbook and
   document properties.
5. Merge every part we do not interpret (charts, images, VBA, pivots, themes,
   external links ...) at the part level.
6. Nothing is ever dropped silently: everything that cannot be combined becomes
   a ``Conflict`` the user must resolve; if no conflicts remain, the output is
   written by ``writer.py`` *on top of ours' package* and validated.
"""

from __future__ import annotations

import copy
import re

from dataclasses import dataclass, field
from typing import Any

from binarygit.core.model import (CHOICE_BASE, CHOICE_MANUAL, CHOICE_OURS, CHOICE_THEIRS, Conflict,
                                  MergeNote, MergeSession, ValidationReport)
from binarygit.core.opc import Package, build_rels, parse_rels
from binarygit.core.xmlutil import canon, parse_xml
from binarygit.formats.excel import anchors
from binarygit.formats.excel import formula as fx
from binarygit.formats.excel.align import AxisMap, align_sheets
from binarygit.formats.excel.space import SheetSpace, combine_axis
from binarygit.formats.excel.diff import describe_cell, match_sheets, part_kind
from binarygit.formats.excel.model import Cell, DefinedName, Hyperlink, RuleSet, Sheet, Workbook
from binarygit.formats.excel.parser import _VOLATILE_CORE, norm_row_attrs
from binarygit.formats.excel.refs import col_letter, parse_range, range_str, ranges_overlap, ref as a1
from binarygit.formats.excel.styles import style_delta

MAX_NOTES = 5000
FILTER_DB = "_xlnm._filterdatabase"
SIDES = ("o", "t")
SIDE_NAME = {"o": "ours", "t": "theirs", "b": "base", "m": "manual"}


@dataclass
class OutSheet:
    key: str
    name: str
    state: str
    template: Sheet                  # whose XML skeleton (and rels) is used
    ours_sheet: Sheet | None         # matching sheet in ours (part path / rId reuse)
    kind: str = "worksheet"
    merged: set[str] = field(default_factory=set)
    cond: dict[str, RuleSet] = field(default_factory=dict)
    dv: dict[str, RuleSet] = field(default_factory=dict)
    dv_attrs: dict = field(default_factory=dict)
    cols: dict[int, tuple[dict, Workbook]] = field(default_factory=dict)
    protection: dict | None = None
    hyperlinks: dict[str, Hyperlink] = field(default_factory=dict)
    autofilter: tuple | None = None      # (element, source workbook) or None
    removed: bool = False
    name_origin: str = "o"
    untouched: bool = False          # identical in base/ours/theirs: written back byte-for-byte
    _cells: dict | None = field(default=None, repr=False)
    _rows: dict | None = field(default=None, repr=False)
    _lazy: Sheet | None = field(default=None, repr=False)   # untouched: cells come from this sheet on demand

    def _ensure(self) -> None:
        if self._cells is None:
            s, self._lazy = self._lazy, None
            self._cells = dict(s.cells) if s is not None else {}
            self._rows = {k: (v, s.src) for k, v in s.rows.items()} if s is not None else {}

    @property
    def cells(self) -> dict[tuple[int, int], Cell]:
        self._ensure()
        return self._cells

    @cells.setter
    def cells(self, value: dict) -> None:
        self._ensure()
        self._cells = value

    @property
    def rows(self) -> dict[int, tuple[dict, Workbook]]:
        self._ensure()
        return self._rows

    @rows.setter
    def rows(self, value: dict) -> None:
        self._ensure()
        self._rows = value

    def assign_from(self, s: Sheet, origin: str, share: bool = False) -> None:
        """Replace all content with a whole sheet from one side.  ``share``
        reuses ours' cells without copying, and only when they are needed
        (untouched sheets are usually never parsed)."""
        self.template = s
        self.kind = s.kind
        self.untouched = share
        if share:
            self._cells = self._rows = None
            self._lazy = s
        else:
            self._lazy = None
            self._cells, self._rows = {}, {}
            self.cells = {}
            for k, c in s.cells.items():
                cc = c.clone()
                cc.origin = origin
                self.cells[k] = cc
        self.merged = set(s.merged)
        self.cond = dict(s.cond_formats)
        self.dv = dict(s.validations)
        self.dv_attrs = dict(s.dv_attrs)
        if not share:
            self.rows = {k: (v, s.src) for k, v in s.rows.items()}
        self.cols = {k: (v, s.src) for k, v in s.cols.items()}
        self.protection = s.protection
        self.hyperlinks = dict(s.hyperlinks)
        self.autofilter = (s.autofilter, s.src) if s.autofilter is not None else None


def _origin(cell: Cell | None) -> str | None:
    return cell.origin if cell is not None else None


def _with_origin(cell: Cell, origin: str, **kw) -> Cell:
    c = cell.clone(**kw)
    c.origin = origin
    return c


def parse_manual(text: str) -> tuple[Any, str, str | None]:
    """User input -> (value, vtype, formula)."""
    t = text.strip() if text is not None else ""
    if t.startswith("="):
        return None, "empty", t[1:]
    if t.upper() in ("TRUE", "FALSE"):
        return t.upper() == "TRUE", "bool", None
    if t == "":
        return None, "empty", None
    try:
        if t.lstrip("-").isdigit():
            return int(t), "number", None
        return float(t), "number", None
    except ValueError:
        return text, "string", None


class ExcelMergeSession(MergeSession):
    format = "excel"

    def __init__(self, base: Workbook | None, ours: Workbook, theirs: Workbook, path: str = "",
                 options: dict | None = None):
        super().__init__(path)
        self.opts = options or {}
        self.o = ours
        self.t = theirs
        self.b = base if base is not None else self._empty_like(ours)
        self.base_missing = base is None
        self.sheets: dict[str, OutSheet] = {}
        self.order: list[str] = []
        self.side_sheet: dict[str, dict[str, Sheet]] = {"b": {}, "o": {}, "t": {}}
        self.space: dict[str, SheetSpace] = {}     # sheets with rows/cols inserted or deleted
        self.names: dict[tuple, tuple[DefinedName, str]] = {}      # key -> (name, origin)
        self.wb_props: dict = dict(ours.wb_props)
        self.wb_protection: dict | None = ours.wb_protection
        self.calc_props: dict = dict(ours.calc_props)
        self.core_props: dict = dict(ours.core_props)
        self.parts: dict[str, bytes | None] = {}        # opaque part decisions (path -> bytes|None=delete)
        self._proj_cache: dict[tuple, str] = {}
        self._noop_cache: dict[str, bool] = {}
        self._sig_cache: dict[int, dict] = {}
        self.renames: dict[str, str] = {}          # theirs part path -> new path
        self.part_ct_src: dict[str, str] = {}      # new path -> theirs path (content type)
        self.part_origin: dict[str, str] = {}
        self._note_count = 0
        if ours.has_macros or theirs.has_macros:
            self.warnings.append("Workbook contains VBA macros. Macros are preserved as binary parts and are never executed.")
        self._run()

    # ------------------------------------------------------------------
    @staticmethod
    def _empty_like(wb: Workbook) -> Workbook:
        e = Workbook(label="base (none)", package=wb.package, fmt=wb.fmt,
                     workbook_part=wb.workbook_part, workbook_xml=wb.workbook_xml)
        e.styles = wb.styles
        e.wb_skeleton = wb.wb_skeleton
        return e

    def note(self, side: str, text: str, sheet: str | None = None, ref: str | None = None):
        self._note_count += 1
        if self._note_count <= MAX_NOTES:
            self.notes.append(MergeNote(SIDE_NAME.get(side, side), text, sheet, ref))
        elif self._note_count == MAX_NOTES + 1:
            self.notes.append(MergeNote("both", "... further automatic changes omitted from the report"))

    def conflict(self, **kw) -> Conflict:
        c = Conflict(**kw)
        self.conflicts.append(c)
        return c

    # ------------------------------------------------------------------
    # formula translation between version spaces
    # ------------------------------------------------------------------
    def side_name(self, side: str, key: str) -> str | None:
        s = self.side_sheet[side].get(key)
        return s.name if s else None

    def out_name(self, key: str) -> str | None:
        os_ = self.sheets.get(key)
        return os_.name if os_ else None

    def project_base(self, formula: str | None, side: str, fkey: str) -> str | None:
        """Express a base formula in ``side``'s coordinate & naming space."""
        if formula is None:
            return None
        ck = (formula, side, fkey)
        hit = self._proj_cache.get(ck)
        if hit is not None:
            return hit
        if self._proj_noop(side):
            return formula
        f = formula
        bname = self.side_name("b", fkey) or ""
        for key, sp in self.space.items():
            rm, cm = sp.from_base(side)
            if rm.is_identity and cm.is_identity:
                continue
            tgt = self.side_name("b", key)
            if tgt:
                f = fx.remap_axes(f, bname, tgt, rm.map, cm.map)
        ren = {}
        for key, s in self.side_sheet["b"].items():
            sn = self.side_name(side, key)
            if sn and sn != s.name:
                ren[s.name] = sn
        f = fx.rename_sheets(f, ren)
        self._proj_cache[ck] = f
        return f

    def _proj_noop(self, side: str) -> bool:
        """True when projecting base formulas into ``side`` changes nothing
        (no structural maps for that side and no renamed sheets)."""
        hit = self._noop_cache.get(side)
        if hit is None:
            hit = self._noop_cache[side] = self._compute_proj_noop(side)
        return hit

    def _compute_proj_noop(self, side: str) -> bool:
        if any(not SheetSpace.identity_pair(sp.from_base(side)) for sp in self.space.values()):
            return False
        for key, s in self.side_sheet["b"].items():
            sn = self.side_name(side, key)
            if sn and sn != s.name:
                return False
        return True

    def to_output(self, formula: str | None, origin: str | None, fkey: str) -> str | None:
        """Express a formula that came from ``origin`` (o|t|b) in the output space."""
        if formula is None or origin in (None, "m"):
            return formula
        f = formula
        fname = self.side_name(origin, fkey) or self.out_name(fkey) or ""
        for key, sp in self.space.items():
            rm, cm = sp.to_out(origin)
            if rm.is_identity and cm.is_identity:
                continue
            tgt = self.side_name(origin, key)
            if tgt:
                f = fx.remap_axes(f, fname, tgt, rm.map, cm.map)
        ren = {}
        for key, s in self.side_sheet[origin].items():
            on = self.out_name(key)
            if on and on != s.name:
                ren[s.name] = on
        return fx.rename_sheets(f, ren)

    def _ckey(self, cell: Cell | None, formula: str | None = None):
        if cell is None:
            return None
        if formula is not None and cell.formula is not None:
            return ("f", formula.strip(), cell.fkind if cell.fkind in ("array", "dataTable") else "normal")
        return cell.content_key()

    # ------------------------------------------------------------------
    def _run(self):
        b, o, t = self.b, self.o, self.t
        pairs_o = {id(x): y for x, y in match_sheets(b.sheets, o.sheets) if x is not None}
        pairs_t = {id(x): y for x, y in match_sheets(b.sheets, t.sheets) if x is not None}
        triples: list[tuple[str, Sheet | None, Sheet | None, Sheet | None]] = []
        n = 0
        used_o, used_t = set(), set()
        for bs in b.sheets:
            n += 1
            os_, ts = pairs_o.get(id(bs)), pairs_t.get(id(bs))
            if os_ is not None:
                used_o.add(id(os_))
            if ts is not None:
                used_t.add(id(ts))
            triples.append((f"k{n}", bs, os_, ts))
        added_o = [s for s in o.sheets if id(s) not in used_o]
        added_t = [s for s in t.sheets if id(s) not in used_t]
        t_by_name = {s.name: s for s in added_t}
        for s in added_o:
            n += 1
            other = t_by_name.pop(s.name, None)
            if other is not None:
                used_t.add(id(other))
            triples.append((f"k{n}", None, s, other))
        for s in added_t:
            if id(s) in used_t:
                continue
            n += 1
            triples.append((f"k{n}", None, None, s))
        for key, bs, os_, ts in triples:
            if bs is not None:
                self.side_sheet["b"][key] = bs
            if os_ is not None:
                self.side_sheet["o"][key] = os_
            if ts is not None:
                self.side_sheet["t"][key] = ts

        # structure first (formula translation needs every sheet's maps)
        aligned: dict[str, tuple] = {}
        for key, bs, os_, ts in triples:
            if bs is not None and os_ is not None and ts is not None and bs.kind == "worksheet":
                same_o, same_t = self._same_grid(bs, os_, "o"), self._same_grid(bs, ts, "t")
                if same_o and same_t:          # no structure change on either side: nothing to align (or parse)
                    aligned[key] = (AxisMap.identity(0), AxisMap.identity(0), AxisMap.identity(0),
                                    AxisMap.identity(0), False)
                    continue
                rm_o, cm_o = align_sheets(bs.cells, os_.cells, self._sig_cache, same=same_o)
                rm_t, cm_t = align_sheets(bs.cells, ts.cells, self._sig_cache, same=same_t)
                so = not (rm_o.is_identity and cm_o.is_identity)
                st = not (rm_t.is_identity and cm_t.is_identity)
                conflict = False
                if so or st:
                    rows = combine_axis(rm_o, rm_t, self._same_inserts(os_, ts, 0))
                    cols = combine_axis(cm_o, cm_t, self._same_inserts(os_, ts, 1))
                    if rows.conflicting_gaps or cols.conflicting_gaps:
                        conflict = True
                    else:
                        self.space[key] = SheetSpace((rm_o, cm_o), (rm_t, cm_t), (rows.b2out, cols.b2out),
                                                     (rows.o2out, cols.o2out), (rows.t2out, cols.t2out))
                aligned[key] = (rm_o, cm_o, rm_t, cm_t, conflict)

        for key, bs, os_, ts in triples:
            self._merge_sheet_triple(key, bs, os_, ts, aligned.get(key))

        self._merge_order(triples)
        self._merge_names()
        self._merge_workbook_props()
        self._merge_parts()

    # ------------------------------------------------------------------
    # sheets
    # ------------------------------------------------------------------
    def _new_out(self, key: str, s: Sheet, origin: str, ours_sheet: Sheet | None) -> OutSheet:
        os_ = OutSheet(key=key, name=s.name, state=s.state, template=s, ours_sheet=ours_sheet, kind=s.kind,
                       name_origin=origin)
        os_.assign_from(s, origin)
        self.sheets[key] = os_
        return os_

    def _merge_sheet_triple(self, key, bs, os_, ts, aligned):
        if bs is None:
            if os_ is not None and ts is not None:
                # added on both sides with the same name
                empty = Sheet(name=os_.name, sheet_id="", rid="", part=None, kind=os_.kind, src=self.o)
                empty.skeleton = os_.skeleton if os_.skeleton == ts.skeleton else ""
                self.side_sheet["b"][key] = empty
                if os_.kind != "worksheet" or ts.kind != "worksheet":
                    out = self._new_out(key, os_, "o", os_)
                    if os_.skeleton != ts.skeleton:
                        self._sheet_choice_conflict(out, os_, ts, "sheet_add_add",
                                                    f"Sheet '{os_.name}' was added on both branches with different content")
                    return
                ident = AxisMap.identity(0)
                self._merge_sheet(key, empty, os_, ts, (ident, ident, ident, ident, False))
                del self.side_sheet["b"][key]
                self.note("both", f"Sheet '{os_.name}' added on both branches; contents merged cell by cell", os_.name)
                return
            if os_ is not None:
                self._new_out(key, os_, "o", os_)
                return
            self._new_out(key, ts, "t", None)
            self.note("t", f"Added sheet '{ts.name}'", ts.name)
            return
        # sheet exists in base
        if os_ is None and ts is None:
            self.note("both", f"Sheet '{bs.name}' deleted on both branches", bs.name)
            return
        if ts is None:   # theirs deleted
            if self._sheet_same(bs, os_):
                self.note("t", f"Deleted sheet '{bs.name}'", bs.name)
                return
            out = self._new_out(key, os_, "o", os_)
            c = self.conflict(category="sheet_delete_modify", sheet=os_.name,
                              description=f"Sheet '{bs.name}' was deleted in theirs but modified in ours",
                              base="exists", ours="modified", theirs="deleted",
                              options=[CHOICE_OURS, CHOICE_THEIRS])
            c.apply = lambda ch, mv, out=out: setattr(out, "removed", ch == CHOICE_THEIRS)
            return
        if os_ is None:  # ours deleted
            if self._sheet_same(bs, ts):
                self.note("o", f"Deleted sheet '{bs.name}' (kept ours' deletion)", bs.name)
                return
            out = self._new_out(key, ts, "t", None)
            out.removed = True
            c = self.conflict(category="sheet_delete_modify", sheet=ts.name,
                              description=f"Sheet '{bs.name}' was deleted in ours but modified in theirs",
                              base="exists", ours="deleted", theirs="modified",
                              options=[CHOICE_OURS, CHOICE_THEIRS])
            c.apply = lambda ch, mv, out=out: setattr(out, "removed", ch == CHOICE_OURS)
            return
        # present everywhere
        if self._identical(bs, os_, ts):
            out = OutSheet(key=key, name=os_.name, state=os_.state, template=os_, ours_sheet=os_, kind=os_.kind)
            out.assign_from(os_, "o", share=True)
            self.sheets[key] = out
            return
        if bs.kind != "worksheet":
            out = self._new_out(key, os_, "o", os_)
            sk = self._three(bs.skeleton, os_.skeleton, ts.skeleton)
            if sk == "t":
                out.assign_from(ts, "t")
                out.ours_sheet = os_
                self.note("t", f"Took theirs' version of {bs.kind} '{bs.name}'", bs.name)
            elif sk == "conflict":
                self._sheet_choice_conflict(out, os_, ts, "sheet_objects",
                                            f"{bs.kind.capitalize()} '{bs.name}' changed on both branches")
        else:
            self._merge_sheet(key, bs, os_, ts, aligned)
        out = self.sheets[key]
        # name
        nm = self._three(bs.name, os_.name, ts.name)
        if nm == "t":
            out.name = ts.name
            out.name_origin = "t"
            self.note("t", f"Renamed sheet '{bs.name}' to '{ts.name}'", ts.name)
        elif nm == "conflict":
            out.name = os_.name
            c = self.conflict(category="sheet_rename", sheet=os_.name,
                              description=f"Sheet '{bs.name}' renamed differently on both branches",
                              base=bs.name, ours=os_.name, theirs=ts.name,
                              options=[CHOICE_OURS, CHOICE_THEIRS, CHOICE_BASE, CHOICE_MANUAL])

            def apply(ch, mv, out=out, b=bs.name, o=os_.name, t=ts.name):
                out.name = {"ours": o, "theirs": t, "base": b}.get(ch, mv)
            c.apply = apply
        # visibility
        st = self._three(bs.state, os_.state, ts.state)
        if st == "t":
            out.state = ts.state
            self.note("t", f"Sheet '{out.name}' visibility -> {ts.state}", out.name)
        elif st == "conflict":
            out.state = os_.state
            c = self.conflict(category="sheet_visibility", sheet=out.name,
                              description=f"Sheet '{bs.name}' visibility changed differently",
                              base=bs.state, ours=os_.state, theirs=ts.state)
            c.apply = lambda ch, mv, out=out, o=os_.state, t=ts.state: setattr(out, "state", o if ch == "ours" else t)

    def _same_grid(self, bs: Sheet, s: Sheet, side: str) -> bool:
        """Same cells as base for certain: identical sheet XML and shared strings."""
        if bs.raw != s.raw:
            return False
        key = "sst_" + side
        if key not in self._noop_cache:
            wb = self.o if side == "o" else self.t
            self._noop_cache[key] = ((self.b.package.get(self.b.sst_part) if self.b.sst_part else None)
                                     == (wb.package.get(wb.sst_part) if wb.sst_part else None))
        return self._noop_cache[key]

    def _identical(self, bs: Sheet, os_: Sheet, ts: Sheet) -> bool:
        """Byte-identical in all three versions (same sheet XML, relationships,
        name, visibility, and the shared strings / styles it refers to)."""
        if not (bs.raw == os_.raw == ts.raw and bs.rels == os_.rels == ts.rels
                and bs.name == os_.name == ts.name and bs.state == os_.state == ts.state):
            return False
        key = "parts"
        if key not in self._noop_cache:
            def part(wb, name):
                return wb.package.get(name) if name else None
            self._noop_cache[key] = (
                part(self.b, self.b.sst_part) == part(self.o, self.o.sst_part) == part(self.t, self.t.sst_part)
                and part(self.b, self.b.styles_part) == part(self.o, self.o.styles_part) == part(self.t, self.t.styles_part))
        if not self._noop_cache[key]:
            return False
        # its formulas may still point at sheets whose rows/columns moved or that
        # were renamed - then they must be rewritten, so the sheet is not untouched
        if "moved" not in self._noop_cache:
            # names (in any version) of sheets whose rows/columns moved or that were renamed
            names: set[str] = set()
            for k, s in self.side_sheet["b"].items():
                sides = {side: self.side_name(side, k) for side in ("o", "t")}
                if k in self.space or any(n not in (None, s.name) for n in sides.values()):
                    names |= {s.name} | {n for n in sides.values() if n}
            self._noop_cache["moved"] = names
        moved = self._noop_cache["moved"]
        if moved and _raw_may_point_at(os_.raw, moved) and any(
                _may_point_at(c.formula, moved) for c in os_.cells.values() if c.formula is not None):
            return False
        return True

    def _sheet_same(self, a: Sheet, b: Sheet) -> bool:
        if a.kind != b.kind:
            return False
        if a.kind != "worksheet":
            return a.skeleton == b.skeleton
        if set(k for k, c in a.cells.items() if c.has_content or c.style_key() != a.src.styles.default_key) != \
                set(k for k, c in b.cells.items() if c.has_content or c.style_key() != b.src.styles.default_key):
            return False
        for k, c in a.cells.items():
            d = b.cells.get(k)
            if d is None:
                if c.has_content or c.style_key() != a.src.styles.default_key:
                    return False
                continue
            if c.content_key() != d.content_key() or c.style_key() != d.style_key():
                return False
        return (a.merged == b.merged
                and {k: v.sig for k, v in a.cond_formats.items()} == {k: v.sig for k, v in b.cond_formats.items()}
                and {k: v.sig for k, v in a.validations.items()} == {k: v.sig for k, v in b.validations.items()}
                and {k: norm_row_attrs(v, a.src) for k, v in a.rows.items()} == {k: norm_row_attrs(v, b.src) for k, v in b.rows.items()}
                and {k: norm_row_attrs(v, a.src) for k, v in a.cols.items()} == {k: norm_row_attrs(v, b.src) for k, v in b.cols.items()}
                and (a.protection or None) == (b.protection or None) and a.skeleton == b.skeleton)

    @staticmethod
    def _three(b, o, t) -> str:
        """'same' | 'o' | 't' | 'conflict' - which side's value wins."""
        if o == t:
            return "same"
        if o == b:
            return "t"
        if t == b:
            return "o"
        return "conflict"

    def _sheet_choice_conflict(self, out: OutSheet, os_: Sheet | None, ts: Sheet, category: str, desc: str):
        c = self.conflict(category=category, sheet=out.name, description=desc,
                          base=None, ours="ours' sheet", theirs="theirs' sheet")

        def apply(ch, mv, out=out, os_=os_, ts=ts):
            if ch == CHOICE_THEIRS:
                out.assign_from(ts, "t")
            elif os_ is not None:
                out.assign_from(os_, "o")
        c.apply = apply

    # ---- worksheet content -------------------------------------------
    @staticmethod
    def _same_inserts(os_: Sheet, ts: Sheet, axis: int):
        """Do ours' and theirs' inserted rows (axis 0) / columns (axis 1) hold
        identical content?  Identical insertions at the same place merge."""
        def bags(sheet: Sheet) -> dict[int, list]:
            res: dict[int, list] = {}
            for k, c in sheet.cells.items():
                if c.has_content:
                    res.setdefault(k[axis], []).append(repr(c.content_key()))
            return res
        cache: dict[str, dict] = {}

        def same(oi: list[int], ti: list[int]) -> bool:
            if len(oi) != len(ti):
                return False
            bo = cache.setdefault("o", bags(os_))
            bt = cache.setdefault("t", bags(ts))
            return all(sorted(bo.get(a, [])) == sorted(bt.get(b, [])) for a, b in zip(oi, ti, strict=True))
        return same

    def _merge_sheet(self, key, bs: Sheet, os_: Sheet, ts: Sheet, aligned):
        out = OutSheet(key=key, name=os_.name, state=os_.state, template=os_, ours_sheet=os_)
        out.dv_attrs = dict(os_.dv_attrs)
        self.sheets[key] = out
        rm_o, cm_o, rm_t, cm_t, struct_conflict = aligned
        name = os_.name
        if struct_conflict:
            out.assign_from(os_, "o")
            out.template = os_
            c = self.conflict(category="structure", sheet=name,
                              description=(f"Rows/columns were inserted at the same place with different content on "
                                           f"both branches in sheet '{bs.name}'. Choose which branch's version of the "
                                           f"whole sheet to keep."),
                              base=None,
                              ours=_struct_desc(rm_o, cm_o), theirs=_struct_desc(rm_t, cm_t))
            self._bind_sheet_choice(c, out, os_, ts)
            return
        ident = (AxisMap.identity(0), AxisMap.identity(0))
        sp = self.space.get(key) or SheetSpace((rm_o, cm_o), (rm_t, cm_t), ident, ident, ident)
        sides = {"o": (os_, rm_o, cm_o), "t": (ts, rm_t, cm_t)}
        rb, cb = sp.b2out
        s2out = {"o": sp.o2out, "t": sp.t2out}

        # -- skeleton / template -----------------------------------------
        sk = self._three(bs.skeleton, os_.skeleton, ts.skeleton)
        if sk == "t":
            out.template = ts
            self.note("t", f"Took theirs' sheet objects/layout for '{name}' (drawings, links, page setup)", name)
        elif sk == "conflict":
            c = self.conflict(category="sheet_objects", sheet=name,
                              description=(f"Sheet objects/layout of '{bs.name}' (drawings, charts anchors, "
                                           f"page setup, extensions) changed on both branches; these cannot "
                                           f"be combined automatically. Cell data is merged independently."),
                              base=None, ours="ours' layout", theirs="theirs' layout")
            c.apply = lambda ch, mv, out=out: setattr(out, "template", ts if ch == CHOICE_THEIRS else os_)

        # -- cells --------------------------------------------------------
        keys = set(bs.cells)
        extra: dict[str, list[tuple[int, int]]] = {"o": [], "t": []}
        for side in SIDES:
            s, rm, cm = sides[side]
            for (r, c) in s.cells:
                br, bcol = rm.inverse_map(r), cm.inverse_map(c)
                if br is not None and bcol is not None:
                    keys.add((br, bcol))
                else:
                    extra[side].append((r, c))
        dflt = {"b": bs.src.styles.default_key, "o": os_.src.styles.default_key, "t": ts.src.styles.default_key}
        # array formulas are merged as one unit per (overlapping) range
        regions = self._array_regions(bs, sides)
        array_keys: set = set().union(*regions) if regions else set()
        keys |= array_keys

        for k in sorted(keys):
            if k in array_keys:
                continue
            po = (rm_o.map(k[0]), cm_o.map(k[1]))
            pt = (rm_t.map(k[0]), cm_t.map(k[1]))
            po = None if None in po else po
            pt = None if None in pt else pt
            bc = bs.cells.get(k)
            oc = os_.cells.get(po) if po else None
            tc = ts.cells.get(pt) if pt else None
            target = (rb.map(k[0]), cb.map(k[1]))
            target = None if None in target else target
            # content facet (base projected into each side's space)
            kb_o = self._ckey(bc, self.project_base(bc.formula if bc else None, "o", key))
            kb_t = self._ckey(bc, self.project_base(bc.formula if bc else None, "t", key))
            ko, kt = self._ckey(oc), self._ckey(tc)
            ch_o = ko != kb_o and po is not None
            ch_t = kt != kb_t and pt is not None
            # style facet
            sb = bc.style_key() if bc else dflt["b"]
            so = oc.style_key() if oc else dflt["o"]
            stt = tc.style_key() if tc else dflt["t"]
            sch_o = so != sb and po is not None
            sch_t = stt != sb and pt is not None

            if target is None:
                # the row/column was deleted by one side (or both)
                if po is None and pt is None:
                    continue
                deleter, keeper = ("o", "t") if po is None else ("t", "o")
                changed = (ch_t or sch_t) if keeper == "t" else (ch_o or sch_o)
                if changed:
                    kref = a1(*(pt if keeper == "t" else po))
                    c = self.conflict(
                        category="structure", sheet=name, ref=kref,
                        description=(f"{SIDE_NAME[deleter].capitalize()} deleted the row/column containing "
                                     f"{bs.name}!{a1(*k)}, but {SIDE_NAME[keeper]} modified that cell. Keeping "
                                     f"{SIDE_NAME[keeper]}'s change requires taking {SIDE_NAME[keeper]}'s whole sheet."),
                        base=describe_cell(bc), ours=describe_cell(oc) if po else "(row/column deleted)",
                        theirs=describe_cell(tc) if pt else "(row/column deleted)")
                    self._bind_sheet_choice(c, out, os_, ts)
                continue

            # decide content
            if not ch_o and not ch_t:
                content, corigin = (oc, "o") if po is not None else (tc, "t")
            elif ch_o and not ch_t:
                content, corigin = oc, "o"
            elif ch_t and not ch_o:
                content, corigin = tc, "t"
            elif ko == kt:
                content, corigin = oc, "o"
            else:
                content, corigin = oc, "conflict"
            # decide style
            if not sch_o and not sch_t:
                scell, sorigin = (oc, "o") if po is not None else (tc, "t")
            elif sch_o and not sch_t:
                scell, sorigin = oc, "o"
            elif sch_t and not sch_o:
                scell, sorigin = tc, "t"
            elif so == stt:
                scell, sorigin = oc, "o"
            else:
                scell, sorigin = oc, "conflict"

            cell = self._compose(content, "o" if corigin == "conflict" else corigin, scell, target)
            if cell is not None:
                out.cells[target] = cell
            ref_out = a1(*target)
            if corigin == "t" and ch_t:
                self.note("t", f"{name}!{ref_out}: {describe_cell(bc)!r} -> {describe_cell(content)!r}", name, ref_out)
            if sorigin == "t" and sch_t:
                self.note("t", f"{name}!{ref_out}: formatting from theirs", name, ref_out)

            if corigin == "conflict":
                is_formula = any(x is not None and x.formula is not None for x in (bc, oc, tc))
                cat = "formula" if is_formula else "cell_value"
                c = self.conflict(category=cat, sheet=name, ref=ref_out,
                                  description=f"{name}!{ref_out} changed differently on both branches",
                                  base=describe_cell(bc), ours=describe_cell(oc), theirs=describe_cell(tc),
                                  options=[CHOICE_OURS, CHOICE_THEIRS, CHOICE_BASE, CHOICE_MANUAL])
                c.apply = self._content_applier(out, target, {"o": oc, "t": tc, "b": bc})
            if sorigin == "conflict":
                fo = oc.style_flat() if oc else os_.src.styles.resolved(0)
                ft = tc.style_flat() if tc else ts.src.styles.resolved(0)
                fb = bc.style_flat() if bc else bs.src.styles.resolved(0)
                c = self.conflict(category="format", sheet=name, ref=ref_out,
                                  description=f"{name}!{ref_out} formatting changed differently on both branches",
                                  base=_style_show(fb, fo, ft), ours=_style_show(fo, fb, ft), theirs=_style_show(ft, fb, fo),
                                  options=[CHOICE_OURS, CHOICE_THEIRS, CHOICE_BASE])
                c.apply = self._style_applier(out, target, {"o": oc, "t": tc, "b": bc})

        for region in regions:
            self._merge_array_region(out, name, key, region, bs, sides, sp)

        # cells in rows/columns inserted by either side
        lost: dict[str, int] = {}
        for side in SIDES:
            s = sides[side][0]
            r2, c2 = s2out[side]
            placed = 0
            for (r, c) in extra[side]:
                cell = s.cells[(r, c)]
                tgt = (r2.map(r), c2.map(c))
                if None in tgt:
                    if cell.has_content:
                        lost[side] = lost.get(side, 0) + 1
                    continue
                if side == "t" and tgt in out.cells:
                    continue      # identical insertion on both sides: already placed from ours
                out.cells[tgt] = _with_origin(cell, side, row=tgt[0], col=tgt[1])
                placed += 1
            if placed and side == "t":
                self.note("t", f"{name}: {placed} cells in rows/columns inserted by theirs", name)
        for side, n_lost in lost.items():
            other = "t" if side == "o" else "o"
            c = self.conflict(category="structure", sheet=name,
                              description=(f"{SIDE_NAME[side].capitalize()} added {n_lost} cell(s) in new rows that "
                                           f"lie in columns {SIDE_NAME[other]} deleted (or vice versa). Keeping them "
                                           f"requires taking {SIDE_NAME[side]}'s whole sheet."),
                              base=None, ours=f"{n_lost} cell(s)" if side == "o" else "columns deleted",
                              theirs=f"{n_lost} cell(s)" if side == "t" else "columns deleted")
            self._bind_sheet_choice(c, out, os_, ts)

        # -- row & column attributes ------------------------------------
        self._merge_axis_attrs(out, "rows", bs, os_, ts, rm_o, rm_t, sp.b2out[0], sp.o2out[0], sp.t2out[0])
        self._merge_axis_attrs(out, "cols", bs, os_, ts, cm_o, cm_t, sp.b2out[1], sp.o2out[1], sp.t2out[1])

        # -- keyed collections, compared in output coordinates ---------------
        self._merge_merged(out, _remap_ranges(bs.merged, sp.b2out), _remap_ranges(os_.merged, sp.o2out),
                           _remap_ranges(ts.merged, sp.t2out))
        self._merge_keyed(out, "cond", "conditional_format", "conditional formatting",
                          _remap_rules(bs.cond_formats, sp.b2out, "cf"), _remap_rules(os_.cond_formats, sp.o2out, "cf"),
                          _remap_rules(ts.cond_formats, sp.t2out, "cf"))
        self._merge_keyed(out, "dv", "data_validation", "data validation",
                          _remap_rules(bs.validations, sp.b2out, "dv"), _remap_rules(os_.validations, sp.o2out, "dv"),
                          _remap_rules(ts.validations, sp.t2out, "dv"))
        self._merge_keyed(out, "hyperlinks", "hyperlink", "hyperlink",
                          _remap_links(bs.hyperlinks, sp.b2out), _remap_links(os_.hyperlinks, sp.o2out),
                          _remap_links(ts.hyperlinks, sp.t2out))
        self._merge_autofilter(out, bs, os_, ts, sp)
        # protection
        pr = self._three(bs.protection, os_.protection, ts.protection)
        out.protection = os_.protection
        if pr == "t":
            out.protection = ts.protection
            self.note("t", f"{name}: sheet protection " + ("removed" if not ts.protection else "updated"), name)
        elif pr == "conflict":
            c = self.conflict(category="protection", sheet=name,
                              description=f"Sheet protection of '{name}' changed differently on both branches",
                              base=bs.protection, ours=os_.protection, theirs=ts.protection)
            c.apply = lambda ch, mv, out=out: setattr(out, "protection", ts.protection if ch == CHOICE_THEIRS else os_.protection)

    def _bind_sheet_choice(self, c: Conflict, out: OutSheet, os_: Sheet, ts: Sheet):
        def apply(ch, mv):
            if ch == CHOICE_THEIRS:
                out.assign_from(ts, "t")
                out.template = ts
            else:
                out.assign_from(os_, "o")
                out.template = os_
        c.apply = apply

    # ---- array formulas ------------------------------------------------
    @staticmethod
    def _array_regions(bs: Sheet, sides: dict) -> list[set]:
        """Base-anchored cell sets covered by array formulas in any version,
        with overlapping ranges combined into one region."""
        spans: list[set] = []

        def collect(sheet: Sheet, rm: AxisMap | None, cm: AxisMap | None):
            for cell in sheet.cells.values():
                if cell.fkind != "array" or not cell.fattrs.get("ref"):
                    continue
                try:
                    r1, c1, r2, c2 = parse_range(cell.fattrs["ref"])
                except ValueError:
                    continue
                if (r2 - r1 + 1) * (c2 - c1 + 1) > 100_000:
                    continue
                ks = set()
                for rr in range(r1, r2 + 1):
                    br = rm.inverse_map(rr) if rm else rr
                    if br is None:
                        continue
                    for cc in range(c1, c2 + 1):
                        bcol = cm.inverse_map(cc) if cm else cc
                        if bcol is not None:
                            ks.add((br, bcol))
                if ks:
                    spans.append(ks)

        collect(bs, None, None)
        for side in SIDES:
            s, rm, cm = sides[side]
            collect(s, rm, cm)
        groups: list[set] = []
        for s in spans:
            s = set(s)
            rest = []
            for g in groups:
                if g & s:
                    s |= g
                else:
                    rest.append(g)
            groups = rest + [s]
        return groups

    def _merge_array_region(self, out: OutSheet, name: str, key: str, region: set, bs: Sheet, sides: dict,
                            sp: SheetSpace):
        rb, cb = sp.b2out
        s2out = {"o": sp.o2out, "t": sp.t2out}

        def side_cells(side):
            s, rm, cm = sides[side]
            res = {}
            for k in region:
                p = (rm.map(k[0]), cm.map(k[1]))
                res[k] = None if None in p else s.cells.get(p)
            return res, {k: (None if None in (rm.map(k[0]), cm.map(k[1])) else 1) for k in region}

        (co, live_o), (ct, live_t) = side_cells("o"), side_cells("t")

        def sig(cells, live):
            return tuple((k, "DEL") if live[k] is None else
                         (k, self._ckey(cells[k]), cells[k].style_key() if cells[k] else None)
                         for k in sorted(region))

        def base_sig(side):
            res = []
            for k in sorted(region):
                c = bs.cells.get(k)
                res.append((k, self._ckey(c, self.project_base(c.formula if c else None, side, key)),
                            c.style_key() if c else None))
            return tuple(res)

        so, st = sig(co, live_o), sig(ct, live_t)
        ch_o, ch_t = so != base_sig("o"), st != base_sig("t")
        if not ch_o and not ch_t:
            winner = "o"
        elif ch_o and not ch_t:
            winner = "o"
        elif ch_t and not ch_o:
            winner = "t"
        elif so == st:
            winner = "o"
        else:
            winner = "conflict"

        targets = [(rb.map(k[0]), cb.map(k[1])) for k in region]
        targets = [t for t in targets if None not in t]
        rng = range_str(min(r for r, _ in targets), min(c for _, c in targets),
                        max(r for r, _ in targets), max(c for _, c in targets)) if targets else "?"

        def place(side: str):
            cells = co if side == "o" else ct
            r2, c2 = s2out[side]
            for k in region:
                tgt = (rb.map(k[0]), cb.map(k[1]))
                if None in tgt:
                    continue
                out.cells.pop(tgt, None)
                cell = cells.get(k)
                if cell is None:
                    continue
                c = _with_origin(cell, side, row=tgt[0], col=tgt[1])
                if c.fkind == "array" and c.fattrs.get("ref") and not (r2.is_identity and c2.is_identity):
                    # re-anchor the array range into the output coordinate space
                    try:
                        r1, c1, rr2, cc2 = parse_range(c.fattrs["ref"])
                        corners = [(r2.map(r1), c2.map(c1)), (r2.map(rr2), c2.map(cc2))]
                        if all(None not in p for p in corners):
                            c.fattrs = dict(c.fattrs, ref=range_str(*corners[0], *corners[1]))
                    except ValueError:
                        pass
                out.cells[tgt] = c

        def describe(cells: dict) -> str | None:
            for k in sorted(region):
                c = cells.get(k)
                if c is not None and c.fkind == "array":
                    return "{=" + (c.formula or "") + "}  " + c.fattrs.get("ref", "")
            vals = [describe_cell(cells.get(k)) for k in sorted(region) if cells.get(k) is not None]
            return ", ".join(map(str, vals[:6])) if vals else None

        if winner == "conflict":
            place("o")
            c = self.conflict(category="formula", sheet=name, ref=rng,
                              description=(f"{name}!{rng}: array formula changed differently on both branches "
                                           f"(array formulas are merged as one unit)"),
                              base=describe({k: bs.cells.get(k) for k in region}), ours=describe(co),
                              theirs=describe(ct), options=[CHOICE_OURS, CHOICE_THEIRS])
            c.apply = lambda ch, mv: place("o" if ch == CHOICE_OURS else "t")
        else:
            place(winner)
            if winner == "t" and ch_t:
                self.note("t", f"{name}!{rng}: array formula from theirs", name, rng)

    def _compose(self, content: Cell | None, corigin: str, scell: Cell | None, pos) -> Cell | None:
        has_content = content is not None and content.has_content
        if not has_content:
            # keep empty cell elements that exist on the chosen side (Excel writes many
            # value-less cells); dropping them would needlessly rewrite untouched sheets
            if scell is None:
                return None
            c = Cell(pos[0], pos[1], style=scell.style, src=scell.src, style_src=scell.style_src or scell.src)
            c.origin = corigin
            return c
        same_style = scell is content or (scell is not None and scell.style == content.style
                                            and (scell.style_src or scell.src) is (content.style_src or content.src))
        if same_style and (content.row, content.col) == pos:
            # unchanged position and formatting: share the parsed cell (no copy);
            # conflict appliers copy before they modify a cell
            if corigin != "o":
                content.origin = corigin
            return content
        c = _with_origin(content, corigin, row=pos[0], col=pos[1])
        if scell is None:
            c.style, c.style_src = 0, self.o
        else:
            c.style, c.style_src = scell.style, scell.style_src or scell.src
        return c

    def _content_applier(self, out: OutSheet, pos, cells: dict[str, Cell | None]):
        def apply(ch, mv):
            cur = out.cells.get(pos)
            style_cell = cur
            if ch == CHOICE_MANUAL:
                val, vtype, form = parse_manual(mv)
                c = Cell(pos[0], pos[1], value=val, vtype=vtype, formula=form,
                         fkind="normal" if form is not None else None, src=self.o)
                c.vraw = None
                c.origin = "m"
                if style_cell is not None:
                    c.style, c.style_src = style_cell.style, style_cell.style_src or style_cell.src
                if c.has_content or (style_cell is not None):
                    out.cells[pos] = c
                else:
                    out.cells.pop(pos, None)
                return
            side = {"ours": "o", "theirs": "t", "base": "b"}[ch]
            src_cell = cells[side]
            new = self._compose(src_cell, side, style_cell, pos)
            if new is None:
                out.cells.pop(pos, None)
            else:
                out.cells[pos] = new
        return apply

    def _style_applier(self, out: OutSheet, pos, cells: dict[str, Cell | None]):
        def apply(ch, mv):
            side = {"ours": "o", "theirs": "t", "base": "b"}[ch]
            scell = cells[side]
            cur = out.cells.get(pos)
            if cur is None:
                new = self._compose(None, side, scell, pos)
                if new is not None:
                    out.cells[pos] = new
                return
            cur = cur.clone()          # never modify a (possibly shared) parsed cell
            cur.origin = (out.cells[pos].origin or "o")
            out.cells[pos] = cur
            if scell is None:
                cur.style, cur.style_src = 0, self.o
            else:
                cur.style, cur.style_src = scell.style, scell.style_src or scell.src
        return apply

    def _merge_axis_attrs(self, out: OutSheet, attr: str, bs, os_, ts, m_o: AxisMap, m_t: AxisMap,
                          b2out: AxisMap, o2out: AxisMap, t2out: AxisMap):
        b, o, t = getattr(bs, attr), getattr(os_, attr), getattr(ts, attr)
        label = "row" if attr == "rows" else "column"
        fmt = str if attr == "rows" else col_letter
        result: dict[int, tuple[dict, Workbook]] = {}
        idx = set(b)
        for side_attrs, m, s2out, wb in ((o, m_o, o2out, os_.src), (t, m_t, t2out, ts.src)):
            for i in side_attrs:
                bi = m.inverse_map(i)
                if bi is not None:
                    idx.add(bi)
                else:
                    tgt = s2out.map(i)
                    if tgt is not None and tgt not in result:
                        result[tgt] = (side_attrs[i], wb)
        for i in sorted(idx):
            io_, it = m_o.map(i), m_t.map(i)
            target = b2out.map(i)
            if target is None:
                continue
            nb = norm_row_attrs(b.get(i), bs.src)
            no = norm_row_attrs(o.get(io_), os_.src) if io_ is not None else nb
            nt = norm_row_attrs(t.get(it), ts.src) if it is not None else nb
            w = self._three(nb, no, nt)
            if w in ("same", "o"):
                if io_ is not None and o.get(io_):
                    result[target] = (o[io_], os_.src)
                elif io_ is None and it is not None and t.get(it):
                    result[target] = (t[it], ts.src)
            elif w == "t":
                if t.get(it):
                    result[target] = (t[it], ts.src)
                self.note("t", f"{out.name}: {label} {fmt(target)} attributes (size/hidden/format) from theirs", out.name)
            else:
                if o.get(io_):
                    result[target] = (o[io_], os_.src)
                c = self.conflict(category="row_col", sheet=out.name, ref=fmt(target),
                                  description=f"{out.name}: {label} {fmt(target)} size/visibility/format changed differently",
                                  base=nb or None, ours=no or None, theirs=nt or None)

                def apply(ch, mv, target=target, oa=o.get(io_), ta=t.get(it)):
                    v = ta if ch == CHOICE_THEIRS else oa
                    d = getattr(out, attr)
                    if v:
                        d[target] = (v, ts.src if ch == CHOICE_THEIRS else os_.src)
                    else:
                        d.pop(target, None)
                c.apply = apply
        setattr(out, attr, result)

    def _merge_autofilter(self, out: OutSheet, bs: Sheet, os_: Sheet, ts: Sheet, sp: SheetSpace):
        b = _remap_filter(bs.autofilter, sp.b2out)
        o = _remap_filter(os_.autofilter, sp.o2out)
        t = _remap_filter(ts.autofilter, sp.t2out)
        sig = lambda x: canon(x) if x is not None else None  # noqa: E731
        w = self._three(sig(b), sig(o), sig(t))
        pick_o = (o, os_.src) if o is not None else None
        pick_t = (t, ts.src) if t is not None else None
        out.autofilter = pick_o
        if w == "t":
            out.autofilter = pick_t
            self.note("t", f"{out.name}: autofilter " + ("removed" if t is None else "from theirs"), out.name)
        elif w == "conflict":
            c = self.conflict(category="autofilter", sheet=out.name,
                              ref=(o if o is not None else t).get("ref"),
                              description=f"{out.name}: autofilter changed differently on both branches",
                              base=b.get("ref") if b is not None else None,
                              ours=o.get("ref") if o is not None else None,
                              theirs=t.get("ref") if t is not None else None)
            c.apply = lambda ch, mv: setattr(out, "autofilter", pick_t if ch == CHOICE_THEIRS else pick_o)

    def _merge_merged(self, out: OutSheet, b: set, o: set, t: set):
        """Merged ranges, all already expressed in output coordinates."""
        added = (o - b) | (t - b)
        removed = (b - o) | (b - t)
        result = (b - removed) | added
        out.merged = result
        ao, at = o - b, t - b
        clash = [(x, y) for x in ao for y in at if x != y and ranges_overlap(x, y)]
        clash += [(x, y) for x in ao for y in (t & b) - (b - o) if x != y and ranges_overlap(x, y) and y in result]
        if clash:
            c = self.conflict(category="merged_cells", sheet=out.name,
                              description=f"{out.name}: overlapping merged ranges added on both branches",
                              base=sorted(b), ours=sorted(o), theirs=sorted(t))
            c.apply = lambda ch, mv: setattr(out, "merged", set(t if ch == CHOICE_THEIRS else o))
        elif at - ao:
            self.note("t", f"{out.name}: merged ranges {', '.join(sorted(at - ao))} from theirs", out.name)

    def _merge_keyed(self, out: OutSheet, attr: str, category: str, label: str,
                     b: dict[str, RuleSet], o: dict[str, RuleSet], t: dict[str, RuleSet]):
        """Keyed three-way merge (keys are ranges in output coordinates)."""
        result: dict[str, RuleSet] = {}
        for k in sorted(set(b) | set(o) | set(t)):
            bv, ov, tv = b.get(k), o.get(k), t.get(k)
            w = self._three(bv.sig if bv else None, ov.sig if ov else None, tv.sig if tv else None)
            if w in ("same", "o"):
                if ov is not None:
                    result[k] = ov
            elif w == "t":
                if tv is not None:
                    result[k] = tv
                self.note("t", f"{out.name}: {label} on {k} " + ("removed" if tv is None else "from theirs"), out.name, k)
            else:
                if ov is not None:
                    result[k] = ov
                c = self.conflict(category=category, sheet=out.name, ref=k,
                                  description=f"{out.name}: {label} on {k} changed differently on both branches",
                                  base=bv.desc if bv else None, ours=ov.desc if ov else None,
                                  theirs=tv.desc if tv else None, options=[CHOICE_OURS, CHOICE_THEIRS, CHOICE_BASE])

                def apply(ch, mv, k=k, bv=bv, ov=ov, tv=tv):
                    d = getattr(out, attr)
                    v = {"ours": ov, "theirs": tv, "base": bv}[ch]
                    if v is None:
                        d.pop(k, None)
                    else:
                        d[k] = v
                c.apply = apply
        setattr(out, attr, result)

    # ------------------------------------------------------------------
    # workbook level
    # ------------------------------------------------------------------
    def _merge_order(self, triples):
        live = [k for k, *_ in triples if k in self.sheets]
        b_order = [k for s in self.b.sheets for k, v in self.side_sheet["b"].items() if v is s]
        o_order = [k for s in self.o.sheets for k, v in self.side_sheet["o"].items() if v is s]
        t_order = [k for s in self.t.sheets for k, v in self.side_sheet["t"].items() if v is s]
        common = [k for k in b_order if k in o_order and k in t_order]
        cb = common
        co = [k for k in o_order if k in common]
        ct = [k for k in t_order if k in common]
        w = self._three(cb, co, ct)

        def build(base_seq):
            res = list(base_seq)
            for seq in (o_order, t_order):
                prev = None
                for k in seq:
                    if k in res:
                        prev = k
                        continue
                    pos = res.index(prev) + 1 if prev in res else 0
                    res.insert(pos, k)
                    prev = k
            return [k for k in res if k in live] + [k for k in live if k not in res]

        self.order = build(ct if w == "t" else co)
        if w == "t":
            self.note("t", "Sheet order from theirs")
        elif w == "conflict":
            names = lambda seq: [self.sheets[k].name if k in self.sheets else k for k in seq]  # noqa: E731
            c = self.conflict(category="sheet_order", description="Sheets were reordered differently on both branches",
                              base=names(cb), ours=names(co), theirs=names(ct))
            c.apply = lambda ch, mv: setattr(self, "order", build(ct if ch == CHOICE_THEIRS else co))

    def _name_key(self, side: str, d: DefinedName):
        if d.scope is None:
            return (d.name.lower(), None)
        for k, s in self.side_sheet[side].items():
            if s.name == d.scope:
                return (d.name.lower(), k)
        return (d.name.lower(), "?" + d.scope)

    def _merge_names(self):
        sides = {s: {self._name_key(s, d): d for d in wb.names.values()}
                 for s, wb in (("b", self.b), ("o", self.o), ("t", self.t))}
        b, o, t = sides["b"], sides["o"], sides["t"]
        for k in sorted(set(b) | set(o) | set(t), key=lambda x: (x[0], x[1] or "")):
            if k[0] == FILTER_DB:
                continue    # regenerated from each sheet's merged autofilter by the writer (as Excel does)
            bv, ov, tv = b.get(k), o.get(k), t.get(k)
            pb_o = (self.project_base(bv.value, "o", "") if bv else None, bv.sig()[1] if bv else None)
            pb_t = (self.project_base(bv.value, "t", "") if bv else None, bv.sig()[1] if bv else None)
            ko = (ov.value, ov.sig()[1]) if ov else None
            kt = (tv.value, tv.sig()[1]) if tv else None
            chg_o = ko != (pb_o if bv else None)
            chg_t = kt != (pb_t if bv else None)
            label = (ov or tv or bv).name
            if not chg_o and not chg_t:
                if ov:
                    self.names[k] = (ov, "o")
            elif chg_o and not chg_t:
                if ov:
                    self.names[k] = (ov, "o")
            elif chg_t and not chg_o:
                if tv:
                    self.names[k] = (tv, "t")
                self.note("t", f"Named range {label} " + ("removed" if tv is None else f"= {tv.value}"))
            elif ko == kt:
                if ov:
                    self.names[k] = (ov, "o")
            else:
                if ov:
                    self.names[k] = (ov, "o")
                c = self.conflict(category="defined_name", ref=label,
                                  description=f"Named range '{label}' changed differently on both branches",
                                  base=bv.value if bv else None, ours=ov.value if ov else None,
                                  theirs=tv.value if tv else None,
                                  options=[CHOICE_OURS, CHOICE_THEIRS, CHOICE_BASE, CHOICE_MANUAL])

                def apply(ch, mv, k=k, bv=bv, ov=ov, tv=tv):
                    if ch == CHOICE_MANUAL:
                        tmpl = ov or tv or bv
                        self.names[k] = (DefinedName(tmpl.name, tmpl.scope, mv.lstrip("="), dict(tmpl.attrs)), "m")
                        return
                    v, origin = {"ours": (ov, "o"), "theirs": (tv, "t"), "base": (bv, "b")}[ch]
                    if v is None:
                        self.names.pop(k, None)
                    else:
                        self.names[k] = (v, origin)
                c.apply = apply

    def _merge_attr_dict(self, label: str, category: str, b: dict | None, o: dict | None, t: dict | None,
                         setter, ignore: set = frozenset()):
        """Attribute-level three-way merge of a flat dict."""
        if b is None and o is None and t is None:
            return
        bb, oo, tt = b or {}, o or {}, t or {}
        res = dict(oo)
        changed = False
        for k in sorted(set(bb) | set(oo) | set(tt)):
            if k in ignore:
                continue
            w = self._three(bb.get(k), oo.get(k), tt.get(k))
            if w == "t":
                changed = True
                if tt.get(k) is None:
                    res.pop(k, None)
                else:
                    res[k] = tt[k]
                self.note("t", f"{label}: {k} = {tt.get(k)!r}")
            elif w == "conflict":
                c = self.conflict(category=category, ref=k,
                                  description=f"{label}: '{k}' changed differently on both branches",
                                  base=bb.get(k), ours=oo.get(k), theirs=tt.get(k),
                                  options=[CHOICE_OURS, CHOICE_THEIRS, CHOICE_BASE])

                def apply(ch, mv, k=k):
                    cur = self._getters[label]()
                    cur = dict(cur or {})
                    v = {"ours": oo.get(k), "theirs": tt.get(k), "base": bb.get(k)}[ch]
                    if v is None:
                        cur.pop(k, None)
                    else:
                        cur[k] = v
                    setter(cur or None)
                c.apply = apply
        if changed:
            setter(res or None)
        elif o is None and t is not None and b is None:
            setter(dict(tt))

    def _merge_workbook_props(self):
        self._getters = {
            "Workbook properties": lambda: self.wb_props,
            "Workbook protection": lambda: self.wb_protection,
            "Calculation properties": lambda: self.calc_props,
            "Document properties": lambda: self.core_props,
        }
        self._merge_attr_dict("Workbook properties", "workbook_metadata", self.b.wb_props, self.o.wb_props,
                              self.t.wb_props, lambda v: setattr(self, "wb_props", v or {}))
        self._merge_attr_dict("Workbook protection", "workbook_metadata", self.b.wb_protection,
                              self.o.wb_protection, self.t.wb_protection, lambda v: setattr(self, "wb_protection", v))
        self._merge_attr_dict("Calculation properties", "workbook_metadata", self.b.calc_props, self.o.calc_props,
                              self.t.calc_props, lambda v: setattr(self, "calc_props", v or {}),
                              ignore={"calcId", "fullCalcOnLoad"})
        self._merge_attr_dict("Document properties", "workbook_metadata", self.b.core_props, self.o.core_props,
                              self.t.core_props, lambda v: setattr(self, "core_props", v or {}),
                              ignore=_VOLATILE_CORE | {"created"})
        # workbook-level structures we do not model (external refs, pivot caches ...)
        if not self.base_missing:
            w = self._three(self.b.wb_skeleton, self.o.wb_skeleton, self.t.wb_skeleton)
        else:
            w = "same" if self.o.wb_skeleton == self.t.wb_skeleton else "conflict"
        if w in ("t", "conflict"):
            self.conflict(
                category="unsupported",
                description=("Theirs changed workbook-level structures that cannot be merged automatically "
                             "(external links, pivot caches, workbook relationships or extensions). Choosing "
                             "'ours' keeps ours' versions of these structures and discards theirs' change to them; "
                             "alternatively take theirs' whole file."),
                base=None, ours="ours' workbook structures", theirs="theirs' workbook structures (not mergeable)",
                options=[CHOICE_OURS])

    def _merge_table_part(self, p: str) -> bool:
        """Tables on sheets whose rows/columns moved: compare each version
        with its ranges translated into output coordinates, so a table that
        only *moved* is not a conflict, and write the winner with moved
        ranges.  Returns False to fall back to the byte-level part merge."""
        owner: dict[str, str] = {}
        for side in ("b", "o", "t"):
            for key, sh in self.side_sheet[side].items():
                for tab in sh.tables:
                    if tab.part == p:
                        owner[side] = key
        key = owner.get("o") or owner.get("t") or owner.get("b")
        sp = self.space.get(key) if key else None
        if sp is None or any(owner.get(s) not in (None, key) for s in owner):
            return False
        pkgs = {"b": self.b.package, "o": self.o.package, "t": self.t.package}
        data = {s: pkgs[s].get(p) for s in ("b", "o", "t")}
        if self.base_missing or any(v is None for v in data.values()):
            return False

        def moved(side: str) -> bytes:
            return _move_table_refs(data[side], sp.to_out(side))

        try:
            sig = {s: canon(parse_xml(moved(s), p)) for s in ("b", "o", "t")}
        except Exception:  # noqa: BLE001 - unparsable table: let the byte merge report it
            return False
        w = self._three(sig["b"], sig["o"], sig["t"])
        if w == "conflict":
            from binarygit.formats.excel.tables import merge_table_xml
            try:
                new = merge_table_xml(moved("b"), moved("o"), moved("t"), p)
            except Exception:  # noqa: BLE001 - unusual table XML: the part-level merge reports it
                new = None
            if new is None:
                return False
            self.parts[p] = new
            self.part_origin[p] = "o"
            self.note("t", f"Table part {p}: changes from both branches combined (columns, ranges, settings)")
            return True
        winner = "t" if w == "t" else "o"
        new = moved(winner)
        if new != data["o"]:
            self.parts[p] = new
            self.part_origin[p] = winner
            self.note(winner, f"Table part {p}: " + ("theirs' version, " if winner == "t" else "") +
                      "ranges moved with inserted/deleted rows and columns")
        return True

    # -- objects anchored to cells (drawings, charts, comments) ----------------
    _OWNED_TYPES = {"drawing": "drawing", "comments": "comments", "vmlDrawing": "vml",
                    "threadedComment": "comments"}

    def _part_movers(self) -> dict:
        """{part path: fn(side, data) -> data in output coordinates} for parts
        whose cell coordinates move when rows/columns are inserted or deleted
        (or whose formulas name a renamed sheet)."""
        if self.base_missing:
            return {}
        renamed = any(not self._proj_noop(s) for s in ("o", "t")) or any(
            self.side_name(s, k) not in (None, self.out_name(k)) for s in ("b", "o", "t") for k in self.side_sheet[s])
        if not self.space and not renamed:
            return {}
        movers: dict = {}
        owners: dict[str, dict[str, str]] = {}
        kinds: dict[str, str] = {}
        for side in ("b", "o", "t"):
            for key, sh in self.side_sheet[side].items():
                if not sh.rels or not sh.part:
                    continue
                for r in parse_rels(sh.rels, "sheet rels"):
                    kind = self._OWNED_TYPES.get(r.type.rsplit("/", 1)[-1])
                    if kind is None or r.mode == "External":
                        continue
                    try:
                        target = Package.resolve(sh.part, r.target)
                    except Exception:  # noqa: BLE001
                        continue
                    owners.setdefault(target, {})[side] = key
                    kinds[target] = kind
        for p, own in owners.items():
            keys = set(own.values())
            if len(keys) != 1:
                continue          # the part moved between sheets: leave it to the byte-level merge
            sp = self.space.get(keys.pop())
            if sp is None:
                continue
            fn = {"drawing": anchors.move_drawing, "comments": anchors.move_comments, "vml": anchors.move_vml}[kinds[p]]
            movers[p] = lambda side, data, sp=sp, fn=fn: fn(data, sp.to_out(side))
        any_key = next(iter(self.sheets), None)
        if any_key is not None:
            for p in set(self.b.opaque_parts) | set(self.o.opaque_parts) | set(self.t.opaque_parts):
                low = p.lower()
                if "/charts/" in low and low.endswith(".xml") and "/_rels/" not in low and "/charts/chart" in low:
                    movers[p] = lambda side, data, k=any_key: anchors.move_chart(
                        data, lambda f, side=side: self.to_output(f, side, k) or f)
        return movers

    def _sheet_rel_targets(self, side: str, key: str, kind: str) -> str | None:
        sh = self.side_sheet[side].get(key)
        if sh is None or not sh.rels or not sh.part:
            return None
        for r in parse_rels(sh.rels, "sheet rels"):
            if r.mode != "External" and r.type.endswith("/" + kind):
                try:
                    return Package.resolve(sh.part, r.target)
                except Exception:  # noqa: BLE001
                    return None
        return None

    def _merge_notes(self) -> set[str]:
        """Cell notes of sheets that have them on both branches, merged note
        by note (see comments.py).  Returns the part paths handled."""
        from binarygit.formats.excel import comments as notes_mod
        handled: set[str] = set()
        if self.base_missing:
            return handled
        for key in self.side_sheet["o"]:
            cp = {s: self._sheet_rel_targets(s, key, "comments") for s in ("b", "o", "t")}
            if not cp["o"] or not cp["t"]:
                continue
            vp = {s: self._sheet_rel_targets(s, key, "vmlDrawing") for s in ("b", "o", "t")}
            pkgs = {"b": self.b.package, "o": self.o.package, "t": self.t.package}
            sp = self.space.get(key)
            try:
                sets = {}
                for s in ("b", "o", "t"):
                    c = pkgs[s].get(cp[s]) if cp[s] else None
                    v = pkgs[s].get(vp[s]) if vp[s] else None
                    if sp is not None:
                        c = anchors.move_comments(c, sp.to_out(s)) if c else c
                        v = anchors.move_vml(v, sp.to_out(s)) if v else v
                    sets[s] = notes_mod.read(c, v, cp[s] or "comments")
                choice, clashes = notes_mod.three_way(sets["b"], sets["o"], sets["t"])
                ours_vml = pkgs["o"].get(vp["o"]) if vp["o"] else None
                if sp is not None and ours_vml:
                    ours_vml = anchors.move_vml(ours_vml, sp.to_out("o"))
                new_c, new_v = notes_mod.build(sets, choice, ours_vml)
            except Exception:  # noqa: BLE001 - unusual notes: leave them to the part-level merge
                continue
            name = self.out_name(key) or self.side_name("o", key) or key
            n_t = sum(1 for r, w in choice.items() if w == "t")
            if n_t:
                self.note("t", f"{name}: {n_t} cell note(s) added, changed or removed by theirs", name)

            def write(new_c=new_c, new_v=new_v, cp=cp, vp=vp):
                if new_c != self.o.package.get(cp["o"]):
                    self.parts[cp["o"]] = new_c
                    self.part_origin[cp["o"]] = "o"
                if vp["o"] and new_v is not None and new_v != self.o.package.get(vp["o"]):
                    self.parts[vp["o"]] = new_v
                    self.part_origin[vp["o"]] = "o"
            write()
            for ref in clashes:
                c = self.conflict(category="comment", sheet=name, ref=ref,
                                  description=f"The note on {name}!{ref} changed differently on both branches",
                                  base=sets["b"].text(ref), ours=sets["o"].text(ref) or "(note removed)",
                                  theirs=sets["t"].text(ref) or "(note removed)",
                                  options=[CHOICE_OURS, CHOICE_THEIRS, CHOICE_BASE])

                def apply(ch, mv, ref=ref, sets=sets, choice=choice, ours_vml=ours_vml, write=write):
                    choice[ref] = {CHOICE_THEIRS: "t", CHOICE_BASE: "b"}.get(ch, "o")
                    nc, nv = notes_mod.build(sets, choice, ours_vml)
                    write(new_c=nc, new_v=nv)
                c.apply = apply
            handled |= {p for p in list(cp.values()) + list(vp.values()) if p}
        return handled

    def _merge_objects(self, b: dict, o: dict, t: dict, movers: dict, handled: set[str]) -> set[str]:
        """Drawings, charts and threaded comments changed on both branches,
        merged object by object (see objects.py).  Returns the parts handled
        (each part and its relationships)."""
        from binarygit.formats.excel import objects
        done: set[str] = set()
        if self.base_missing:
            return done
        pkgs = {"b": self.b.package, "o": self.o.package, "t": self.t.package}
        for p in sorted(set(b) & set(o) & set(t)):
            kind = objects.kind_of_part(p)
            if kind is None or p in handled:
                continue
            data = {s: pkgs[s].get(p) for s in ("b", "o", "t")}
            if any(v is None for v in data.values()):
                continue
            try:
                if p in movers:
                    data = {s: movers[p](s, d) for s, d in data.items()}
            except Exception:  # noqa: BLE001 - the generic part merge reports it
                continue
            if self._three(data["b"], data["o"], data["t"]) != "conflict":
                continue
            rp = Package.rels_path(p)
            rels = {s: pkgs[s].get(rp) for s in ("b", "o", "t")}
            n_before, notes_before = len(self.conflicts), len(self.notes)
            try:
                om = objects.ObjectMerge(p, kind, data, rels, lambda x: self.renames.get(x, x), self.conflicts,
                                         self.notes)
                om.build()
            except Exception:  # noqa: BLE001 - unusual XML: the part-level merge decides
                del self.conflicts[n_before:]
                del self.notes[notes_before:]
                continue

            def write(om=om, p=p, rp=rp):
                xml, rel_bytes = om.build()
                self.parts[p] = xml
                self.part_origin[p] = "o"
                if rel_bytes is not None:
                    self.parts[rp] = rel_bytes
                    self.part_origin[rp] = "o"
            write()
            for c in om.conflicts:
                c.apply = (lambda ch, mv, f=c.apply, write=write: (f(ch, mv), write()))
            label = {"drawing": "Drawing", "chart": "Chart", "threaded": "Threaded comments",
                     "persons": "Comment authors"}[kind]
            extra = f"; {om.renumbered} shape id(s) of theirs renumbered" if om.renumbered else ""
            self.note("both", f"{label} part {p}: changes from both branches combined object by object{extra}")
            done |= {p, rp}
        return done

    def _merge_moved_part(self, p: str, move) -> bool:
        """Three-way merge of a part after moving each version into output
        coordinates.  Returns False when moving changes nothing (the plain
        byte-level merge then applies)."""
        pkgs = {"b": self.b.package, "o": self.o.package, "t": self.t.package}
        data = {s: pkgs[s].get(p) for s in ("b", "o", "t")}
        try:
            moved = {s: (move(s, d) if d is not None else None) for s, d in data.items()}
        except Exception:  # noqa: BLE001 - malformed part: byte-level merge reports it
            return False
        if moved == data:
            return False
        w = self._three(moved["b"], moved["o"], moved["t"])
        kind = part_kind(p)
        if w == "conflict":
            c = self.conflict(category="part", ref=p,
                              description=f"{kind.capitalize()} part '{p}' changed differently on both branches "
                                          f"(it cannot be merged element by element)",
                              base="present" if data["b"] else "absent",
                              ours="modified" if data["o"] else "deleted",
                              theirs="modified" if data["t"] else "deleted")

            def apply(ch, mv, p=p):
                side = "t" if ch == CHOICE_THEIRS else "o"
                self.parts[p] = moved[side]
                self.part_origin[p] = side
            c.apply = apply
            self.parts[p] = moved["o"]
            self.part_origin[p] = "o"
            return True
        winner = "t" if w == "t" else "o"
        new = moved[winner]
        if new != data["o"]:
            self.parts[p] = new
            self.part_origin[p] = winner
            if winner == "t":
                self.note("t", f"{kind.capitalize()} part {p} " + ("removed" if new is None else
                                                                   "added" if data["o"] is None else "updated")
                          + " from theirs" + (", moved with inserted/deleted rows and columns" if new else ""))
            else:
                self.note("o", f"{kind.capitalize()} part {p}: moved with rows/columns inserted or deleted by theirs")
        return True

    def _plan_part_renames(self, b: dict, o: dict, t: dict) -> set[str]:
        """Parts *added* on both branches at the same path with different
        content (typical: both add a chart -> both write chart1.xml).  Ours
        keeps the name; theirs' copy is renamed and every theirs-side
        relationship is redirected to it.  Returns the paths handled."""
        all_names = {n.lower() for n in set(b) | set(o) | set(t)}
        handled: set[str] = set()
        for p in sorted(set(o) & set(t)):
            if p in b or o[p] == t[p] or p.endswith(".rels") or p.lower().endswith("vbaproject.bin"):
                continue
            new = _fresh_name(p, all_names)
            all_names.add(new.lower())
            self.renames[p] = new
            handled.add(p)
            rp = Package.rels_path(p)
            if rp in t:
                handled.add(rp)          # ours keeps its own rels at the original path
        # propagate upwards: a part added on both sides with identical bytes is still
        # a different part if its (redirected) relationships differ - e.g. two
        # identical drawing1.xml files that point at different charts
        changed = True
        while changed:
            changed = False
            for p in sorted(set(o) & set(t)):
                if p in b or p in self.renames or p.endswith(".rels") or p.lower().endswith("vbaproject.bin"):
                    continue
                rp = Package.rels_path(p)
                if rp not in t:
                    continue
                theirs_rels = self.rewrite_theirs_rels(self.t.package.get(rp), p, p)
                if theirs_rels != self.o.package.get(rp):
                    new = _fresh_name(p, all_names)
                    all_names.add(new.lower())
                    self.renames[p] = new
                    handled.update({p, rp})
                    changed = True
        movers = getattr(self, "_movers", {})
        for p, new in self.renames.items():
            data = self.t.package.get(p)
            if p in movers and data is not None:
                try:
                    data = movers[p]("t", data)
                except Exception:  # noqa: BLE001 - keep theirs' bytes
                    pass
            self.parts[new] = data
            self.part_origin[new] = "t"
            self.part_ct_src[new] = p
            rp = Package.rels_path(p)
            if rp in t:
                self.parts[Package.rels_path(new)] = self.rewrite_theirs_rels(self.t.package.get(rp), p, new)
                self.part_origin[Package.rels_path(new)] = "t"
                self.part_ct_src[Package.rels_path(new)] = rp
            self.note("t", f"{part_kind(p).capitalize()} part {p} was added on both branches; theirs' copy "
                           f"kept as {new}")
        return handled

    def rewrite_theirs_rels(self, data: bytes | None, src_old: str, src_new: str | None = None) -> bytes | None:
        """Redirect a relationships file that came from theirs to renamed parts."""
        if not data or (not self.renames and (src_new is None or src_new == src_old)):
            return data
        src_new = src_new or src_old
        rels = parse_rels(data, "rels")
        changed = False
        for r in rels:
            if r.mode == "External":
                continue
            try:
                target = Package.resolve(src_old, r.target)
            except Exception:  # noqa: BLE001
                continue
            new_target = self.renames.get(target, target)
            if new_target != target or src_new != src_old:
                rel = Package.relative(src_new, new_target)
                if rel != r.target:
                    r.target = rel
                    changed = True
        return build_rels(rels) if changed else data

    def _merge_parts(self):
        b, o, t = self.b.opaque_parts if not self.base_missing else {}, self.o.opaque_parts, self.t.opaque_parts
        movers = self._movers = self._part_movers()
        notes = self._merge_notes()
        if notes:
            b, o, t = ({k: v for k, v in d.items() if k not in notes} for d in (b, o, t))
        handled = self._plan_part_renames(b, o, t) | notes
        handled |= self._merge_objects(b, o, t, movers, handled)
        for p in sorted(set(b) | set(o) | set(t)):
            if p in handled:
                continue
            if "/tables/" in p.lower() and self._merge_table_part(p):
                continue
            if p in movers and self._merge_moved_part(p, movers[p]):
                continue
            w = self._three(b.get(p), o.get(p), t.get(p))
            if w in ("same", "o"):
                continue
            kind = part_kind(p)
            if w == "t":
                data = self.t.package.get(p) if t.get(p) else None
                if data is not None and p.endswith(".rels") and self.renames:
                    owner = _rels_owner(p)
                    data = self.rewrite_theirs_rels(data, owner, owner)
                self.parts[p] = data
                self.part_origin[p] = "t"
                self.note("t", f"{kind.capitalize()} part {p} " + ("removed" if data is None else
                                                                    "added" if p not in o else "updated") + " from theirs")
            else:
                c = self.conflict(category="part", ref=p,
                                  description=f"{kind.capitalize()} part '{p}' changed differently on both branches "
                                              f"(binary content cannot be merged)",
                                  base="present" if b.get(p) else "absent",
                                  ours="modified" if o.get(p) else "deleted",
                                  theirs="modified" if t.get(p) else "deleted")

                def apply(ch, mv, p=p):
                    if ch == CHOICE_THEIRS:
                        self.parts[p] = self.t.package.get(p)
                        self.part_origin[p] = "t"
                    else:
                        self.parts.pop(p, None)
                        self.part_origin.pop(p, None)
                c.apply = apply

    # ------------------------------------------------------------------
    # output
    # ------------------------------------------------------------------
    def build_output(self, allow_unresolved: bool = False) -> bytes:
        if self.whole_file_choice == CHOICE_OURS:
            return self.o.package.to_bytes() if not self.opts.get("ours_bytes") else self.opts["ours_bytes"]
        if self.whole_file_choice == CHOICE_THEIRS:
            return self.t.package.to_bytes() if not self.opts.get("theirs_bytes") else self.opts["theirs_bytes"]
        if self.unresolved and not allow_unresolved:
            raise ValueError(f"{len(self.unresolved)} conflict(s) are unresolved")
        from binarygit.formats.excel.writer import write_merged
        return write_merged(self)

    def validate(self, data: bytes) -> ValidationReport:
        from binarygit.formats.excel.validate import validate_output
        return validate_output(data, self)

    def to_dict(self) -> dict:
        d = super().to_dict()
        d["sheets"] = [{"name": self.sheets[k].name, "removed": self.sheets[k].removed} for k in self.order
                       if k in self.sheets]
        d["features"] = {"ours": self.o.features, "theirs": self.t.features}
        return d


_3D_REF = re.compile(r"[\w.']:[\w.' ]+!")


def _raw_may_point_at(raw: bytes, names: set[str]) -> bool:
    """Byte-level pre-check on the sheet XML: no '!' means no reference to
    another sheet; otherwise look for the names (names with characters XML
    escapes are assumed present)."""
    if b"!" not in raw:
        return False
    low = raw.lower()
    return any(any(ch in n for ch in "&<>\"'") or n.lower().encode("utf-8") in low for n in names)


def _may_point_at(formula: str, names: set[str]) -> bool:
    """Could the formula reference one of these sheets?  Conservative: an
    unqualified formula only refers to its own sheet; a qualified one is
    checked by name (3-D references always count)."""
    if "!" not in formula:
        return False
    if _3D_REF.search(formula):
        return True
    low = formula.lower()
    return any(n.lower() in low for n in names)


def _remap_range(rng: str, maps: tuple[AxisMap, AxisMap]) -> str | None:
    rm, cm = maps
    r = fx.remap_axes(rng, "#", "#", rm.map, cm.map)
    return None if r == "#REF!" else r


def _remap_sqref(sqref: str, maps: tuple[AxisMap, AxisMap]) -> str | None:
    parts = [p for p in (_remap_range(x, maps) for x in sqref.split()) if p]
    return " ".join(parts) or None


def _remap_ranges(ranges: set, maps: tuple[AxisMap, AxisMap]) -> set:
    if SheetSpace.identity_pair(maps):
        return set(ranges)
    return {r for r in (_remap_range(x, maps) for x in ranges) if r}


_REF_ATTR = re.compile(rb'(\sref=")([^"]*)(")')


def _move_table_refs(data: bytes, maps: tuple[AxisMap, AxisMap]) -> bytes:
    """Rewrite every range attribute (table, autoFilter, sortState,
    sortCondition) of a table part into output coordinates."""
    if SheetSpace.identity_pair(maps):
        return data

    def rep(m):
        new = _remap_sqref(m.group(2).decode(), maps)
        return m.group(1) + (new or m.group(2).decode()).encode() + m.group(3)
    return _REF_ATTR.sub(rep, data)


def _fresh_name(path: str, taken: set[str]) -> str:
    """xl/charts/chart1.xml -> xl/charts/chart2.xml (first free number)."""
    import posixpath
    d, base = posixpath.split(path)
    stem, ext = posixpath.splitext(base)
    m = re.match(r"^(.*?)(\d+)$", stem)
    prefix, n = (m.group(1), int(m.group(2))) if m else (stem, 1)
    while True:
        n += 1
        cand = posixpath.join(d, f"{prefix}{n}{ext}")
        if cand.lower() not in taken:
            return cand


def _rels_owner(rels_path: str) -> str:
    import posixpath
    if rels_path == "_rels/.rels":
        return ""
    d = posixpath.dirname(posixpath.dirname(rels_path))
    return posixpath.join(d, posixpath.basename(rels_path)[: -len(".rels")])


def _remap_links(links: dict[str, Hyperlink], maps: tuple[AxisMap, AxisMap]) -> dict[str, Hyperlink]:
    if SheetSpace.identity_pair(maps):
        return dict(links)
    res = {}
    for ref, h in links.items():
        new = _remap_sqref(ref, maps)
        if new:
            res[new] = h.moved(new)
    return res


def _remap_filter(el, maps: tuple[AxisMap, AxisMap]):
    """Autofilter element with its range moved into output coordinates."""
    if el is None or SheetSpace.identity_pair(maps):
        return el
    new = _remap_range(el.get("ref", ""), maps) if el.get("ref") else None
    if el.get("ref") and not new:
        return None
    e = copy.deepcopy(el)
    if new:
        e.set("ref", new)
    return e


def _remap_rules(rules: dict[str, RuleSet], maps: tuple[AxisMap, AxisMap], kind: str) -> dict[str, RuleSet]:
    """Move conditional formats / data validations (ranges *and* the
    references inside their formulas) into output coordinates."""
    if SheetSpace.identity_pair(maps):
        return dict(rules)
    from binarygit.core.xmlutil import local
    from binarygit.formats.excel.parser import cf_signature, dv_signature
    rm, cm = maps
    res: dict[str, RuleSet] = {}
    for sq, rs in rules.items():
        nsq = _remap_sqref(sq, maps)
        if not nsq:
            continue
        el = copy.deepcopy(rs.elem)
        el.set("sqref", nsq)
        holders = [ch for rule in el for ch in rule] if kind == "cf" else list(el)
        for ch in holders:
            if local(ch.tag) in ("formula", "formula1", "formula2") and ch.text:
                ch.text = fx.remap_axes(ch.text, "#", "#", rm.map, cm.map)
        sig, desc = cf_signature(el, rs.src) if kind == "cf" else dv_signature(el)
        res[nsq] = RuleSet(nsq, sig, desc, el, rs.src)
    return res


def _struct_desc(rm: AxisMap, cm: AxisMap) -> str:
    parts = []
    if rm.inserted:
        parts.append(f"rows inserted at {', '.join(map(str, rm.inserted[:8]))}")
    if rm.deleted:
        parts.append(f"rows deleted at {', '.join(map(str, rm.deleted[:8]))}")
    if cm.inserted:
        parts.append(f"columns inserted at {', '.join(col_letter(c) for c in cm.inserted[:8])}")
    if cm.deleted:
        parts.append(f"columns deleted at {', '.join(col_letter(c) for c in cm.deleted[:8])}")
    return "; ".join(parts) or "no structural change"


def _style_show(mine: dict, *others: dict) -> dict:
    keys = set()
    for o in others:
        keys |= set(style_delta(mine, o))
    return {k: mine.get(k) for k in sorted(keys)}
