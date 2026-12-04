"""Merge one OpenDocument paragraph changed on both branches, word by word.

An ODF paragraph (``text:p`` / ``text:h``) is mixed content: text, with
formatting given by nested ``text:span`` elements and links by ``text:a``.
It is flattened into tokens: every word and every run of spaces carries the
chain of spans / links around it; spaces (``text:s``), tabs, line breaks,
fields, notes, comments, bookmarks and frames are single tokens.  The three
token lists are merged with the usual diff3 rules, so one branch fixing a
typo at the start and the other rewording the end of the same paragraph both
survive.  Overlapping edits still conflict (``None``).

How the text is split into spans does not matter (LibreOffice wraps text it
saw typed in a span whose style only records the editing session): equal
formatting means equal tokens, and spans whose automatic style has no
properties at all are ignored.  The merged paragraph is rebuilt with one
span per stretch of equally formatted text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

from binarygit.core.merge3 import merge_seq
from binarygit.core.xmltree import XNode

_WORDS = re.compile(r"\s+|\w+|[^\w\s]", re.UNICODE)
MAX_TOKENS = 20_000
WRAPPERS = ("text:span", "text:a")
PARAS = ("text:p", "text:h")

# Names of automatic text styles without any property (only the editing
# session id, which is ignored).  Style names are hashes of their definition
# (see odf.canonical_auto_styles), so this set is valid for every document.
EMPTY_STYLES: set[str] = set()


# Fields LibreOffice fills in again on every save (a footer's current date and time, the
# "last modified" date ...): their shown text is not content - unless the field is fixed.
VOLATILE_FIELDS = {"text:date", "text:time", "text:modification-date", "text:modification-time",
                   "text:editing-duration", "text:editing-cycles", "text:print-date", "text:print-time"}


def volatile(n: XNode) -> bool:
    return n.kind == "el" and n.tag in VOLATILE_FIELDS and n.attrs.get("text:fixed") != "true"


def canon(n: XNode, ign: Callable[[str], bool], tail: bool = False) -> str:
    if n.kind != "el":
        return f"<{n.kind}:{n.text}>" + ((n.tail or "") if tail else "")
    attrs = "".join(f' {k}="{v}"' for k, v in sorted(n.attrs.items()) if not ign(k))
    inner = "".join(canon(c, ign, True) for c in n.kids())
    text = "" if volatile(n) else n.text or ""
    return f"<{n.tag}{attrs}>{text}{inner}</{n.tag}>" + ((n.tail or "") if tail else "")


@dataclass
class Tok:
    key: tuple
    kind: str                       # 'w' word / spaces, 'x' inline object
    text: str = ""
    node: XNode | None = None       # the object (x)
    chain: tuple = ()               # wrapper templates (text:span / text:a nodes), outermost first


def _transparent(n: XNode) -> bool:
    return n.tag == "text:span" and set(n.attrs) <= {"text:style-name"} and \
        (not n.attrs or n.attrs.get("text:style-name") in EMPTY_STYLES)


def tokens(p: XNode, ign: Callable[[str], bool]) -> list[Tok] | None:
    out: list[Tok] = []

    def words(text: str, chain: tuple, ck: tuple):
        for w in _WORDS.findall(text or ""):
            out.append(Tok(("w", w, ck), "w", w, chain=chain))

    def walk(n: XNode, chain: tuple, ck: tuple) -> bool:
        words(n.text, chain, ck)
        for c in n.kids():
            if c.kind == "el" and c.tag in WRAPPERS:
                if _transparent(c):
                    if not walk(c, chain, ck):
                        return False
                else:
                    if not walk(c, chain + (c,), ck + (canon(XNode("el", c.tag, c.attrs), ign),)):
                        return False
            else:
                out.append(Tok(("x", canon(c, ign), ck), "x", node=c, chain=chain))
            words(c.tail, chain, ck)
            if len(out) > MAX_TOKENS:
                return False
        return True

    return out if walk(p, (), ()) else None


class _Clash(Exception):
    pass


def merge_paragraph(b: XNode, o: XNode, t: XNode, ign: Callable[[str], bool],
                    merge_node: Callable[[XNode, XNode, XNode], XNode | None] | None = None) -> XNode | None:
    """The merged paragraph, or None if the edits overlap.  ``merge_node``
    merges one embedded object (a frame or note) changed on both branches."""
    if not (b.tag == o.tag == t.tag) or o.tag not in PARAS:
        return None
    tb, to, tt = tokens(b, ign), tokens(o, ign), tokens(t, ign)
    if tb is None or to is None or tt is None:
        return None
    attrs: dict[str, str] = {}
    for k in list(o.attrs) + [k for k in t.attrs if k not in o.attrs]:
        bv, ov, tv = b.attrs.get(k), o.attrs.get(k), t.attrs.get(k)
        if ign(k):
            v = ov if ov is not None else tv
        elif ov == tv or tv == bv:
            v = ov
        elif ov == bv:
            v = tv
        else:
            return None
        if v is not None:
            attrs[k] = v

    def clash(_g):
        raise _Clash

    def same_object(x: Tok, y: Tok, z: Tok) -> bool:
        return (merge_node is not None and x.kind == y.kind == z.kind == "x"
                and x.node.tag == y.node.tag == z.node.tag and x.key[2] == y.key[2] == z.key[2])

    def item(bb: Tok, oo: Tok, tt_: Tok, _i, _s) -> Tok:
        if oo.key == tt_.key or tt_.key == bb.key:
            return oo
        if oo.key == bb.key:
            return tt_
        m = merge_node(bb.node, oo.node, tt_.node) if merge_node is not None else None
        if m is None:
            raise _Clash
        return Tok(oo.key, "x", node=m, chain=oo.chain)

    try:
        slots = merge_seq(tb, to, tt, key=lambda x: x.key, eq=lambda x, y: x.key == y.key,
                          merge_item=item, on_gap_conflict=clash, positional=same_object)
    except _Clash:
        return None
    return rebuild(o, attrs, [x for s in slots for x in s.items])


def rebuild(o: XNode, attrs: dict, merged: list[Tok]) -> XNode:
    p = XNode("el", o.tag, attrs)
    p.tail = o.tail
    stack: list[tuple[XNode, str]] = [(p, "")]          # open elements with their chain key

    def add_text(s: str):
        top = stack[-1][0]
        if top.children:
            top.children[-1].tail = (top.children[-1].tail or "") + s
        else:
            top.text = (top.text or "") + s

    for tok in merged:
        keys = tok.key[2]
        depth = 0
        while depth < len(keys) and depth + 1 < len(stack) and stack[depth + 1][1] == keys[depth]:
            depth += 1
        del stack[depth + 1:]
        for tmpl, k in zip(tok.chain[depth:], keys[depth:], strict=True):
            w = XNode("el", tmpl.tag, dict(tmpl.attrs))
            stack[-1][0].children.append(w)
            stack.append((w, k))
        if tok.kind == "w":
            add_text(tok.text)
        else:
            c = tok.node.copy()
            c.tail = ""
            stack[-1][0].children.append(c)
    p.empty = not p.children and not p.text
    return p
