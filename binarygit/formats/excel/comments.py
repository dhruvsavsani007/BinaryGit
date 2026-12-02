"""Cell comments (notes) merged comment by comment.

A sheet's notes live in two parts: ``xl/comments/commentN.xml`` (author and
text, keyed by cell) and a legacy VML drawing with one note shape per cell
(position and size of the yellow box).  Both are merged per cell: a note
added, edited or removed on one branch is taken from that branch, the same
note changed differently on both is a conflict.  The parts must already be
moved into output coordinates (``anchors.move_comments`` / ``move_vml``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from binarygit.core.xmltree import XDoc, XNode, fragment, parse
from binarygit.formats.excel.refs import parse_ref, ref as a1


@dataclass
class NoteSet:
    doc: XDoc | None
    authors: list[str] = field(default_factory=list)
    by_ref: dict[str, XNode] = field(default_factory=dict)
    shapes: dict[str, bytes] = field(default_factory=dict)       # ref -> VML <v:shape> block

    def author(self, ref: str) -> str:
        n = self.by_ref[ref]
        try:
            return self.authors[int(n.attrs.get("authorId", "0"))]
        except (ValueError, IndexError):
            return ""

    def sig(self, ref: str):
        if ref not in self.by_ref:
            return None
        n = self.by_ref[ref].copy()
        n.attrs.pop("authorId", None)
        n.attrs.pop("ref", None)
        return self.author(ref), fragment(n)

    def text(self, ref: str) -> str | None:
        if ref not in self.by_ref:
            return None
        body = "".join(self.by_ref[ref].itertext()).strip()
        who = self.author(ref)
        return f"{who}: {body}" if who else body


_SHAPE = re.compile(rb"<((?:[\w.-]+:)?)shape\b[^>]*>.*?</\1shape>", re.S)
_ROW = re.compile(rb"<(?:[\w.-]+:)?Row>\s*(\d+)\s*</(?:[\w.-]+:)?Row>")
_COL = re.compile(rb"<(?:[\w.-]+:)?Column>\s*(\d+)\s*</(?:[\w.-]+:)?Column>")
_NOTE = re.compile(rb'ObjectType="Note"')
_SID = re.compile(rb"_x0000_s(\d+)")


def note_shapes(vml: bytes | None) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for m in _SHAPE.finditer(vml or b""):
        s = m.group(0)
        if not _NOTE.search(s):
            continue
        r, c = _ROW.search(s), _COL.search(s)
        if r and c:
            out[a1(int(r.group(1)) + 1, int(c.group(1)) + 1)] = s
    return out


def read(comments: bytes | None, vml: bytes | None, name: str = "comments") -> NoteSet:
    if not comments:
        return NoteSet(None, shapes=note_shapes(vml))
    doc = parse(comments, name)
    ns = NoteSet(doc, shapes=note_shapes(vml))
    for el in doc.root.iter():
        if el.local() == "author":
            ns.authors.append("".join(el.itertext()))
        elif el.local() == "comment" and "ref" in el.attrs:
            ns.by_ref[el.attrs["ref"]] = el
    return ns


def three_way(b: NoteSet, o: NoteSet, t: NoteSet) -> tuple[dict[str, str], list[str]]:
    """({ref: winning side 'o'|'t'}, [conflicting refs]).  A ref whose winner
    has no note is deleted."""
    choice: dict[str, str] = {}
    conflicts: list[str] = []
    for ref in set(b.by_ref) | set(o.by_ref) | set(t.by_ref):
        sb, so, st = b.sig(ref), o.sig(ref), t.sig(ref)
        if so == st or st == sb:
            choice[ref] = "o"
        elif so == sb:
            choice[ref] = "t"
        else:
            choice[ref] = "o"
            conflicts.append(ref)
    return choice, conflicts


def _order(ref: str):
    try:
        r, c = parse_ref(ref)
        return r, c
    except Exception:  # noqa: BLE001
        return 10 ** 9, ref


def build(sets: dict[str, NoteSet], choice: dict[str, str], ours_vml: bytes | None) -> tuple[bytes, bytes | None]:
    """Write ours' comments part (and VML) with every note taken from its
    winning side."""
    o = sets["o"]
    doc = parse(o.doc.to_bytes(), "comments")          # a fresh copy of ours
    root = doc.root
    authors_el = next((e for e in root.iter() if e.local() == "authors"), None)
    list_el = next((e for e in root.iter() if e.local() == "commentList"), None)
    if authors_el is None or list_el is None:
        raise ValueError("comments part without authors / commentList")
    names = list(o.authors)
    proto = next((e for e in authors_el.elements()), None)
    nodes = []
    for ref in sorted(choice, key=_order):
        src = sets[choice[ref]]
        if ref not in src.by_ref:
            continue
        n = src.by_ref[ref].copy()
        who = src.author(ref)
        if who not in names:
            names.append(who)
            a = proto.copy() if proto is not None else XNode("el", authors_el.tag.rsplit(":", 1)[0] + ":author"
                                                             if ":" in authors_el.tag else "author")
            a.children, a.text, a.tail = [], who, ""
            authors_el.children.append(a)
        n.attrs["authorId"] = str(names.index(who))
        n.tail = ""
        nodes.append(n)
    list_el.children = nodes
    list_el.empty = not nodes
    out = doc.to_bytes()
    if ours_vml is None:
        return out, None
    vml = ours_vml
    used = {int(x) for x in _SID.findall(vml)}
    added: list[bytes] = []
    for ref in sorted(choice, key=_order):
        side = choice[ref]
        mine = o.shapes.get(ref)
        if side == "o" and ref in o.by_ref:
            continue
        want = sets[side].shapes.get(ref) if ref in sets[side].by_ref else None
        if mine is not None:
            vml = vml.replace(mine, b"", 1)
        if want is not None:
            nid = max(used | {1024}) + 1
            used.add(nid)
            added.append(_SID.sub(b"_x0000_s" + str(nid).encode(), want))
    if added:
        end = vml.rfind(b"</xml>")
        vml = vml[:end] + b"".join(added) + vml[end:] if end >= 0 else vml + b"".join(added)
    return out, vml
