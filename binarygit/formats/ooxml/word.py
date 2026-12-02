"""Word (.docx) plugin: paragraph-level diff and three-way merge.

Two branches editing different paragraphs (or different cells of a table,
different styles, headers, footnotes ...) merge automatically.  A paragraph
edited on both branches is merged word by word (runmerge.py); only edits to
the same words are a conflict, resolved with ours / theirs / base or typed
text.
Paragraphs are matched by Word's ``w14:paraId`` when present, otherwise by
text similarity.  Revision-session ids (``w:rsid*``), proofing marks and
other save noise are ignored when comparing.
"""

from __future__ import annotations

import posixpath
import re

from binarygit.core.model import (CAT_ADDED, CAT_DELETED, CAT_FORMAT, CAT_METADATA, CAT_MODIFIED, Change, FileDiff,
                                  MergeSession)
from binarygit.core.opc import Package
from binarygit.core.plugin import Capabilities, FormatPlugin
from binarygit.core.xmltree import XNode, parse
from binarygit.formats import docview
from binarygit.formats.ooxml.common import CoreProfile, OoxmlMergeSession, auto_ours
from binarygit.formats.ooxml.opcmerge import OpcMerger
from binarygit.formats.treemerge import Profile, TreeMerger

IDENT = {
    "w:p": "w14:paraId", "w:style": "w:styleId", "w:abstractNum": "w:abstractNumId", "w:num": "w:numId",
    "w:footnote": "w:id", "w:endnote": "w:id", "w:comment": "w:id", "w:rsid": "w:val", "w:font": "w:name",
    "w15:person": "w15:author", "w15:commentEx": "w15:paraId", "w16cid:commentId": "w16cid:paraId",
    "w16cex:commentExtensible": "w16cex:durableId", "w:lsdException": "w:name", "w:docVar": "w:name",
    "w:hdr": None, "w:ftr": None,
}
KINDS = {"w:p": "paragraph", "w:tbl": "table", "w:tr": "table row", "w:tc": "table cell", "w:style": "style",
         "w:num": "list definition", "w:abstractNum": "list definition", "w:sectPr": "section settings",
         "w:footnote": "footnote", "w:endnote": "endnote", "w:comment": "comment", "w:sdt": "content control"}
ATOMIC = {"w:p", "w:sectPr", "w:style", "w:abstractNum", "w:num", "w:rPr", "w:pPr", "w:tblPr", "w:tcPr", "w:trPr"}
NOISE = {"w:proofErr", "w:lastRenderedPageBreak"}


def para_text(p: XNode) -> str:
    out: list[str] = []

    def walk(n: XNode):
        for c in n.kids():
            if c.kind != "el":
                continue
            t = c.tag
            if t in ("w:t",):
                out.append(c.text)
            elif t == "w:tab":
                out.append("\t")
            elif t in ("w:br", "w:cr"):
                out.append("\n")
            elif t == "w:noBreakHyphen":
                out.append("-")
            elif t in ("w:delText", "w:instrText", "w:rPr", "w:pPr", "w:del", "w:moveFrom"):
                continue
            else:
                walk(c)
    walk(p)
    return "".join(out)


def table_rows(tbl: XNode) -> list[str]:
    rows = []
    for tr in tbl.findall("w:tr"):
        cells = []
        for tc in tr.findall("w:tc"):
            cells.append(" ".join(para_text(p) for p in tc.iter("w:p")).strip())
        rows.append(" | ".join(cells))
    return rows


class WordProfile(Profile):
    def ignore_attr(self, name: str) -> bool:
        return name.startswith("w:rsid") or name == "w14:textId"

    def ident(self, n: XNode) -> str | None:
        a = IDENT.get(n.tag)
        v = n.attrs.get(a) if a else None
        return f"{a}={v}" if v is not None else None

    def atomic(self, n: XNode) -> bool:
        return n.tag in ATOMIC

    def ignore_node(self, n: XNode) -> bool:
        return n.kind == "el" and n.tag in NOISE

    def sim_text(self, n: XNode) -> str | None:
        if n.tag == "w:p":
            return para_text(n)
        if n.tag == "w:tbl":
            return "\n".join(table_rows(n))
        if n.tag in ("w:tr", "w:tc"):
            return " ".join(para_text(p) for p in n.iter("w:p"))
        return None

    def kind_of(self, n: XNode) -> str:
        return KINDS.get(n.tag, "element")

    def label(self, n: XNode) -> str:
        return n.tag if n.kind == "el" else f"{n.kind}()"

    def where(self, n: XNode, path: str) -> str:
        if n.tag in ("w:p", "w:tbl", "w:tr", "w:tc"):
            return f"{KINDS[n.tag]} “{_clip(self.sim_text(n) or '', 40)}”"
        if n.tag == "w:style":
            return self.describe(n)
        return path

    def describe(self, n: XNode | None):
        if n is None:
            return None
        if n.tag == "w:p":
            return para_text(n)
        if n.tag == "w:tbl":
            return "\n".join(table_rows(n))
        if n.tag in ("w:tr", "w:tc"):
            return " | ".join(" ".join(para_text(p) for p in tc.iter("w:p")) for tc in (n.findall("w:tc") or [n]))
        if n.tag == "w:style":
            name = n.find("w:name")
            return f"style {name.attrs.get('w:val') if name is not None else n.attrs.get('w:styleId')}"
        return super().describe(n)

    def merge_atomic(self, b: XNode, o: XNode, t: XNode) -> XNode | None:
        if o.tag != "w:p":
            return None
        from binarygit.formats.ooxml.runmerge import WORD, merge_paragraph
        return merge_paragraph(b, o, t, WORD, merge_node=self.merge_nested)

    def manual_node(self, ours: XNode, value: str) -> XNode | None:
        if ours.tag != "w:p":
            return None
        p = XNode("el", "w:p", dict(ours.attrs))
        ppr = ours.find("w:pPr")
        if ppr is not None:
            p.children.append(ppr.copy())
        first = next((r for r in ours.iter("w:r")), None)
        rpr = first.find("w:rPr") if first is not None else None
        lines = value.split("\n")
        r = XNode("el", "w:r")
        if rpr is not None:
            r.children.append(rpr.copy())
        for i, line in enumerate(lines):
            if i:
                br = XNode("el", "w:br")
                br.empty = True
                r.children.append(br)
            t = XNode("el", "w:t", {"xml:space": "preserve"} if line != line.strip() or not line else {}, text=line)
            r.children.append(t)
        p.children.append(r)
        p.empty = False
        return p


def profile_for(name: str) -> Profile | None:
    if name == "docProps/core.xml":
        return CoreProfile()
    if name.startswith("word/"):
        return WordProfile()
    return Profile()


def part_label(name: str, _merger=None) -> str:
    base = posixpath.basename(name)
    m = re.fullmatch(r"(header|footer)(\d*)\.xml", base)
    if m:
        return f"{m.group(1).capitalize()} {m.group(2)}".strip()
    return {"document.xml": "Document body", "styles.xml": "Styles", "numbering.xml": "List numbering",
            "footnotes.xml": "Footnotes", "endnotes.xml": "Endnotes", "comments.xml": "Comments",
            "settings.xml": "Document settings", "core.xml": "Document properties",
            "fontTable.xml": "Fonts"}.get(base, name)


# ---------------------------------------------------------------------------
# reading

class DocxContent:
    """Paragraph-level view of a .docx (body, headers, footers, notes)."""

    def __init__(self, data: bytes, name: str = "document"):
        self.pkg = Package.from_bytes(data, name)
        self.main = self.pkg.main_part()
        self.styles = self._style_names()
        self.sections: dict[str, list[dict]] = {}
        self.sections[part_label(self.main)] = self._blocks(self.main)
        for r in self.pkg.rels(self.main):
            short = r.short_type
            if r.mode == "External" or short not in ("header", "footer", "footnotes", "endnotes", "comments"):
                continue
            tgt = Package.resolve(self.main, r.target)
            if self.pkg.has(tgt):
                self.sections[part_label(tgt)] = self._blocks(tgt)

    def _style_names(self) -> dict[str, str]:
        out = {}
        for r in self.pkg.rels(self.main):
            if r.short_type == "styles":
                data = self.pkg.get(Package.resolve(self.main, r.target))
                if data:
                    for st in parse(data).root.findall("w:style"):
                        nm = st.find("w:name")
                        out[st.attrs.get("w:styleId", "")] = nm.attrs.get("w:val", "") if nm is not None else ""
        return out

    def _blocks(self, part: str) -> list[dict]:
        root = parse(self.pkg.get(part), part).root
        body = root.find("w:body") if root.tag == "w:document" else root
        blocks: list[dict] = []
        tm = TreeMerger(WordProfile(), [], [])

        def add(n: XNode, prefix: str = ""):
            if n.kind != "el":
                return
            if n.tag == "w:p":
                ppr = n.find("w:pPr")
                style = ""
                if ppr is not None:
                    ps = ppr.find("w:pStyle")
                    if ps is not None:
                        sid = ps.attrs.get("w:val", "")
                        style = self.styles.get(sid, sid)
                    if ppr.find("w:numPr") is not None:
                        style = (style + " · list").strip(" ·")
                blocks.append({"text": prefix + para_text(n), "tag": style or None,
                               "key": n.attrs.get("w14:paraId"), "canon": tm.canon(n)})
            elif n.tag == "w:tbl":
                for i, (tr, txt) in enumerate(zip(n.findall("w:tr"), table_rows(n), strict=False)):
                    blocks.append({"text": txt, "tag": f"table row {i + 1}", "key": tr.attrs.get("w14:paraId"),
                                   "canon": tm.canon(tr)})
            elif n.tag in ("w:sdt",):
                content = n.find("w:sdtContent")
                for c in (content.kids() if content is not None else []):
                    add(c)
            elif n.tag in ("w:footnote", "w:endnote", "w:comment"):
                if n.attrs.get("w:type") in ("separator", "continuationSeparator", "continuationNotice"):
                    return
                for c in n.kids():
                    add(c, f"[{KINDS[n.tag]} {n.attrs.get('w:id')}] " if c is n.elements()[0] else "")
            elif n.tag == "w:sectPr":
                return
            else:
                for c in n.kids():
                    add(c)
        for c in (body.kids() if body is not None else []):
            add(c)
        return blocks

    def text(self) -> str:
        out = []
        for name, blocks in self.sections.items():
            out.append(f"== {name} ==")
            for b in blocks:
                out.append((f"[{b['tag']}] " if b["tag"] else "") + b["text"])
        return "\n".join(out) + "\n"


def diff_sections(fd: FileDiff, old: dict[str, list[dict]], new: dict[str, list[dict]], unit: str = "Paragraph") -> list[dict]:
    sections = []
    for name in list(new) + [n for n in old if n not in new]:
        ob, nb = old.get(name), new.get(name)
        first = len(fd.changes)
        ob_, nb_ = ob or [], nb or []
        ko = [b["key"] or ("t", b["text"]) for b in ob_]
        kn = [b["key"] or ("t", b["text"]) for b in nb_]
        full, _, _ = docview.aligned_rows([b["text"] for b in ob_], [b["text"] for b in nb_],
                                          [b["tag"] for b in ob_], [b["tag"] for b in nb_], ko, kn, collapse_rows=False)
        for k, row in enumerate(full):
            i, j = (row["ol"] or 0) - 1, (row["nl"] or 0) - 1
            where = f"¶{j + 1}" if row["nl"] else f"¶{i + 1} (old)"
            d = {"row_full": k}
            if row["s"] == "added":
                fd.add(Change("paragraph_added", CAT_ADDED, "paragraph", name, where, None, row["n"], d,
                              f"{name}: {unit.lower()} added: {_clip(row['n'])}"))
            elif row["s"] == "deleted":
                fd.add(Change("paragraph_deleted", CAT_DELETED, "paragraph", name, where, row["o"], None, d,
                              f"{name}: {unit.lower()} removed: {_clip(row['o'])}"))
            elif row["s"] == "modified":
                fd.add(Change("paragraph_changed", CAT_MODIFIED, "paragraph", name, where, row["o"], row["n"], d,
                              f"{name} {where}: “{_clip(row['o'], 35)}” → “{_clip(row['n'], 35)}”"))
            elif ob_[i]["canon"] != nb_[j]["canon"]:
                row["s"] = "modified"
                row["fmt"] = True
                fd.add(Change("paragraph_formatting", CAT_FORMAT, "paragraph", name, where, None, None, d,
                              f"{name}: formatting of {unit.lower()} {where} changed"))
        rows, omap, nmap = docview.collapse(full)
        # translate full-row indexes to collapsed rows
        back = {}
        for idx, r in enumerate(full):
            if r["nl"] is not None:
                back[idx] = nmap.get(r["nl"] - 1)
            elif r["ol"] is not None:
                back[idx] = omap.get(r["ol"] - 1)
        for ch in fd.changes[first:]:
            ch.detail["row"] = back.get(ch.detail.pop("row_full"))
            ch.detail["section"] = name
        status = "added" if ob is None else "deleted" if nb is None else "modified" if len(fd.changes) > first else "unchanged"
        sections.append(docview.section(name, status, rows, len(fd.changes) - first))
    return sections


def _clip(s: str | None, n: int = 70) -> str:
    s = (s or "").replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def part_changes(fd: FileDiff, old: Package | None, new: Package | None, skip: set[str]) -> None:
    """Parts added / removed / changed outside the text sections (styles, media ...)."""
    on = {n for n in (old.order if old else []) if not n.endswith(".rels")}
    nn = {n for n in (new.order if new else []) if not n.endswith(".rels")}
    for n in sorted(on | nn):
        if n in skip or n == "[Content_Types].xml" or auto_ours(n):
            continue
        a = old.parts.get(n) if old else None
        b = new.parts.get(n) if new else None
        if a == b:
            continue
        label = part_label(n)
        if a is None:
            fd.add(Change("part_added", CAT_ADDED, "part", None, n, None, len(b), {}, f"{label} added"))
        elif b is None:
            fd.add(Change("part_removed", CAT_DELETED, "part", None, n, len(a), None, {}, f"{label} removed"))
        else:
            cat = CAT_FORMAT if n.endswith(("styles.xml", "numbering.xml", "theme1.xml")) else CAT_METADATA
            fd.add(Change("part_modified", cat, "part", None, n, None, None, {}, f"{label} changed"))


# ---------------------------------------------------------------------------

class WordMergeSession(OoxmlMergeSession):
    format = "word"
    lo_suffix = ".docx"

    def make_merger(self, base, ours, theirs, path) -> OpcMerger:
        return OpcMerger(base, ours, theirs, path, profile_for=profile_for, auto_ours=auto_ours,
                         describe_part=part_label, conflicts=self.conflicts, notes=self.notes, warnings=self.warnings)

    def extra_checks(self, data, rep) -> None:
        try:
            DocxContent(data, self.path)
            rep.checks.append("Document text readable")
        except Exception as exc:  # noqa: BLE001
            rep.errors.append(f"Merged document cannot be read: {exc}")


class WordPlugin(FormatPlugin):
    name = "word"
    label = "Word document"
    extensions = (".docx", ".docm", ".dotx", ".dotm")
    capabilities = Capabilities(diff=True, merge=True, textconv=True, visual="document")
    priority = 60

    def diff(self, old, new, path="", old_label="old", new_label="new", options=None) -> FileDiff:
        fd = FileDiff(path=path, format="word", old_label=old_label, new_label=new_label)
        co = DocxContent(old, old_label) if old is not None else None
        cn = DocxContent(new, new_label) if new is not None else None
        sections = diff_sections(fd, co.sections if co else {}, cn.sections if cn else {})
        text_parts = set()
        for c in (co, cn):
            if c:
                text_parts.add(c.main)
                text_parts |= {Package.resolve(c.main, r.target) for r in c.pkg.rels(c.main)
                               if r.mode != "External" and r.short_type in ("header", "footer", "footnotes", "endnotes", "comments")}
        part_changes(fd, co.pkg if co else None, cn.pkg if cn else None, text_parts | {"docProps/core.xml"})
        fd.identical = not fd.changes
        fd.view = {"kind": "document", "mode": "prose", "sections": sections}
        return fd

    def merge(self, base, ours, theirs, path="", options=None) -> MergeSession:
        return WordMergeSession(base, ours, theirs, path, options)

    def textconv(self, data: bytes, path: str = "") -> str:
        return DocxContent(data, path).text()
