"""Merge one paragraph changed on both branches, word by word.

A Word (``w:p``) or DrawingML (``a:p``) paragraph is flattened into tokens:
every word and every run of spaces carries the formatting of its run
(``rPr``); tabs, breaks, fields, images, hyperlinks, bookmarks ... are single
tokens.  The three token lists are merged with the usual diff3 rules, so one
branch fixing a typo at the start and the other rewording the end of the same
paragraph both survive, and a word made bold on one branch keeps an edit
elsewhere on the other.  Overlapping edits still conflict (``None``): the
caller then reports the paragraph as a conflict, as before.

How runs are split (Word splits them for every editing session) does not
matter: equal formatting means equal tokens.  The merged paragraph is
rebuilt with one run per stretch of equally formatted text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

from binarygit.core.merge3 import merge_seq
from binarygit.core.xmltree import XNode

_WORDS = re.compile(r"\s+|\w+|[^\w\s]", re.UNICODE)
MAX_TOKENS = 20_000


@dataclass(frozen=True)
class Dialect:
    p: str
    ppr: str
    r: str
    rpr: str
    t: str
    end: str | None              # trailing paragraph-level props (a:endParaRPr)
    noise: frozenset             # dropped (proofErr ...)
    run_text_only: bool          # DrawingML: a run holds exactly one <a:t>
    ignore_attr: Callable[[str], bool]


WORD = Dialect("w:p", "w:pPr", "w:r", "w:rPr", "w:t", None, frozenset({"w:proofErr", "w:lastRenderedPageBreak"}),
               False, lambda a: a.startswith("w:rsid") or a == "w14:textId")
DRAWINGML = Dialect("a:p", "a:pPr", "a:r", "a:rPr", "a:t", "a:endParaRPr", frozenset(), True,
                    lambda a: a in ("dirty", "err", "smtClean"))


def canon(n: XNode | None, ign: Callable[[str], bool]) -> str:
    if n is None:
        return ""
    if n.kind != "el":
        return f"<{n.kind}:{n.text}>"
    attrs = "".join(f' {k}="{v}"' for k, v in sorted(n.attrs.items()) if not ign(k))
    inner = "".join(canon(c, ign) for c in n.kids())
    return f"<{n.tag}{attrs}>{n.text.strip() if n.text else ''}{inner}</{n.tag}>"


@dataclass
class Tok:
    key: tuple
    kind: str              # 'w' word/space, 'x' run-level object, 'p' paragraph-level node
    text: str = ""
    node: XNode | None = None      # the object (x / p)
    run: XNode | None = None       # source run (w / x): template for rebuilding


def tokens(p: XNode, d: Dialect) -> tuple[list[Tok], XNode | None, XNode | None] | None:
    """(tokens, pPr, end props) or None when the paragraph holds something we
    do not take apart."""
    out: list[Tok] = []
    ppr = end = None
    for c in p.kids():
        if c.kind != "el":
            continue
        if c.tag == d.ppr:
            ppr = c
        elif d.end and c.tag == d.end:
            end = c
        elif c.tag in d.noise:
            continue
        elif c.tag == d.r:
            rpr = c.find(d.rpr)
            rk = canon(rpr, d.ignore_attr)
            for x in c.kids():
                if x.kind != "el" or x.tag == d.rpr or x.tag in d.noise:
                    continue
                if x.tag == d.t:
                    for w in _WORDS.findall(x.text or ""):
                        out.append(Tok(("w", w, rk), "w", w, run=c))
                elif d.run_text_only:
                    return None
                else:
                    out.append(Tok(("x", canon(x, d.ignore_attr), rk), "x", node=x, run=c))
        else:
            out.append(Tok(("p", canon(c, d.ignore_attr)), "p", node=c))
        if len(out) > MAX_TOKENS:
            return None
    return out, ppr, end


class _Clash(Exception):
    pass


def _three(b, o, t, key):
    kb, ko, kt = key(b), key(o), key(t)
    if ko == kt or kt == kb:
        return o
    if ko == kb:
        return t
    raise _Clash


def merge_paragraph(b: XNode, o: XNode, t: XNode, d: Dialect,
                    merge_node: Callable[[XNode, XNode, XNode], XNode | None] | None = None) -> XNode | None:
    """The merged paragraph, or None if the edits overlap.  ``merge_node``
    merges one embedded object (text box, hyperlink ...) changed on both
    branches; without it, or when it returns None, that is a clash."""
    tb, to, tt = tokens(b, d), tokens(o, d), tokens(t, d)
    if tb is None or to is None or tt is None:
        return None
    try:
        ppr = _three(tb[1], to[1], tt[1], lambda n: canon(n, d.ignore_attr))
        end = _three(tb[2], to[2], tt[2], lambda n: canon(n, d.ignore_attr))

        def clash(_g):
            raise _Clash

        def same_object(x: Tok, y: Tok, z: Tok) -> bool:
            return (merge_node is not None and x.kind == y.kind == z.kind and x.kind in "xp"
                    and x.node.tag == y.node.tag == z.node.tag and x.key[2:] == y.key[2:] == z.key[2:])

        def item(bb: Tok, oo: Tok, tt: Tok, _i, _s) -> Tok:
            if oo.key == tt.key or tt.key == bb.key:
                return oo
            if oo.key == bb.key:
                return tt
            m = merge_node(bb.node, oo.node, tt.node) if merge_node is not None else None
            if m is None:
                raise _Clash
            return Tok(oo.key, oo.kind, node=m, run=oo.run)
        slots = merge_seq(tb[0], to[0], tt[0], key=lambda x: x.key, eq=lambda x, y: x.key == y.key,
                          merge_item=item, on_gap_conflict=clash, positional=same_object)
    except _Clash:
        return None
    merged = [x for s in slots for x in s.items]
    return _rebuild(o, merged, ppr, end, d)


def _new_run(template: XNode, d: Dialect) -> XNode:
    r = XNode("el", template.tag, dict(template.attrs))
    rpr = template.find(d.rpr)
    if rpr is not None:
        r.children.append(rpr.copy())
    return r


def _text_node(text: str, d: Dialect) -> XNode:
    attrs = {"xml:space": "preserve"} if not d.run_text_only and (text != text.strip() or not text) else {}
    n = XNode("el", d.t, attrs, text=text)
    return n


def _rebuild(o: XNode, merged: list[Tok], ppr: XNode | None, end: XNode | None, d: Dialect) -> XNode:
    p = XNode("el", o.tag, dict(o.attrs))
    if ppr is not None:
        p.children.append(ppr.copy())
    run: XNode | None = None
    run_key = None
    buf: list[str] = []

    def flush_text():
        if buf and run is not None:
            run.children.append(_text_node("".join(buf), d))
        buf.clear()

    for tok in merged:
        if tok.kind == "p":
            flush_text()
            run, run_key = None, None
            p.children.append(tok.node.copy())
            continue
        rk = tok.key[-1]
        if run is None or rk != run_key:
            flush_text()
            run = _new_run(tok.run, d)
            run_key = rk
            p.children.append(run)
        if tok.kind == "w":
            buf.append(tok.text)
        else:
            flush_text()
            run.children.append(tok.node.copy())
    flush_text()
    if end is not None:
        p.children.append(end.copy())
    p.empty = not p.children
    return p
