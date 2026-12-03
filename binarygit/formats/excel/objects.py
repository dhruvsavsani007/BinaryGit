"""Objects of a workbook changed on both branches, merged one by one.

A drawing part (all shapes, pictures and chart frames of one sheet), a
chart, the threaded comments of a sheet and the workbook's list of comment
authors are XML parts.  When both branches changed the same part, it is
merged as an XML tree (see :mod:`binarygit.formats.treemerge`) instead of
being one conflict for the whole part:

* drawings - shape by shape (identified by their shape id): one branch moves
  a chart while the other adds a picture, or both edit different shapes;
  the text of a shape is merged word by word;
* charts - element by element, series by series (``c:idx``); the cached
  values Excel keeps in a chart are derived data and never conflict;
* threaded comments and people - comment by comment (their GUIDs).

Relationship ids (``r:id``, ``r:embed``) are numbered independently on each
branch, so before merging they are replaced by what they point at, and the
merged part gets a fresh relationships file.  Shapes both branches added
with the same id get a new id on theirs' side.
"""

from __future__ import annotations

from typing import Callable

from binarygit.core.model import Conflict, MergeNote
from binarygit.core.opc import Package, Rel, build_rels, parse_rels
from binarygit.core.xmltree import XDoc, XNode, parse
from binarygit.formats.treemerge import Profile, TreeMerger

REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_KEY = "\x00rel:"                                  # placeholder prefix for a normalised relationship id

# drawings are written with an ``xdr:`` prefix by Excel and a default namespace by other tools:
# elements are matched by local name
ANCHORS = {"twoCellAnchor", "oneCellAnchor", "absoluteAnchor"}
SHAPES = {"sp", "pic", "graphicFrame", "grpSp", "cxnSp"}


def _local(n: XNode) -> str:
    return n.tag.rsplit(":", 1)[-1] if n.kind == "el" else ""


def kind_of_part(p: str) -> str | None:
    low = p.lower()
    if "/_rels/" in low or not low.endswith(".xml"):
        return None
    if "/drawings/drawing" in low:
        return "drawing"
    if "/charts/chart" in low:
        return "chart"
    if "/threadedcomments/" in low:
        return "threaded"
    if "/persons/" in low:
        return "persons"
    return None


# --------------------------------------------------------------------------- profiles

def _cnvpr(n: XNode) -> XNode | None:
    """The non-visual properties (id, name) of a shape or anchor."""
    shape = n if _local(n) in SHAPES else next((c for c in n.kids() if _local(c) in SHAPES), None)
    if shape is None:
        return None
    nv = next((c for c in shape.kids() if _local(c).startswith("nv")), None)
    return next((c for c in nv.kids() if _local(c) == "cNvPr"), None) if nv is not None else None


class DrawingProfile(Profile):
    def ident(self, n: XNode) -> str | None:
        if _local(n) in ANCHORS or _local(n) in SHAPES:
            p = _cnvpr(n)
            if p is not None and "id" in p.attrs:
                return f"shape={p.attrs['id']}"
        return None

    def atomic(self, n: XNode) -> bool:
        return _local(n) in ("from", "to", "pos", "ext", "xfrm", "p", "blip")

    def merge_atomic(self, b: XNode, o: XNode, t: XNode) -> XNode | None:
        if o.tag != "a:p":
            return None
        from binarygit.formats.ooxml.runmerge import DRAWINGML, merge_paragraph
        return merge_paragraph(b, o, t, DRAWINGML)

    def kind_of(self, n: XNode) -> str:
        # a shape, or its position / size
        return "shape" if _local(n) in ANCHORS | SHAPES | {"from", "to", "pos", "ext", "xfrm"} else "drawing"

    def where(self, n: XNode, path: str) -> str:
        p = _cnvpr(n) if n.kind == "el" else None
        if p is not None:
            return f"shape “{p.attrs.get('name', p.attrs.get('id'))}”"
        return path


CACHES = {"numCache", "strCache", "multiLvlStrCache"}


class ChartProfile(Profile):
    def ident(self, n: XNode) -> str | None:
        if _local(n) in ("ser", "dLbl", "dPt", "legendEntry"):
            idx = next((x for x in n.kids() if _local(x) == "idx"), None)
            if idx is not None:
                return f"idx={idx.attrs.get('val')}"
        if _local(n) in ("axId", "crossAx"):
            return f"val={n.attrs.get('val')}"
        return None

    def ignore_node(self, n: XNode) -> bool:
        return _local(n) in CACHES

    def prefer_ours(self, n: XNode) -> bool:
        # what Excel last drew: it reads the cells again when it recalculates
        return _local(n) in CACHES

    def atomic(self, n: XNode) -> bool:
        return _local(n) in ("f", "p")

    def merge_atomic(self, b: XNode, o: XNode, t: XNode) -> XNode | None:
        if o.tag != "a:p":
            return None
        from binarygit.formats.ooxml.runmerge import DRAWINGML, merge_paragraph
        return merge_paragraph(b, o, t, DRAWINGML)

    def kind_of(self, n: XNode) -> str:
        return "series" if _local(n) == "ser" else "chart"


class ThreadedProfile(Profile):
    def ident(self, n: XNode) -> str | None:
        if n.tag.endswith(("threadedComment", "person")) and "id" in n.attrs:
            return f"id={n.attrs['id']}"
        return None

    def atomic(self, n: XNode) -> bool:
        return n.tag.endswith(("text", "mentions"))

    def kind_of(self, n: XNode) -> str:
        return "comment"

    def where(self, n: XNode, path: str) -> str:
        if n.kind == "el" and n.tag.endswith("threadedComment"):
            return f"comment on {n.attrs.get('ref', '?')}"
        return path

    def describe(self, n: XNode | None):
        if n is not None and _local(n) == "threadedComment":
            t = next((c for c in n.kids() if _local(c) == "text"), None)
            return "".join(t.itertext()) if t is not None else ""
        if n is not None and _local(n) == "text":
            return "".join(n.itertext())
        return super().describe(n)


PROFILES: dict[str, Callable[[], Profile]] = {"drawing": DrawingProfile, "chart": ChartProfile,
                                              "threaded": ThreadedProfile, "persons": ThreadedProfile}


# --------------------------------------------------------------------------- relationships

def _rel_prefixes(root: XNode) -> set[str]:
    """Prefixes bound to the relationships namespace anywhere in the part."""
    return {k[6:] + ":" for n in root.iter() for k, v in n.attrs.items() if k.startswith("xmlns:") and v == REL_NS}


def _normalise(root: XNode, rels: dict[str, str]) -> set[str]:
    """Replace relationship ids by keys of what they point at; returns the keys used."""
    pre = tuple(_rel_prefixes(root))
    used: set[str] = set()
    if not pre:
        return used
    for n in root.iter():
        for k, v in list(n.attrs.items()):
            if k.startswith(pre) and v in rels:
                n.attrs[k] = rels[v]
                used.add(rels[v])
    return used


def _rel_key(r: Rel, src: str, retarget: Callable[[str], str]) -> str:
    if r.mode == "External":
        return f"{_KEY}{r.type}|{r.target}|External"
    return f"{_KEY}{r.type}|{retarget(Package.resolve(src, r.target))}|Internal"


def _renumber_shapes(o: XNode, t: XNode, b: XNode | None) -> int:
    """Shapes both branches added with the same id: theirs' get new ids
    (and their connector references follow).  Returns how many."""
    def ids(root: XNode | None) -> dict[str, XNode]:
        out = {}
        if root is None:
            return out
        for n in root.iter():
            if _local(n) == "cNvPr":
                out.setdefault(n.attrs.get("id", ""), n)
        return out
    ib, io, it = ids(b), ids(o), ids(t)
    taken = {int(x) for x in list(ib) + list(io) + list(it) if x.isdigit()}
    nxt = max(taken, default=0) + 1
    remap: dict[str, str] = {}
    for i in it:
        if i in ib or i not in io:
            continue
        if io[i].attrs.get("name") == it[i].attrs.get("name"):
            continue                                 # the same shape added on both sides
        remap[i] = str(nxt)
        nxt += 1
    if not remap:
        return 0
    for n in t.iter():
        if _local(n) in ("cNvPr", "stCxn", "endCxn") and n.attrs.get("id") in remap:
            n.attrs["id"] = remap[n.attrs["id"]]
    return len(remap)


# --------------------------------------------------------------------------- merge

class ObjectMerge:
    """One XML part (and its relationships) merged as a tree."""

    def __init__(self, part: str, kind: str, data: dict[str, bytes | None], rels: dict[str, bytes | None],
                 retarget_t: Callable[[str], str], conflicts: list[Conflict], notes: list[MergeNote]):
        self.part, self.kind = part, kind
        self.docs = {s: parse(data[s], part) for s in ("b", "o", "t")}
        self.ours_rels = parse_rels(rels["o"], part) if rels.get("o") else []
        ident = lambda x: x  # noqa: E731
        keys: dict[str, dict[str, str]] = {}
        self.used: dict[str, set[str]] = {}
        for s in ("b", "o", "t"):
            rl = parse_rels(rels[s], part) if rels.get(s) else []
            keys[s] = {r.id: _rel_key(r, part, retarget_t if s == "t" else ident) for r in rl}
            self.used[s] = _normalise(self.docs[s].root, keys[s])
        self.ours_map = {keys["o"][r.id]: r for r in self.ours_rels}
        self.renumbered = _renumber_shapes(self.docs["o"].root, self.docs["t"].root, self.docs["b"].root) \
            if kind == "drawing" else 0
        self.retarget_t = retarget_t
        first = len(conflicts)
        self.tm = TreeMerger(PROFILES[kind](), conflicts, notes, part)
        self.tm.merge(self.docs["b"].root, self.docs["o"].root, self.docs["t"].root)
        self.conflicts = conflicts[first:]

    def build(self) -> tuple[bytes, bytes | None]:
        """(part bytes, relationships bytes) for the current resolutions."""
        self.tm.finalize()
        root = self.tm.result_root().copy()
        used: list[str] = []
        for n in root.iter():
            for v in n.attrs.values():
                if v.startswith(_KEY) and v not in used:
                    used.append(v)
        ours = self.ours_map
        out: list[Rel] = []
        ids: dict[str, str] = {}
        taken = {r.id for r in self.ours_rels}
        # ours' relationships the merged part no longer refers to are dropped (a removed picture);
        # those ours never referred to from the XML (chart style, colours) are kept
        for k, r in ours.items():
            if k in used or k not in self.used["o"]:
                out.append(Rel(r.id, r.type, r.target, r.mode))
                ids[k] = r.id
        n = 1
        for k in used:
            if k in ids:
                continue
            while f"rId{n}" in taken:
                n += 1
            typ, target, mode = k[len(_KEY):].split("|", 2)
            rid = f"rId{n}"
            taken.add(rid)
            out.append(Rel(rid, typ, target if mode == "External" else Package.relative(self.part, target), mode))
            ids[k] = rid
        for x in root.iter():
            for k, v in list(x.attrs.items()):
                if v.startswith(_KEY):
                    x.attrs[k] = ids[v]
        d = self.docs["o"]
        xml = XDoc(d.prolog, root, d.epilog, d.crlf, d.slash, d.encoding).to_bytes()
        return xml, (build_rels(out) if out or self.ours_rels else None)

