"""Move sheet-attached objects when rows/columns are inserted or deleted.

Drawings (charts, images, shapes), cell comments (and their legacy VML
shapes), threaded comments and chart series formulas all store cell
coordinates outside the sheet XML.  When the other branch inserts rows, the
merged sheet's cells move, so these coordinates have to move with them -
otherwise a chart stays where it was while its data slides away, and a
comment ends up on the wrong cell.

Every function rewrites only the coordinates, byte for byte in place, and
leaves the rest of the part untouched.  Maps are ``(rows, cols)`` AxisMaps
from one version into the output space (1-based).
"""

from __future__ import annotations

import re
from typing import Callable
from xml.sax.saxutils import escape, unescape

from binarygit.formats.excel.align import AxisMap
from binarygit.formats.excel.refs import parse_ref, ref as a1

Maps = tuple[AxisMap, AxisMap]
_ENT = {"&quot;": '"', "&apos;": "'"}


def is_identity(maps: Maps) -> bool:
    return maps[0].is_identity and maps[1].is_identity


def _map1(m: AxisMap, i: int) -> int | None:
    """1-based index -> output index, None if deleted."""
    return m.map(i)


def _map0_or_next(m: AxisMap, i0: int) -> tuple[int, bool]:
    """0-based anchor index -> output 0-based index.  A deleted row/column
    moves the edge to the next surviving one; the bool says it moved that way
    (the offset inside the cell is then reset)."""
    j = m.map(i0 + 1)
    if j is not None:
        return j - 1, False
    k = i0 + 2
    limit = max(m.n_old, i0) + 2
    while k <= limit:
        j = m.map(k)
        if j is not None:
            return j - 1, True
        k += 1
    return i0 + (m.n_new - m.n_old), True


# --------------------------------------------------------------------------- drawings

_ANCHOR = re.compile(rb"<((?:[\w.-]+:)?)(twoCellAnchor|oneCellAnchor)\b([^>]*)>(.*?)</\1\2>", re.S)
_EDGE = re.compile(rb"<((?:[\w.-]+:)?)(from|to)>(.*?)</\1\2>", re.S)
_POS = re.compile(rb"<((?:[\w.-]+:)?)(col|row|colOff|rowOff)>\s*(-?\d+)\s*</\1\2>")
_EDIT_AS = re.compile(rb'\beditAs="([^"]*)"')


def _edge_values(body: bytes) -> dict[str, int]:
    return {m.group(2).decode(): int(m.group(3)) for m in _POS.finditer(body)}


def _set_edge(body: bytes, vals: dict[str, int]) -> bytes:
    def rep(m):
        k = m.group(2).decode()
        if k not in vals:
            return m.group(0)
        p = m.group(1)
        return b"<" + p + m.group(2) + b">" + str(vals[k]).encode() + b"</" + p + m.group(2) + b">"
    return _POS.sub(rep, body)


def move_drawing(data: bytes, maps: Maps) -> bytes:
    """Re-anchor every two-cell / one-cell anchor of a drawing part.

    ``editAs`` follows Excel: twoCell (default) moves and resizes with the
    cells, oneCell moves but keeps its size, absolute stays put."""
    if is_identity(maps):
        return data
    rm, cm = maps

    def anchor(m):
        kind, attrs, inner = m.group(2), m.group(3), m.group(4)
        ea = _EDIT_AS.search(attrs)
        edit_as = ea.group(1).decode() if ea else ("twoCell" if kind == b"twoCellAnchor" else "oneCell")
        if edit_as == "absolute":
            return m.group(0)
        edges = {e.group(2).decode(): _edge_values(e.group(3)) for e in _EDGE.finditer(inner)}
        if "from" not in edges or "row" not in edges["from"] or "col" not in edges["from"]:
            return m.group(0)
        new: dict[str, dict[str, int]] = {}
        f = edges["from"]
        r, r_moved = _map0_or_next(rm, f["row"])
        c, c_moved = _map0_or_next(cm, f["col"])
        new["from"] = {"row": r, "col": c}
        if r_moved:
            new["from"]["rowOff"] = 0
        if c_moved:
            new["from"]["colOff"] = 0
        dr, dc = r - f["row"], c - f["col"]
        t = edges.get("to")
        if t and "row" in t and "col" in t:
            if edit_as == "oneCell":
                new["to"] = {"row": t["row"] + dr, "col": t["col"] + dc}
            else:
                tr, tr_moved = _map0_or_next(rm, t["row"])
                tc, tc_moved = _map0_or_next(cm, t["col"])
                new["to"] = {"row": max(tr, r), "col": max(tc, c)}
                if tr_moved:
                    new["to"]["rowOff"] = 0
                if tc_moved:
                    new["to"]["colOff"] = 0
        if all({k: edges[e].get(k) for k in v} == v for e, v in new.items()):
            return m.group(0)

        def edge(e):
            return e.group(0).replace(e.group(3), _set_edge(e.group(3), new[e.group(2).decode()])) \
                if e.group(2).decode() in new else e.group(0)
        return m.group(0).replace(inner, _EDGE.sub(edge, inner))

    return _ANCHOR.sub(anchor, data)


# --------------------------------------------------------------------------- charts

_FORMULA = re.compile(rb"<((?:[\w.-]+:)?)f(\s[^>]*)?>([^<]*)</\1f>")


def move_chart(data: bytes, remap: Callable[[str], str]) -> bytes:
    """Rewrite the series / title formulas (``<c:f>``) of a chart part."""
    def rep(m):
        text = unescape(m.group(3).decode("utf-8"), _ENT)
        new = remap(text)
        if new == text:
            return m.group(0)
        p = m.group(1)
        return b"<" + p + b"f" + (m.group(2) or b"") + b">" + escape(new).encode("utf-8") + b"</" + p + b"f>"
    return _FORMULA.sub(rep, data)


# --------------------------------------------------------------------------- comments

_COMMENT = re.compile(rb'<((?:[\w.-]+:)?)(comment|threadedComment)\b([^>]*?)\bref="([^"]*)"([^>]*?)(/>|>.*?</\1\2>)', re.S)


def _move_ref(ref: str, maps: Maps) -> str | None:
    try:
        r, c = parse_ref(ref)
    except Exception:  # noqa: BLE001 - not a cell reference: leave it
        return ref
    nr, nc = _map1(maps[0], r), _map1(maps[1], c)
    if nr is None or nc is None:
        return None
    return a1(nr, nc)


def move_comments(data: bytes, maps: Maps) -> bytes:
    """Move the ``ref`` of every comment / threaded comment; comments on a
    deleted cell are removed with it, as Excel does."""
    if is_identity(maps):
        return data

    def rep(m):
        new = _move_ref(m.group(4).decode(), maps)
        if new is None:
            return b""
        if new == m.group(4).decode():
            return m.group(0)
        s = m.group(0)
        start = m.start(4) - m.start(0)
        return s[:start] + new.encode() + s[start + len(m.group(4)):]
    return _COMMENT.sub(rep, data)


_VML_SHAPE = re.compile(rb"<((?:[\w.-]+:)?)shape\b[^>]*>.*?</\1shape>", re.S)
_VML_ROW = re.compile(rb"<((?:[\w.-]+:)?)Row>\s*(\d+)\s*</\1Row>")
_VML_COL = re.compile(rb"<((?:[\w.-]+:)?)Column>\s*(\d+)\s*</\1Column>")
_VML_ANCHOR = re.compile(rb"(<(?:[\w.-]+:)?Anchor>)([^<]*)(</(?:[\w.-]+:)?Anchor>)")


def move_vml(data: bytes, maps: Maps) -> bytes:
    """Move the note shapes of a legacy VML drawing (the boxes that show
    cell comments) with their cells; shapes of deleted cells are removed."""
    if is_identity(maps):
        return data
    rm, cm = maps

    def shape(m):
        s = m.group(0)
        mr, mc = _VML_ROW.search(s), _VML_COL.search(s)
        if not mr or not mc:
            return s
        r0, c0 = int(mr.group(2)), int(mc.group(2))
        nr, nc = _map1(rm, r0 + 1), _map1(cm, c0 + 1)
        if nr is None or nc is None:
            return b""
        dr, dc = nr - 1 - r0, nc - 1 - c0
        if not dr and not dc:
            return s
        s = _VML_ROW.sub(lambda x: b"<" + x.group(1) + b"Row>" + str(r0 + dr).encode() + b"</" + x.group(1) + b"Row>", s, 1)
        s = _VML_COL.sub(lambda x: b"<" + x.group(1) + b"Column>" + str(c0 + dc).encode() + b"</" + x.group(1) + b"Column>", s, 1)

        def anchor(a):
            nums = [x.strip() for x in a.group(2).decode().split(",")]
            if len(nums) != 8 or not all(x.lstrip("-").isdigit() for x in nums):
                return a.group(0)
            v = [int(x) for x in nums]
            v[0] += dc
            v[4] += dc
            v[2] += dr
            v[6] += dr
            return a.group(1) + ", ".join(map(str, v)).encode() + a.group(3)
        return _VML_ANCHOR.sub(anchor, s, 1)

    return _VML_SHAPE.sub(shape, data)
