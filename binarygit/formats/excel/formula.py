"""Formula reference rewriting.

This is a pragmatic tokenizer, not a full Excel grammar.  It understands:
string literals, structured references (``Table[Col]``), external workbook
indices (``[1]``), sheet-qualified references (``'My Sheet'!A1``), cell
references, ranges, whole-column (``A:C``) and whole-row (``1:3``) ranges and
absolute markers ($).  Function names such as ``LOG10(`` are not mistaken for
references because a reference may not be followed by ``(``.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Callable

from binarygit.formats.excel.refs import MAX_COL, MAX_ROW, col_index, col_letter

_SHEET = r"(?:'(?:[^']|'')+'|[A-Za-z_À-￿][\w.À-￿]*)"
_TOKEN = re.compile(
    rf"""(?P<sheet>{_SHEET}(?::{_SHEET})?!)?
    (?:
       (?P<c1d>\$?)(?P<c1>[A-Za-z]{{1,3}})(?P<r1d>\$?)(?P<r1>\d{{1,7}})
       (?::(?P<c2d>\$?)(?P<c2>[A-Za-z]{{1,3}})(?P<r2d>\$?)(?P<r2>\d{{1,7}}))?
     | (?P<cc1d>\$?)(?P<cc1>[A-Za-z]{{1,3}}):(?P<cc2d>\$?)(?P<cc2>[A-Za-z]{{1,3}})
     | (?P<rr1d>\$?)(?P<rr1>\d{{1,7}}):(?P<rr2d>\$?)(?P<rr2>\d{{1,7}})
    )""",
    re.X,
)
_BEFORE_BAD = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.$'\"")
_AFTER_BAD = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_([!")


class RefToken:
    """A parsed reference occurrence.  Coordinates are 1-based; ``None`` for the
    unused axis of whole-row / whole-column ranges."""

    __slots__ = ("sheet", "kind", "r1", "c1", "r2", "c2", "abs")

    def __init__(self, sheet, kind, r1, c1, r2, c2, abs_):
        self.sheet = sheet          # unquoted sheet name or None
        self.kind = kind            # "cell" | "area" | "cols" | "rows"
        self.r1, self.c1, self.r2, self.c2 = r1, c1, r2, c2
        self.abs = abs_             # dict of flags: r1,c1,r2,c2 -> bool

    def render(self, sheet_text: str | None) -> str:
        a = self.abs

        def cell(r, c, rk, ck):
            return f"{'$' if a[ck] else ''}{col_letter(c)}{'$' if a[rk] else ''}{r}"

        if self.kind == "cell":
            body = cell(self.r1, self.c1, "r1", "c1")
        elif self.kind == "area":
            body = f"{cell(self.r1, self.c1, 'r1', 'c1')}:{cell(self.r2, self.c2, 'r2', 'c2')}"
        elif self.kind == "cols":
            body = f"{'$' if a['c1'] else ''}{col_letter(self.c1)}:{'$' if a['c2'] else ''}{col_letter(self.c2)}"
        else:
            body = f"{'$' if a['r1'] else ''}{self.r1}:{'$' if a['r2'] else ''}{self.r2}"
        return f"{sheet_text}{body}" if sheet_text else body


def unquote_sheet(s: str) -> str:
    s = s.rstrip("!")
    if s.startswith("'") and s.endswith("'"):
        return s[1:-1].replace("''", "'")
    return s


def quote_sheet(name: str) -> str:
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", name) and not re.fullmatch(r"[A-Za-z]{1,3}\d+", name) \
            and name.upper() not in ("TRUE", "FALSE"):
        return name
    return "'" + name.replace("'", "''") + "'"


def _segments(formula: str):
    """Yield (is_code, text) chunks: string literals and bracketed sections are
    returned as non-code so references inside them are never rewritten."""
    i, n, start = 0, len(formula), 0
    while i < n:
        ch = formula[i]
        if ch == '"':
            if i > start:
                yield True, formula[start:i]
            j = i + 1
            while j < n:
                if formula[j] == '"':
                    if j + 1 < n and formula[j + 1] == '"':
                        j += 2
                        continue
                    break
                j += 1
            yield False, formula[i:j + 1]
            i = start = j + 1
            continue
        if ch == "[":
            # keep "Sheet!" prefix of external refs together: treat bracket block as opaque
            if i > start:
                yield True, formula[start:i]
            depth, j = 0, i
            while j < n:
                if formula[j] == "[":
                    depth += 1
                elif formula[j] == "]":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            yield False, formula[i:j + 1]
            i = start = j + 1
            continue
        i += 1
    if start < n:
        yield True, formula[start:]


def transform(formula: str, fn: Callable[[RefToken], str | None]) -> str:
    """Call ``fn`` for each reference; if it returns a string, that text
    replaces the reference."""
    if not formula:
        return formula
    out = []
    for is_code, chunk in _segments(formula):
        if not is_code:
            out.append(chunk)
            continue
        pos = 0
        res = []
        for m in _TOKEN.finditer(chunk):
            s, e = m.start(), m.end()
            if s > 0 and chunk[s - 1] in _BEFORE_BAD:
                continue
            if e < len(chunk) and chunk[e] in _AFTER_BAD:
                continue
            tok = _make_token(m)
            if tok is None:
                continue
            rep = fn(tok)
            if rep is None:
                continue
            res.append(chunk[pos:s])
            res.append(rep)
            pos = e
        res.append(chunk[pos:])
        out.append("".join(res))
    return "".join(out)


def _make_token(m: re.Match) -> RefToken | None:
    g = m.groupdict()
    sheet = unquote_sheet(g["sheet"]) if g["sheet"] else None
    if g["c1"]:
        c1, r1 = col_index(g["c1"]), int(g["r1"])
        if c1 > MAX_COL or r1 > MAX_ROW or r1 == 0:
            return None
        if g["c2"]:
            c2, r2 = col_index(g["c2"]), int(g["r2"])
            if c2 > MAX_COL or r2 > MAX_ROW or r2 == 0:
                return None
            return RefToken(sheet, "area", r1, c1, r2, c2,
                            {"r1": bool(g["r1d"]), "c1": bool(g["c1d"]), "r2": bool(g["r2d"]), "c2": bool(g["c2d"])})
        return RefToken(sheet, "cell", r1, c1, r1, c1,
                        {"r1": bool(g["r1d"]), "c1": bool(g["c1d"]), "r2": bool(g["r1d"]), "c2": bool(g["c1d"])})
    if g["cc1"]:
        c1, c2 = col_index(g["cc1"]), col_index(g["cc2"])
        if c1 > MAX_COL or c2 > MAX_COL:
            return None
        return RefToken(sheet, "cols", None, c1, None, c2,
                        {"r1": False, "c1": bool(g["cc1d"]), "r2": False, "c2": bool(g["cc2d"])})
    r1, r2 = int(g["rr1"]), int(g["rr2"])
    if r1 == 0 or r2 == 0:
        return None
    return RefToken(sheet, "rows", r1, None, r2, None,
                    {"r1": bool(g["rr1d"]), "c1": False, "r2": bool(g["rr2d"]), "c2": False})


def _sheet_text(tok: RefToken, original_sheet_name: str | None) -> str | None:
    if tok.sheet is None:
        return None
    return quote_sheet(original_sheet_name if original_sheet_name is not None else tok.sheet) + "!"


# ---------------------------------------------------------------------------
# public operations
# ---------------------------------------------------------------------------

def shift_relative(formula: str, drow: int, dcol: int) -> str:
    """Translate relative references by (drow, dcol) - used to expand shared
    formulas and when copying a formula to another cell."""
    if not drow and not dcol:
        return formula

    def fn(t: RefToken):
        a = t.abs
        if t.r1 is not None:
            if not a["r1"]:
                t.r1 += drow
            if not a["r2"]:
                t.r2 += drow
        if t.c1 is not None:
            if not a["c1"]:
                t.c1 += dcol
            if not a["c2"]:
                t.c2 += dcol
        vals = [v for v in (t.r1, t.r2) if v is not None]
        cols = [v for v in (t.c1, t.c2) if v is not None]
        if any(v < 1 or v > MAX_ROW for v in vals) or any(v < 1 or v > MAX_COL for v in cols):
            return "#REF!"
        return t.render(_sheet_text(t, None))

    return transform(formula, fn)


def remap_axes(formula: str, formula_sheet: str, target_sheet: str,
               row_map: Callable[[int], int | None] | None,
               col_map: Callable[[int], int | None] | None) -> str:
    """Rewrite references that point at ``target_sheet`` after rows/columns
    were inserted or deleted there.  ``row_map``/``col_map`` map an old index to
    its new index (None if deleted)."""

    def map_span(lo, hi, fn, limit):
        if fn is None:
            return lo, hi
        # first surviving index >= lo, last surviving <= hi
        nlo = None
        for i in range(lo, min(hi, lo + 100_000) + 1):
            v = fn(i)
            if v is not None:
                nlo = v
                break
        nhi = None
        for i in range(hi, max(lo, hi - 100_000) - 1, -1):
            v = fn(i)
            if v is not None:
                nhi = v
                break
        if nlo is None or nhi is None or nlo > nhi:
            return None
        return nlo, min(nhi, limit)

    def fn(t: RefToken):
        sheet = t.sheet if t.sheet is not None else formula_sheet
        if sheet != target_sheet:
            return None
        if t.kind in ("cell", "area", "rows"):
            span = map_span(t.r1, t.r2, row_map, MAX_ROW)
            if span is None:
                return "#REF!"
            t.r1, t.r2 = span
        if t.kind in ("cell", "area", "cols"):
            span = map_span(t.c1, t.c2, col_map, MAX_COL)
            if span is None:
                return "#REF!"
            t.c1, t.c2 = span
        if t.kind == "cell" and (t.r1 != t.r2 or t.c1 != t.c2):
            t.kind = "area"
        return t.render(_sheet_text(t, None))

    return transform(formula, fn)


def rename_sheet(formula: str, old: str, new: str) -> str:
    return rename_sheets(formula, {old: new})


def rename_sheets(formula: str, mapping: dict[str, str]) -> str:
    """Rename several sheets in one pass (safe for swaps A<->B)."""
    if not mapping or not formula:
        return formula

    def fn(t: RefToken):
        if t.sheet is not None and t.sheet in mapping and mapping[t.sheet] != t.sheet:
            return t.render(quote_sheet(mapping[t.sheet]) + "!")
        return None

    return transform(formula, fn)


@lru_cache(maxsize=262_144)
def strip_refs(formula: str) -> str:
    """Formula with every reference replaced by a placeholder (structure
    signature, insensitive to row/column shifts)."""
    return transform(formula, lambda t: "§")


@lru_cache(maxsize=65_536)
def _referenced_sheets(formula: str) -> frozenset[str]:
    found: set[str] = set()

    def fn(t: RefToken):
        if t.sheet:
            found.add(t.sheet)
        return None

    transform(formula, fn)
    return frozenset(found)


def referenced_sheets(formula: str) -> set[str]:
    return set(_referenced_sheets(formula))


def _referenced_sheets_uncached(formula: str) -> set[str]:
    found: set[str] = set()

    def fn(t: RefToken):
        if t.sheet:
            found.add(t.sheet)
        return None

    transform(formula, fn)
    return found


def to_r1c1(formula: str, row: int, col: int) -> str:
    """Position-independent form of a formula: relative references become
    offsets from the formula's own cell (R[-1]C[2]), absolute ones stay
    absolute (R5C3).  Two cells with the same R1C1 text compute "the same
    thing" relative to where they are - e.g. =B2+C2 in D2 and =B3+C3 in D3."""

    def axis(v, absolute, own, letter):
        if v is None:
            return ""
        return f"{letter}{v}" if absolute else (f"{letter}[{v - own}]" if v != own else letter)

    def fn(t: RefToken):
        a = t.abs
        if t.kind == "cols":
            body = f"{axis(t.c1, a['c1'], col, 'C')}:{axis(t.c2, a['c2'], col, 'C')}"
        elif t.kind == "rows":
            body = f"{axis(t.r1, a['r1'], row, 'R')}:{axis(t.r2, a['r2'], row, 'R')}"
        else:
            first = axis(t.r1, a["r1"], row, "R") + axis(t.c1, a["c1"], col, "C")
            body = first if t.kind == "cell" else first + ":" + axis(t.r2, a["r2"], row, "R") + axis(t.c2, a["c2"], col, "C")
        return (quote_sheet(t.sheet) + "!" if t.sheet else "") + body

    return transform(formula, fn)
