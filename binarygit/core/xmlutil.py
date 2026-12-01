"""XML helpers designed for *lossless* editing of Office Open XML parts.

Three tools:

* ``parse_xml``         - safe parse (DTDs / entity declarations are refused,
                          which blocks billion-laughs and XXE; OOXML never
                          legitimately contains a DTD).
* ``splice_children``   - replace / insert / remove selected top-level child
                          elements of a document *at the byte level*, leaving
                          every other byte (namespace declarations,
                          ``mc:Ignorable``, extension lists, unknown elements)
                          untouched.
* ``serialize``         - serialise an ElementTree element using the prefixes
                          declared in the destination document.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from xml.parsers import expat

from binarygit.core.errors import CorruptFileError, UnsafeArchiveError

XML_NS = "http://www.w3.org/XML/1998/namespace"
_DTD_RE = re.compile(rb"<!DOCTYPE|<!ENTITY", re.I)
_XMLNS_RE = re.compile(rb"""xmlns(?::([\w.\-]+))?\s*=\s*(?:"([^"]*)"|'([^']*)')""")


def normalize_encoding(data: bytes) -> bytes:
    """Convert UTF-16 encoded parts to UTF-8 so byte offsets work uniformly."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16")
        text = re.sub(r"""encoding\s*=\s*["'][^"']*["']""", 'encoding="UTF-8"', text, count=1)
        return text.encode("utf-8")
    return data


def parse_xml(data: bytes, part: str = "") -> ET.Element:
    if _DTD_RE.search(data):
        raise UnsafeArchiveError(f"XML part '{part}' contains a DTD/entity declaration; refusing to parse it")
    try:
        return ET.fromstring(normalize_encoding(data))
    except ET.ParseError as exc:
        raise CorruptFileError(f"Malformed XML in part '{part}': {exc}") from exc


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if tag.startswith("{") else tag


def ns_of(tag: str) -> str:
    return tag[1:].split("}", 1)[0] if tag.startswith("{") else ""


def q(ns: str, name: str) -> str:
    return f"{{{ns}}}{name}"


# ---------------------------------------------------------------------------
# byte-level structure scanning
# ---------------------------------------------------------------------------

def _tag_end(data: bytes, i: int) -> int:
    """Index just past the '>' that closes the tag starting at ``i`` (quote aware)."""
    quote = 0
    n = len(data)
    k = i + 1
    while k < n:
        ch = data[k]
        if quote:
            if ch == quote:
                quote = 0
        elif ch == 0x22 or ch == 0x27:
            quote = ch
        elif ch == 0x3E:
            return k + 1
        k += 1
    raise CorruptFileError("Unterminated XML tag")


def root_start_tag(data: bytes) -> tuple[int, int]:
    i = 0
    while True:
        j = data.find(b"<", i)
        if j < 0:
            raise CorruptFileError("No root element")
        if data.startswith(b"<?", j):
            i = data.find(b"?>", j) + 2
            continue
        if data.startswith(b"<!--", j):
            i = data.find(b"-->", j) + 3
            continue
        if data.startswith(b"<!", j):
            i = _tag_end(data, j)
            continue
        return j, _tag_end(data, j)


def root_nsmap(data: bytes) -> dict[str, str]:
    """Namespace declarations on the root element: ``{uri: prefix}``
    (default namespace has prefix '')."""
    s, e = root_start_tag(data)
    out: dict[str, str] = {}
    for m in _XMLNS_RE.finditer(data[s:e]):
        prefix = (m.group(1) or b"").decode()
        uri = (m.group(2) if m.group(2) is not None else m.group(3) or b"").decode()
        if uri not in out or prefix == "":
            out[uri] = prefix
    return out


@dataclass
class Span:
    uri: str
    local: str
    start: int
    end: int


def top_level_spans(data: bytes) -> tuple[tuple[int, int], int, list[Span], str]:
    """Return (root start-tag span, offset of root end tag, child spans, root namespace)."""
    parser = expat.ParserCreate(namespace_separator=" ")
    depth = 0
    spans: list[Span] = []
    cur: list = []
    root_span: list = [None]
    root_end = [len(data)]
    root_uri = [""]

    def start(name, attrs):
        nonlocal depth
        idx = parser.CurrentByteIndex
        if depth == 0:
            root_span[0] = (idx, _tag_end(data, idx))
            root_uri[0] = name.split(" ", 1)[0] if " " in name else ""
        elif depth == 1:
            te = _tag_end(data, idx)
            cur[:] = [name, idx, te if data[te - 2] == 0x2F else None]  # 0x2F == '/'
        depth += 1

    def end(name):
        nonlocal depth
        depth -= 1
        idx = parser.CurrentByteIndex
        if depth == 1:
            uri, _, loc = name.rpartition(" ")
            end_pos = cur[2] if cur[2] is not None else _tag_end(data, idx)
            spans.append(Span(uri, loc, cur[1], end_pos))
        elif depth == 0:
            root_end[0] = idx

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    try:
        parser.Parse(data, True)
    except expat.ExpatError as exc:
        raise CorruptFileError(f"Malformed XML: {exc}") from exc
    if root_span[0] is None:
        raise CorruptFileError("No root element")
    rs = root_span[0]
    # self-closing root: no room for children
    if data[rs[1] - 2] == 0x2F:
        root_end[0] = -1
    return rs, root_end[0], spans, root_uri[0]


def element_bytes(data: bytes) -> dict[str, list[bytes]]:
    """Raw bytes of each top-level child keyed by local name."""
    _, _, spans, _ = top_level_spans(data)
    out: dict[str, list[bytes]] = {}
    for sp in spans:
        out.setdefault(sp.local, []).append(data[sp.start:sp.end])
    return out


def splice_children(data: bytes, replace: dict[str, list[str]], order: list[str]) -> bytes:
    """Replace every top-level child (in the root namespace) whose local name is
    a key of ``replace`` with the given XML strings.  An empty list removes the
    element(s).  Missing elements are inserted at the schema-correct position
    according to ``order``."""
    data = normalize_encoding(data)
    (rs, re_), root_end, spans, root_uri = top_level_spans(data)
    edits: list[tuple[int, int, int, bytes]] = []  # (start, end, order-key, payload)
    done: set[str] = set()

    def okey(name: str) -> int:
        return order.index(name) if name in order else len(order)

    for sp in spans:
        if sp.uri == root_uri and sp.local in replace:
            payload = b"" if sp.local in done else "".join(replace[sp.local]).encode("utf-8")
            edits.append((sp.start, sp.end, okey(sp.local), payload))
            done.add(sp.local)

    for name, items in replace.items():
        if name in done or not items:
            continue
        pos = okey(name)
        before = set(order[:pos])
        after = set(order[pos + 1:])
        ins = None
        for sp in spans:
            if sp.uri == root_uri and sp.local in before:
                ins = sp.end
        if ins is None:
            for sp in spans:
                if sp.uri == root_uri and sp.local in after:
                    ins = sp.start
                    break
        if ins is None:
            if root_end < 0:
                raise CorruptFileError("Cannot insert into a self-closing root element")
            ins = root_end
        edits.append((ins, ins, pos, "".join(items).encode("utf-8")))

    edits.sort(key=lambda e: (e[0], e[1] != e[0], e[2]))
    out = bytearray()
    cursor = 0
    for s, e, _, payload in edits:
        if s < cursor:
            raise CorruptFileError("Overlapping XML edits")
        out += data[cursor:s]
        out += payload
        cursor = e
    out += data[cursor:]
    return bytes(out)


def replace_root_attrs(data: bytes, attrs: dict[str, str | None]) -> bytes:
    """Set/remove plain (un-namespaced) attributes on the root start tag."""
    s, e = root_start_tag(data)
    tag = data[s:e].decode("utf-8")
    for k, v in attrs.items():
        pat = re.compile(r"""(\s)%s\s*=\s*("[^"]*"|'[^']*')""" % re.escape(k))
        if v is None:
            tag = pat.sub("", tag)
        elif pat.search(tag):
            tag = pat.sub(lambda m, k=k, v=v: f'{m.group(1)}{k}="{escape_attr(v)}"', tag, count=1)
        else:
            close = "/>" if tag.endswith("/>") else ">"
            tag = tag[: -len(close)] + f' {k}="{escape_attr(v)}"' + close
    return data[:s] + tag.encode("utf-8") + data[e:]


# ---------------------------------------------------------------------------
# serialisation
# ---------------------------------------------------------------------------

_OOXML_ESC = re.compile(r"_x([0-9A-Fa-f]{4})_")
_NEEDS_ESC = re.compile(r"[\x00-\x08\x0b\x0c\x0d\x0e-\x1f\ufffe\uffff]|_x[0-9A-Fa-f]{4}_")


def decode_ooxml_text(s: str) -> str:
    """Decode Excel's ``_xHHHH_`` escapes (e.g. ``_x000D_`` = carriage return,
    ``_x005F_`` = a literal underscore that protects a following escape)."""
    if "_x" not in s:
        return s
    return _OOXML_ESC.sub(lambda m: chr(int(m.group(1), 16)), s)


def encode_ooxml_text(s: str) -> str:
    """Inverse of :func:`decode_ooxml_text` for text written to a workbook."""
    if not _NEEDS_ESC.search(s):
        return s

    def rep(m):
        t = m.group(0)
        if t.startswith("_x"):
            return "_x005F_" + t[1:]      # "_x000D_" literal -> "_x005F_x000D_"
        return f"_x{ord(t):04X}_"
    return _NEEDS_ESC.sub(rep, s)


def escape_text(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def escape_attr(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("\n", "&#10;").replace("\r", "&#13;")
            .replace("\t", "&#9;"))


def serialize(elem: ET.Element, nsmap: dict[str, str]) -> str:
    """Serialise ``elem`` using the destination document's prefixes
    (``nsmap``: uri -> prefix).  Unknown namespaces are declared locally."""
    parts: list[str] = []
    counter = [0]

    def prefix_for(uri: str, scope: dict[str, str], decls: dict[str, str], attr: bool) -> str:
        if uri == XML_NS:
            return "xml"
        p = scope.get(uri)
        if p is None or (attr and p == ""):
            # attributes cannot use the default namespace
            alt = [pp for u, pp in nsmap.items() if u == uri and pp]
            if alt:
                return alt[0]
            counter[0] += 1
            p = f"bg{counter[0]}"
            scope[uri] = p
            decls[uri] = p
        return p

    def qname(tag: str, scope, decls, attr=False) -> str:
        if tag.startswith("{"):
            uri, loc = tag[1:].split("}", 1)
            p = prefix_for(uri, scope, decls, attr)
            return f"{p}:{loc}" if p else loc
        return tag

    def walk(el: ET.Element, scope: dict[str, str]):
        scope = dict(scope)
        decls: dict[str, str] = {}
        name = qname(el.tag, scope, decls)
        attr_txt = []
        for k, v in el.attrib.items():
            attr_txt.append(f'{qname(k, scope, decls, attr=True)}="{escape_attr(v)}"')
        decl_txt = [f'xmlns:{p}="{escape_attr(u)}"' for u, p in decls.items()]
        head = " ".join([name] + decl_txt + attr_txt)
        children = list(el)
        if el.text is None and not children:
            parts.append(f"<{head}/>")
        else:
            parts.append(f"<{head}>")
            if el.text:
                parts.append(escape_text(el.text))
            for ch in children:
                walk(ch, scope)
                if ch.tail:
                    parts.append(escape_text(ch.tail))
            parts.append(f"</{name}>")

    walk(elem, dict(nsmap))
    return "".join(parts)


def canon(elem: ET.Element | None) -> tuple | None:
    """Hashable canonical form of an element (attribute order independent,
    whitespace-only text ignored)."""
    if elem is None:
        return None
    text = elem.text if elem.text and elem.text.strip() else ""
    return (elem.tag, tuple(sorted(elem.attrib.items())), text,
            tuple(canon(c) for c in elem))


def flatten(elem: ET.Element | None, prefix: str = "", skip_attrs: frozenset = frozenset()) -> dict[str, str]:
    """Flatten an element into dotted keys, e.g. ``font.color.rgb``."""
    out: dict[str, str] = {}
    if elem is None:
        return out

    def walk(el: ET.Element, path: str):
        for k, v in el.attrib.items():
            lk = local(k)
            if lk in skip_attrs:
                continue
            out[f"{path}.{lk}" if path else lk] = v
        kids = list(el)
        if not el.attrib and not kids:
            txt = (el.text or "").strip()
            out[path] = txt or "1"
        elif el.text and el.text.strip():
            out[f"{path}.text" if path else "text"] = el.text.strip()
        counts: dict[str, int] = {}
        for ch in kids:
            nm = local(ch.tag)
            counts[nm] = counts.get(nm, 0) + 1
            key = nm if counts[nm] == 1 else f"{nm}[{counts[nm]}]"
            walk(ch, f"{path}.{key}" if path else key)

    walk(elem, prefix)
    return out
