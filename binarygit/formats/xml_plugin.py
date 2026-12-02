"""Generic XML plugin: semantic diff and three-way merge of element trees.

Typical targets are project files (.csproj, .props), resource files (.resx),
configuration, SVG and data exports.  Children are aligned by identity
attributes (``Include``, ``id``, ``name`` ...) so two branches adding
different ``PackageReference`` items merge cleanly.  Namespace prefixes,
declarations, comments and the prolog are preserved (see
:mod:`binarygit.core.xmltree`).
"""

from __future__ import annotations

from binarygit.core.errors import MergeError
from binarygit.core.merge3 import align
from binarygit.core.model import (CAT_ADDED, CAT_DELETED, CAT_MODIFIED, CAT_STRUCTURE, CHOICE_OURS, CHOICE_THEIRS,
                                  Change, FileDiff, MergeNote, MergeSession, ValidationReport)
from binarygit.core.plugin import Capabilities, FormatPlugin
from binarygit.core.xmltree import XDoc, XNode, parse, to_string
from binarygit.formats import docview
from binarygit.formats.treemerge import Profile, TreeMerger

MAX_XML = 64 << 20


def _attrs(n: XNode) -> str:
    return "".join(f' {k}="{v}"' for k, v in n.attrs.items())


def pretty_lines(root: XNode) -> tuple[list[str], dict[int, int]]:
    """Normalised, indented rendering for display; returns lines and node id -> line index."""
    lines: list[str] = []
    where: dict[int, int] = {}

    def walk(n: XNode, level: int):
        ind = "  " * level
        where[id(n)] = len(lines)
        if n.kind == "comment":
            lines.append(f"{ind}<!--{n.text.strip()}-->")
            return
        if n.kind == "pi":
            lines.append(f"{ind}<?{n.tag} {n.text}?>")
            return
        kids = n.kids()
        text = n.text.strip()
        if not kids:
            lines.append(f"{ind}<{n.tag}{_attrs(n)}>{text}</{n.tag}>" if text else f"{ind}<{n.tag}{_attrs(n)}/>")
            return
        lines.append(f"{ind}<{n.tag}{_attrs(n)}>")
        if text:
            lines.append(f"{ind}  {text}")
        for c in kids:
            walk(c, level + 1)
            if c.tail and c.tail.strip():
                lines.append(f"{ind}  {c.tail.strip()}")
        lines.append(f"{ind}</{n.tag}>")

    walk(root, 0)
    return lines, where


class XmlDiffer:
    def __init__(self, fd: FileDiff, profile: Profile, ow: dict[int, int], nw: dict[int, int], section: str | None = None):
        self.fd, self.p, self.ow, self.nw, self.section = fd, profile, ow, nw, section
        self.tm = TreeMerger(profile, [], [])

    def _ch(self, kind, cat, path, old, new, desc, o=None, n=None):
        d = {"path": path}
        if o is not None and id(o) in self.ow:
            d["line_old"] = self.ow[id(o)] + 1
        if n is not None and id(n) in self.nw:
            d["line_new"] = self.nw[id(n)] + 1
        self.fd.add(Change(kind, cat, "element", self.section, path, old, new, d, desc))

    def diff(self, o: XNode, n: XNode, path: str):
        if self.tm.eq(o, n):
            return
        if o.tag != n.tag:
            self._ch("element_replaced", CAT_MODIFIED, path, o.tag, n.tag, f"{path}: <{o.tag}> replaced by <{n.tag}>", o, n)
            return
        for k in list(o.attrs) + [k for k in n.attrs if k not in o.attrs]:
            if self.p.ignore_attr(k):
                continue
            a, b = o.attrs.get(k), n.attrs.get(k)
            if a == b:
                continue
            kind = "attribute_added" if a is None else "attribute_removed" if b is None else "attribute_changed"
            self._ch(kind, CAT_MODIFIED, f"{path}/@{k}", a, b, f"{path}/@{k}: {_q(a)} → {_q(b)}", o, n)
        if o.text.strip() != n.text.strip():
            self._ch("text_changed", CAT_MODIFIED, path, o.text.strip(), n.text.strip(),
                     f"{path}: text {_q(o.text.strip())} → {_q(n.text.strip())}", o, n)
        ok, nk = o.kids(), n.kids()
        pairs = align(ok, nk, key=self.tm.key, sim=self.tm.sim)
        po, pn = {a for a, _ in pairs}, {b for _, b in pairs}
        counter: dict[str, int] = {}

        def cpath(x: XNode) -> str:
            lab = self.p.label(x)
            counter[lab] = counter.get(lab, 0) + 1
            return f"{path}/{lab}" if self.p.ident(x) else f"{path}/{lab}[{counter[lab]}]"
        for i, x in enumerate(ok):
            if i not in po:
                self._ch("element_removed", CAT_DELETED, f"{path}/{self.p.label(x)}", self.p.describe(x), None,
                         f"{path}: <{x.tag}> removed" if x.kind == "el" else f"{path}: {x.kind} removed", x, None)
        for j, x in enumerate(nk):
            if j not in pn:
                self._ch("element_added", CAT_ADDED, f"{path}/{self.p.label(x)}", None, self.p.describe(x),
                         f"{path}: <{x.tag}> added" if x.kind == "el" else f"{path}: {x.kind} added", None, x)
        if any(a != b for a, b in pairs) and len(ok) == len(nk) and len(pairs) == len(ok):
            self._ch("children_reordered", CAT_STRUCTURE, path, None, None, f"{path}: children reordered", o, n)
        for a, b in pairs:
            self.diff(ok[a], nk[b], cpath(nk[b]))


def _q(v) -> str:
    if v is None:
        return "∅"
    s = str(v)
    return repr(s if len(s) <= 50 else s[:47] + "…")


class XmlMergeSession(MergeSession):
    format = "xml"

    def __init__(self, base: bytes | None, ours: bytes, theirs: bytes, path: str, profile: Profile | None = None):
        super().__init__(path)
        self.ours_bytes, self.theirs_bytes = ours, theirs
        self.taken: bytes | None = None
        if ours == theirs or theirs == base:
            self.taken = ours
            return
        if base is not None and ours == base:
            self.taken = theirs
            self.notes.append(MergeNote("theirs", "Took theirs' version (ours unchanged)"))
            return
        for d in (base, ours, theirs):
            if d is not None and len(d) > MAX_XML:
                raise MergeError("XML file too large for a structural merge")
        self.doc_o = parse(ours, path)
        doc_t = parse(theirs, path)
        doc_b = parse(base, path) if base else None
        if not base:
            self.warnings.append("No common ancestor: both versions were merged as additions")
        self.tm = TreeMerger(profile or Profile(), self.conflicts, self.notes)
        self.tm.merge(doc_b.root if doc_b else None, self.doc_o.root, doc_t.root)

    def _doc(self) -> XDoc:
        self.tm.finalize()
        d = self.doc_o
        return XDoc(d.prolog, self.tm.result_root(), d.epilog, d.crlf, d.slash, d.encoding)

    def build_output(self, allow_unresolved: bool = False) -> bytes:
        if self.whole_file_choice == CHOICE_OURS:
            return self.ours_bytes
        if self.whole_file_choice == CHOICE_THEIRS:
            return self.theirs_bytes
        if self.taken is not None:
            return self.taken
        if self.unresolved and not allow_unresolved:
            raise ValueError("unresolved conflicts")
        return self._doc().to_bytes()

    def validate(self, data: bytes) -> ValidationReport:
        rep = ValidationReport(ok=True)
        try:
            d = parse(data, self.path)
            rep.checks.append("Merged XML is well-formed")
            if self.whole_file_choice is None and self.taken is None:
                self.tm.finalize()
                if to_string(d.root) != to_string(self.tm.result_root()):
                    rep.ok = False
                    rep.errors.append("Re-parsed XML differs from the merge plan")
                else:
                    rep.checks.append("Content matches the merge plan")
        except Exception as exc:  # noqa: BLE001
            rep.ok = False
            rep.errors.append(str(exc))
        return rep


class XmlPlugin(FormatPlugin):
    name = "xml"
    label = "XML"
    extensions = (".xml", ".svg", ".xsd", ".xsl", ".xslt", ".csproj", ".vbproj", ".fsproj", ".vcxproj", ".props",
                  ".targets", ".resx", ".xaml", ".plist", ".config", ".nuspec", ".pom", ".xlf", ".xliff", ".gpx", ".kml")
    capabilities = Capabilities(diff=True, merge=True, textconv=True, visual="document")
    priority = 30

    def diff(self, old, new, path="", old_label="old", new_label="new", options=None) -> FileDiff:
        fd = FileDiff(path=path, format="xml", old_label=old_label, new_label=new_label)
        do = parse(old, path) if old is not None else None
        dn = parse(new, path) if new is not None else None
        ol, ow = pretty_lines(do.root) if do else ([], {})
        nl, nw = pretty_lines(dn.root) if dn else ([], {})
        if do and dn:
            XmlDiffer(fd, Profile(), ow, nw).diff(do.root, dn.root, "/" + Profile().label(dn.root))
        else:
            fd.add(Change("file_added" if do is None else "file_deleted", CAT_ADDED if do is None else CAT_DELETED,
                          "file", None, None, None, None, {}, "File added" if do is None else "File deleted"))
        rows, omap, nmap = docview.aligned_rows(ol, nl)
        docview.locate(fd.changes, 0, omap, nmap, path or "document")
        fd.identical = not fd.changes
        status = "added" if do is None else "deleted" if dn is None else "modified" if fd.changes else "unchanged"
        fd.view = {"kind": "document", "mode": "code",
                   "sections": [docview.section(path or "document", status, rows, len(fd.changes))]}
        return fd

    def merge(self, base, ours, theirs, path="", options=None) -> MergeSession:
        return XmlMergeSession(base, ours, theirs, path)

    def textconv(self, data: bytes, path: str = "") -> str:
        return "\n".join(pretty_lines(parse(data, path).root)[0]) + "\n"
