"""A small, *lossless* XML tree for structured three-way merges.

ElementTree is unsuitable for writing merged documents: it renames namespace
prefixes, drops namespace declarations that only ``mc:Ignorable`` refers to
(Word then reports the file as corrupt) and loses the prolog.  This tree is
built with expat *without* namespace processing, so element and attribute
names keep their literal prefixes and ``xmlns`` declarations are ordinary,
order-preserving attributes.  The prolog (XML declaration, DOCTYPE, comments)
and anything after the root element are kept as raw bytes.

Safety: documents with an internal DTD subset or entity declarations are
refused (billion laughs / XXE); external entities are never loaded.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from xml.parsers import expat

from binarygit.core.errors import CorruptFileError, UnsafeArchiveError
from binarygit.core.xmlutil import _tag_end, normalize_encoding

_ENC_RE = re.compile(rb"""^\s*<\?xml[^>]*encoding\s*=\s*["']([A-Za-z0-9._\-]+)["']""")


def _fast_tag_end(data: bytes, i: int) -> int:
    """Index just past the '>' closing the tag at ``i`` (quote aware, C-speed search)."""
    k = data.find(b">", i)
    while k != -1:
        seg = data[i:k]
        if seg.count(b'"') % 2 == 0 and seg.count(b"'") % 2 == 0:
            return k + 1
        if b'"' not in seg and b"'" not in seg:
            return k + 1
        # a '>' inside a quoted value (or an apostrophe inside double quotes): fall back
        return _tag_end(data, i)
    return _tag_end(data, i)


class XNode:
    """kind: 'el' (element), 'comment' or 'pi'."""
    __slots__ = ("kind", "tag", "attrs", "children", "text", "tail", "empty", "slots", "line")

    def __init__(self, kind: str, tag: str = "", attrs: dict | None = None, text: str = "", tail: str = ""):
        self.kind = kind
        self.tag = tag
        self.attrs: dict[str, str] = attrs if attrs is not None else {}
        self.children: list[XNode] = []
        self.text = text
        self.tail = tail
        self.empty = False          # written as <a/> in the source
        self.slots = None           # set by the merge engine (list[Slot]) - see kids()
        self.line = 0               # source line (1-based) where the node starts

    def kids(self) -> list["XNode"]:
        if self.slots is not None:
            return [x for s in self.slots for x in s.items]
        return self.children

    def elements(self) -> list["XNode"]:
        return [c for c in self.kids() if c.kind == "el"]

    def find(self, tag: str) -> "XNode | None":
        for c in self.kids():
            if c.kind == "el" and c.tag == tag:
                return c
        return None

    def findall(self, tag: str) -> list["XNode"]:
        return [c for c in self.kids() if c.kind == "el" and c.tag == tag]

    def iter(self, tag: str | None = None):
        if self.kind == "el" and (tag is None or self.tag == tag):
            yield self
        for c in self.kids():
            yield from c.iter(tag)

    def itertext(self):
        if self.kind != "el":
            return
        if self.text:
            yield self.text
        for c in self.kids():
            yield from c.itertext()
            if c.tail:
                yield c.tail

    def copy(self) -> "XNode":
        n = XNode(self.kind, self.tag, dict(self.attrs), self.text, self.tail)
        n.empty = self.empty
        n.children = [c.copy() for c in self.kids()]
        return n

    def local(self) -> str:
        return self.tag.rsplit(":", 1)[-1]

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<XNode {self.kind} {self.tag} {self.attrs}>"


@dataclass
class XDoc:
    prolog: bytes
    root: XNode
    epilog: bytes
    crlf: bool = False
    slash: str = "/>"            # or " />" (Visual Studio style)
    encoding: str = "utf-8"

    def to_bytes(self, attr_hook=None) -> bytes:
        body = to_string(self.root, self.slash, self.crlf, attr_hook=attr_hook)
        try:
            enc = body.encode(self.encoding, errors="xmlcharrefreplace")
        except LookupError:
            enc = body.encode("utf-8")
        return self.prolog + enc + self.epilog


def parse(data: bytes, name: str = "") -> XDoc:
    data = normalize_encoding(data)
    m = _ENC_RE.match(data[:200].lstrip(b"\xef\xbb\xbf"))
    encoding = m.group(1).decode("ascii").lower() if m else "utf-8"
    p = expat.ParserCreate()
    p.buffer_text = True
    p.ordered_attributes = True
    try:
        p.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    except AttributeError:  # pragma: no cover
        pass

    stack: list[XNode] = []
    root: list[XNode] = []
    bounds = [0, len(data)]
    pending_top: list[XNode] = []   # nodes before the root are part of the raw prolog

    def refuse(*_a):
        raise UnsafeArchiveError(f"{name or 'XML'}: entity declarations are not allowed")

    def doctype(_name, _sys, _pub, has_internal_subset):
        if has_internal_subset:
            raise UnsafeArchiveError(f"{name or 'XML'}: DTD internal subsets are not allowed")

    def start(tag, attrs):
        n = XNode("el", tag, dict(zip(attrs[::2], attrs[1::2], strict=False)))
        n.line = p.CurrentLineNumber
        idx = p.CurrentByteIndex
        if not stack:
            bounds[0] = idx
        end = _fast_tag_end(data, idx)
        n.empty = data[end - 2] == 0x2F  # '/>'
        if stack:
            stack[-1].children.append(n)
        else:
            root.append(n)
        stack.append(n)

    def end(_tag):
        n = stack.pop()
        if not stack:
            bounds[1] = _tag_end(data, bounds[0] if n.empty else p.CurrentByteIndex)

    def chars(s):
        if not stack:
            return
        cur = stack[-1]
        if cur.children:
            cur.children[-1].tail += s
        else:
            cur.text += s

    def comment(s):
        if not stack:
            pending_top.append(XNode("comment", text=s))
            return
        stack[-1].children.append(XNode("comment", text=s))

    def pi(target, d):
        if not stack:
            return
        stack[-1].children.append(XNode("pi", target, text=d))

    p.StartElementHandler = start
    p.EndElementHandler = end
    p.CharacterDataHandler = chars
    p.CommentHandler = comment
    p.ProcessingInstructionHandler = pi
    p.EntityDeclHandler = refuse
    p.UnparsedEntityDeclHandler = refuse
    p.StartDoctypeDeclHandler = doctype


    try:
        p.Parse(data, True)
    except expat.ExpatError as exc:
        raise CorruptFileError(f"Malformed XML{' in ' + name if name else ''}: {exc}") from exc
    if not root:
        raise CorruptFileError(f"{name or 'XML'}: no root element")
    crlf = b"\r\n" in data[: min(len(data), 1 << 16)]
    sp = data.count(b" />")
    tight = data.count(b"/>") - sp
    return XDoc(data[: bounds[0]], root[0], data[bounds[1]:], crlf, " />" if sp > tight else "/>", encoding)


# ---------------------------------------------------------------------------
# serialisation

def _esc_text(s: str) -> str:
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace("\r", "&#13;")
    return s.replace("]]>", "]]&gt;")


def _esc_attr(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace('"', "&quot;")
            .replace("\n", "&#10;").replace("\r", "&#13;").replace("\t", "&#9;"))


def to_string(n: XNode, slash: str = "/>", crlf: bool = False, with_tail: bool = False, attr_hook=None) -> str:
    """``attr_hook(node, attrs) -> attrs`` may rewrite attributes while writing
    (used to renumber relationship ids without mutating the tree)."""
    out: list[str] = []
    _write(n, out, slash, attr_hook)
    if with_tail and n.tail:
        out.append(_esc_text(n.tail))
    s = "".join(out)
    return s.replace("\n", "\r\n") if crlf else s


def _write(n: XNode, out: list[str], slash: str, hook=None) -> None:
    if n.kind == "comment":
        out.append(f"<!--{n.text}-->")
        return
    if n.kind == "pi":
        out.append(f"<?{n.tag}{' ' + n.text if n.text else ''}?>")
        return
    out.append("<" + n.tag)
    for k, v in (hook(n, n.attrs) if hook else n.attrs).items():
        out.append(f' {k}="{_esc_attr(v)}"')
    kids = n.kids()
    if not kids and not n.text and n.empty:
        out.append(slash)
        return
    out.append(">")
    if n.text:
        out.append(_esc_text(n.text))
    for c in kids:
        _write(c, out, slash, hook)
        if c.tail:
            out.append(_esc_text(c.tail))
    out.append(f"</{n.tag}>")


def fragment(n: XNode) -> str:
    """Serialise one node (without its tail) for display."""
    return to_string(n)
