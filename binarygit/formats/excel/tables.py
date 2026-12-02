"""Excel table parts (xl/tables/tableN.xml) changed on both branches.

The three versions must already be moved into output coordinates.  They are
merged element by element: columns by their ``id`` (a column added on one
branch and a column renamed or given a formula on the other both survive),
attributes one by one.  Range attributes (the table's ``ref``, its filter
and sort ranges) are merged corner by corner, so a table that one branch
extended downwards and the other widened covers both.  Returns None when the
branches really clash (the caller then reports the part as a conflict).
"""

from __future__ import annotations

from binarygit.core.model import Conflict
from binarygit.core.xmltree import XDoc, XNode, parse
from binarygit.formats.excel.refs import parse_range, range_str
from binarygit.formats.treemerge import Profile, TreeMerger, materialize

RANGE_ATTRS = ("ref",)


class TableProfile(Profile):
    def ident(self, n: XNode) -> str | None:
        if n.local() in ("tableColumn",):
            v = n.attrs.get("id")
            return f"id={v}" if v is not None else None
        if n.local() in ("sortCondition",):
            return None
        return None

    def ignore_attr(self, name: str) -> bool:
        # recomputed after the merge
        return name in RANGE_ATTRS or name == "count"


def _first(root: XNode, local: str, nth: int) -> XNode | None:
    found = [n for n in root.iter() if n.kind == "el" and n.local() == local]
    return found[nth] if nth < len(found) else None


def _merge_range(b: str | None, o: str | None, t: str | None) -> str | None:
    if o == t or t == b:
        return o
    if o == b:
        return t
    if not (b and o and t):
        raise ValueError("range removed on one branch")
    eb, eo, et = parse_range(b), parse_range(o), parse_range(t)
    out = []
    for x, y, z in zip(eb, eo, et, strict=True):
        if y == z or z == x:
            out.append(y)
        elif y == x:
            out.append(z)
        else:
            raise ValueError("the same edge moved differently")
    return range_str(*out)


def merge_table_xml(b: bytes, o: bytes, t: bytes, name: str = "table") -> bytes | None:
    db, do, dt = parse(b, name), parse(o, name), parse(t, name)
    conflicts: list[Conflict] = []
    tm = TreeMerger(TableProfile(), conflicts, [], name)
    tm.merge(db.root, do.root, dt.root)
    if conflicts:
        return None
    tm.finalize()
    root = materialize(tm.result_root())
    # ranges, corner by corner (matched by element name and position)
    seen: dict[str, int] = {}
    for el in root.iter():
        if el.kind != "el" or not any(a in el.attrs for a in RANGE_ATTRS):
            continue
        k = el.local()
        i = seen.get(k, 0)
        seen[k] = i + 1
        src = [_first(d.root, k, i) for d in (db, do, dt)]
        for a in RANGE_ATTRS:
            if a not in el.attrs:
                continue
            vals = [s.attrs.get(a) if s is not None else None for s in src]
            try:
                v = _merge_range(*vals)
            except ValueError:
                return None
            if v is None:
                el.attrs.pop(a, None)
            else:
                el.attrs[a] = v
    # column ids unique, counts right
    for cols in (n for n in root.iter() if n.kind == "el" and n.local() == "tableColumns"):
        kids = [c for c in cols.kids() if c.kind == "el" and c.local() == "tableColumn"]
        ids: set[str] = set()
        top = max((int(c.attrs["id"]) for c in kids if c.attrs.get("id", "").isdigit()), default=0)
        for c in kids:
            if c.attrs.get("id") in ids:
                top += 1
                c.attrs["id"] = str(top)
            ids.add(c.attrs.get("id", ""))
        names = [c.attrs.get("name") for c in kids]
        if len(set(names)) != len(names):
            return None                  # two columns with the same name: Excel refuses the file
        if "count" in cols.attrs:
            cols.attrs["count"] = str(len(kids))
    return XDoc(do.prolog, root, do.epilog, do.crlf, do.slash, do.encoding).to_bytes()
