"""Three-way merge of XML element trees (generic XML files and the XML parts
of Word / PowerPoint packages).

Children are aligned with :func:`binarygit.core.merge3.merge_seq`; elements
are identified by an identity attribute when they have one (``id``, ``name``,
``Include``, ``w:styleId`` ...), otherwise by their content.  Attributes and
text are merged one by one.  A :class:`Profile` adapts the engine to a
vocabulary (which attributes are noise, which elements are merged as a whole,
how to describe an element to a person).
"""

from __future__ import annotations

from binarygit.core.merge3 import GapConflict, Slot, merge_seq, merge_text, text_ratio
from binarygit.core.model import CHOICE_BASE, CHOICE_MANUAL, CHOICE_OURS, CHOICE_THEIRS, Conflict, MergeNote
from binarygit.core.xmltree import XNode, to_string

CHOICE_BOTH = "both"                  # ours' items, then theirs'
CHOICE_BOTH_THEIRS_FIRST = "both_theirs_first"
MAX_SHOW = 4000


class Profile:
    id_attrs: tuple[str, ...] = ("id", "xml:id", "name", "key", "Name", "Key", "Id", "ID", "Include", "Update",
                                 "Remove", "x:Key", "x:Name", "ref", "path")
    category = "element"

    def ignore_attr(self, name: str) -> bool:
        return False

    def ident(self, n: XNode) -> str | None:
        for a in self.id_attrs:
            v = n.attrs.get(a)
            if v is not None:
                return f"{a}={v}"
        return None

    def atomic(self, n: XNode) -> bool:
        return False

    def ignore_node(self, n: XNode) -> bool:
        """Child nodes that do not count for equality (e.g. Word's proofErr)."""
        return False

    def volatile_text(self, n: XNode) -> bool:
        """Elements whose text the program writes again on every save (a date
        field): the text does not count for equality, and ours' is kept."""
        return False

    def sim_text(self, n: XNode) -> str | None:
        """Text used to pair edited elements (default: canonical XML)."""
        return None

    def prefer_ours(self, n: XNode) -> bool:
        """Both sides changed it but it only describes the save (timestamps ...): keep ours."""
        return False

    def manual_node(self, ours: XNode, value: str) -> XNode | None:
        """Build an element from typed text (enables the 'manual' option)."""
        return None

    def merge_atomic(self, b: XNode, o: XNode, t: XNode) -> XNode | None:
        """A finer merge of an atomic element changed on both branches (e.g. a
        paragraph merged word by word); None means it is a conflict."""
        return None

    def merge_nested(self, b: XNode, o: XNode, t: XNode) -> XNode | None:
        """Merge an element embedded in an atomic one (a text box inside a
        paragraph) with this profile; None unless it merges without conflicts."""
        if o.tag != t.tag or b.tag != o.tag:
            return None
        conflicts: list[Conflict] = []
        tm = TreeMerger(self, conflicts, [])
        res = tm.merge(b, o, t)
        if conflicts:
            return None
        tm.finalize()
        return materialize(res)

    def describe(self, n: XNode | None) -> str | None:
        """Human-readable value shown in conflicts."""
        if n is None:
            return None
        s = to_string(n)
        return s if len(s) <= MAX_SHOW else s[:MAX_SHOW] + " …"

    def label(self, n: XNode) -> str:
        i = self.ident(n)
        if n.kind != "el":
            return f"{n.kind}()"
        return f"{n.tag}[@{i}]" if i else n.tag

    def kind_of(self, n: XNode) -> str:
        return self.category

    def where(self, n: XNode, path: str) -> str:
        """Location shown to people (conflict ref / notes)."""
        return path

    def renumber_ok(self, n: XNode) -> bool:
        """Two *different* new elements may share this identity (the writer renumbers them)."""
        return False

    def make_write_hook(self, root: XNode | None = None, is_theirs=None):
        """Optional ``hook(node, attrs) -> attrs`` applied while writing a merged
        part.  ``root`` is the merged tree, ``is_theirs(node)`` tells whether a
        node was taken from theirs (to renumber theirs' ids and references)."""
        return None


class TreeMerger:
    def __init__(self, profile: Profile, conflicts: list[Conflict], notes: list[MergeNote], part: str | None = None):
        self.p = profile
        self.conflicts = conflicts
        self.notes = notes
        self.part = part
        self._canon: dict[int, str] = {}
        self._keep: list = []           # keep canonicalised nodes alive (ids stay unique)
        self._ws: list[tuple[XNode, str, str | None]] = []   # merged nodes whose children need re-indenting
        self.theirs_attrs: set[tuple[int, str]] = set()      # (id(node), attr) whose value came from theirs

    # ---- canonical forms ---------------------------------------------------
    def canon(self, n: XNode) -> str:
        c = self._canon.get(id(n))
        if c is None:
            c = self._canon_build(n)
            self._canon[id(n)] = c
            self._keep.append(n)
        return c

    def _canon_build(self, n: XNode) -> str:
        if n.kind == "comment":
            return f"<!--{n.text}-->"
        if n.kind == "pi":
            return f"<?{n.tag} {n.text}?>"
        attrs = "".join(f' {k}="{v}"' for k, v in sorted(n.attrs.items()) if not self.p.ignore_attr(k))
        parts = [f"<{n.tag}{attrs}>"]
        if n.text and n.text.strip() and not self.p.volatile_text(n):
            parts.append(n.text)
        for c in n.kids():
            if self.p.ignore_node(c):
                continue
            parts.append(self.canon(c))
            if c.tail and c.tail.strip():
                parts.append(c.tail)
        parts.append(f"</{n.tag}>")
        return "".join(parts)

    def eq(self, a: XNode, b: XNode) -> bool:
        return a is b or self.canon(a) == self.canon(b)

    def key(self, n: XNode):
        if n.kind != "el":
            return (n.kind, n.tag, n.text)
        i = self.p.ident(n)
        return (n.tag, i) if i else (n.tag, "#", self.canon(n))

    def sim(self, a: XNode, b: XNode) -> float:
        if a.kind != b.kind or a.tag != b.tag:
            return 0.0
        ia, ib = self.p.ident(a), self.p.ident(b)
        if ia and ib and ia != ib:
            return 0.0
        ta, tb = self.p.sim_text(a), self.p.sim_text(b)
        if ta is not None and tb is not None:
            return text_ratio(ta, tb) if (ta or tb) else text_ratio(self.canon(a), self.canon(b))
        return text_ratio(self.canon(a), self.canon(b))

    # ---- merge ------------------------------------------------------------
    def merge(self, b: XNode | None, o: XNode, t: XNode) -> XNode:
        """Merge two documents' root elements (base may be missing)."""
        if b is None:
            b = XNode("el", o.tag)   # no common ancestor: everything is an addition
        if o.tag != t.tag:
            slot = Slot([o])
            self._root_slot = slot
            self._node_conflict(b, o, t, "/", slot, "The document root element differs")
            return o
        root_slot = Slot()
        root_slot.items = [self.merge_el(b, o, t, "/" + self.p.label(o), root_slot)]
        self._root_slot = root_slot
        return root_slot.items[0]

    def result_root(self) -> XNode:
        return self._root_slot.items[0]

    def merge_el(self, b: XNode, o: XNode, t: XNode, path: str, slot: Slot) -> XNode:
        if self.eq(o, b):
            if not self.eq(t, b):
                w = self.p.where(o, path)
                self.notes.append(MergeNote("theirs", f"{w}: took theirs' change", self.part, w))
            return t
        if self.eq(t, b) or self.eq(o, t):
            return o
        if o.kind == "el" and self.p.prefer_ours(o):
            return o
        if o.kind != "el" or o.tag != t.tag or self.p.atomic(o):
            if o.kind == "el" and o.tag == t.tag and b.kind == "el" and b.tag == o.tag:
                m = self.p.merge_atomic(b, o, t)
                if m is not None:
                    w = self.p.where(o, path)
                    self.notes.append(MergeNote("both", f"{w}: combined both branches' edits", self.part, w))
                    return m
            self._node_conflict(b, o, t, path, slot)
            return o
        r = XNode("el", o.tag)
        r.empty = o.empty
        r.tail = t.tail if o.tail == b.tail else o.tail
        # attributes: ours' order, then attributes only theirs added
        keys = list(o.attrs) + [k for k in t.attrs if k not in o.attrs] + [k for k in b.attrs if k not in o.attrs and k not in t.attrs]
        for k in keys:
            bv, ov, tv = b.attrs.get(k), o.attrs.get(k), t.attrs.get(k)
            ok, v = merge_text(bv, ov, tv)
            if ok or self.p.ignore_attr(k):
                if v is not None:
                    r.attrs[k] = v
                    if ok and v == tv and tv != ov:
                        self.theirs_attrs.add((id(r), k))
                continue
            if ov is not None:
                r.attrs[k] = ov
            self._attr_conflict(r, k, bv, ov, tv, path)
        # text
        nb, no, nt = (x.text if x.text.strip() else "" for x in (b, o, t))
        if self.p.volatile_text(o):
            ok, v = True, no
            r.text = o.text
        else:
            ok, v = merge_text(nb, no, nt)
            r.text = (t.text if v == nt and no == nb else o.text) if ok else o.text
        if not ok:
            self._text_conflict(r, b.text, o.text, t.text, path)
        # children
        bk, ok_, tk = b.kids(), o.kids(), t.kids()
        counter: dict[str, int] = {}

        def child_path(n: XNode) -> str:
            lab = self.p.label(n)
            counter[lab] = counter.get(lab, 0) + 1
            return f"{path}/{lab}" if self.p.ident(n) else f"{path}/{lab}[{counter[lab]}]"

        r.slots = merge_seq(
            bk, ok_, tk, key=self.key, eq=self.eq, sim=self.sim,
            merge_item=lambda bb, oo, tt, _i, s: self.merge_el(bb, oo, tt, child_path(oo), s),
            on_gap_conflict=lambda g: self._gap_conflict(g, path),
            on_theirs=lambda bg, tg: self.notes.append(
                MergeNote("theirs", f"{path}: took theirs' {self._summ(bg, tg)}", self.part, path)),
            combine_inserts=lambda og, tg: self._combine(og, tg, path),
            positional=lambda x, y, z: x.kind == y.kind == z.kind == "el" and x.tag == y.tag == z.tag
            and (self.p.ident(x) == self.p.ident(y) == self.p.ident(z)),
        )
        # pretty-printed data XML: remember the indentation so inserted children line up
        if ok_ and not o.text.strip() and "\n" in o.text and all(not (c.tail or "").strip() for c in ok_):
            self._ws.append((r, o.text, ok_[-1].tail))
        return r

    def _combine(self, og: list, tg: list, path: str) -> bool:
        """Two different insertions of identified elements (distinct ids) are both kept."""
        if not og or not tg:
            return False
        ids_o = [self.p.ident(x) if x.kind == "el" else None for x in og]
        ids_t = [self.p.ident(x) if x.kind == "el" else None for x in tg]
        if None in ids_o or None in ids_t:
            return False
        keys_o = {(x.tag, i) for x, i in zip(og, ids_o, strict=False)}
        if any((x.tag, i) in keys_o and not self.p.renumber_ok(x) for x, i in zip(tg, ids_t, strict=False)):
            return False
        self.notes.append(MergeNote("both", f"{path}: kept insertions from both branches", self.part, path))
        return True

    def finalize(self) -> None:
        """Re-indent children of merged elements (whitespace-only tails only)."""
        for r, inner, closing in self._ws:
            kids = r.kids()
            for i, c in enumerate(kids):
                if c.tail is None or not c.tail.strip():
                    c.tail = closing if i == len(kids) - 1 else inner

    # ---- conflict builders --------------------------------------------------
    def _summ(self, bg: list, tg: list) -> str:
        if not bg:
            return f"insertion of {', '.join(self.p.label(x) for x in tg[:3])}{'…' if len(tg) > 3 else ''}"
        if not tg:
            return f"removal of {', '.join(self.p.label(x) for x in bg[:3])}{'…' if len(bg) > 3 else ''}"
        return "changes"

    def _node_conflict(self, b: XNode | None, o: XNode, t: XNode, path: str, slot: Slot, desc: str | None = None):
        kind = self.p.kind_of(o)
        manual = o.kind == "el" and self.p.manual_node(o, "") is not None
        c = Conflict(category=kind, sheet=self.part, ref=self.p.where(o, path),
                     description=desc or f"{kind.capitalize()} changed differently on both branches",
                     base=self.p.describe(b), ours=self.p.describe(o), theirs=self.p.describe(t),
                     options=[CHOICE_OURS, CHOICE_THEIRS] + ([CHOICE_BASE] if b is not None else [])
                     + ([CHOICE_MANUAL] if manual else []))

        def apply(ch, mv, slot=slot, b=b, o=o, t=t):
            if ch == CHOICE_MANUAL:
                slot.items = [self.p.manual_node(o, mv or "")]
            else:
                slot.items = [{CHOICE_OURS: o, CHOICE_THEIRS: t, CHOICE_BASE: b}[ch]]
        c.apply = apply
        self.conflicts.append(c)

    def _gap_conflict(self, g: GapConflict, path: str):
        insert_only = not g.base
        what = self.p.kind_of((g.ours or g.theirs or g.base)[0])
        if insert_only:
            desc = "Both branches inserted different content at the same place"
        elif not g.ours or not g.theirs:
            desc = f"{what.capitalize()} removed on one branch but changed on the other"
        else:
            desc = f"Both branches changed the same {what}s differently"

        def show(items):
            if not items:
                return None if not insert_only else "(nothing)"
            return "\n".join(self.p.describe(x) or "" for x in items)
        opts = [CHOICE_OURS, CHOICE_THEIRS]
        if insert_only:
            opts += [CHOICE_BOTH, CHOICE_BOTH_THEIRS_FIRST]
        elif g.base:
            opts.append(CHOICE_BASE)
        c = Conflict(category=what, sheet=self.part, ref=f"{path}#{g.position + 1}", description=desc,
                     base=show(g.base), ours=show(g.ours), theirs=show(g.theirs), options=opts)

        def apply(ch, _mv, g=g):
            g.slot.items = {CHOICE_OURS: list(g.ours), CHOICE_THEIRS: list(g.theirs), CHOICE_BASE: list(g.base),
                            CHOICE_BOTH: list(g.ours) + list(g.theirs),
                            CHOICE_BOTH_THEIRS_FIRST: list(g.theirs) + list(g.ours)}[ch]
        c.apply = apply
        self.conflicts.append(c)

    def _attr_conflict(self, r: XNode, k: str, bv, ov, tv, path: str):
        c = Conflict(category="attribute", sheet=self.part, ref=f"{path}/@{k}",
                     description=f"Attribute {k} changed differently on both branches",
                     base=bv, ours=ov, theirs=tv, options=[CHOICE_OURS, CHOICE_THEIRS, CHOICE_BASE, CHOICE_MANUAL])

        def apply(ch, mv, r=r, k=k):
            v = {CHOICE_OURS: ov, CHOICE_THEIRS: tv, CHOICE_BASE: bv}.get(ch, mv)
            if v is None:
                r.attrs.pop(k, None)
            else:
                r.attrs[k] = v
        c.apply = apply
        self.conflicts.append(c)

    def _text_conflict(self, r: XNode, bv, ov, tv, path: str):
        c = Conflict(category="text", sheet=self.part, ref=path, description="Text changed differently on both branches",
                     base=bv, ours=ov, theirs=tv, options=[CHOICE_OURS, CHOICE_THEIRS, CHOICE_BASE, CHOICE_MANUAL])

        def apply(ch, mv, r=r):
            r.text = {CHOICE_OURS: ov, CHOICE_THEIRS: tv, CHOICE_BASE: bv}.get(ch, mv) or ""
        c.apply = apply
        self.conflicts.append(c)


def materialize(n: XNode) -> XNode:
    """A plain copy of a merged tree (slots flattened) - used for validation."""
    return n.copy()
