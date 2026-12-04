"""OpenDocument (LibreOffice) files: .odt, .ods, .odp - diff and three-way merge.

An ODF file is a ZIP with ``content.xml``, ``styles.xml``, ``meta.xml``,
``settings.xml``, a manifest and pictures.  The XML parts are merged element
by element with the tree merger (paragraphs as units; styles, sheets, slides
and frames by name), other files as whole files.  A paragraph changed on both
branches is merged word by word (odfwords.py); spreadsheet sheets changed on
both branches are merged on aligned rows and columns first (odsgrid.py).

LibreOffice renumbers its *automatic* styles (P1, T3, ce5 ...) on every
save, so the same formatting has different names in different versions.
Before comparing or merging, every automatic style is renamed after a hash
of its definition, in all three versions, and duplicate definitions are
folded: identical formatting then has identical names everywhere.
LibreOffice renumbers them again the next time it saves.
"""

from __future__ import annotations

import hashlib
import io
import posixpath
import re
import zipfile

from binarygit.core.errors import UnsupportedFormatError
from binarygit.core.model import (CAT_ADDED, CAT_DELETED, CAT_FORMAT, CAT_METADATA, CHOICE_OURS, CHOICE_THEIRS, Change,
                                  Conflict, FileDiff, MergeNote, MergeSession, ValidationReport)
from binarygit.core.opc import Package
from binarygit.core.plugin import Capabilities, FormatPlugin
from binarygit.core.xmltree import XDoc, XNode, parse
from binarygit.formats.odfwords import EMPTY_STYLES, merge_paragraph, volatile
from binarygit.formats.treemerge import Profile, TreeMerger, materialize

MIMETYPES = {
    "application/vnd.oasis.opendocument.text": "odt",
    "application/vnd.oasis.opendocument.text-template": "odt",
    "application/vnd.oasis.opendocument.spreadsheet": "ods",
    "application/vnd.oasis.opendocument.spreadsheet-template": "ods",
    "application/vnd.oasis.opendocument.presentation": "odp",
    "application/vnd.oasis.opendocument.presentation-template": "odp",
}
MANIFEST = "META-INF/manifest.xml"
NOISE_PARTS = ("Thumbnails/thumbnail.png", "layout-cache", "manifest.rdf")   # regenerated on every save: ours wins
RSID = {"officeooo:rsid", "officeooo:paragraph-rsid"}
# attributes that change on every save without anyone editing (save-time fields, ids)
NOISE_ATTRS = RSID | {"xml:id", "text:date-value", "text:time-value", "text:continue-list"}


def _style_names(k: str, v: str) -> list[str]:
    """The style names an attribute refers to (``*-class-names`` hold several)."""
    if k.endswith("class-names"):
        return v.split()
    return [v] if _style_ref(k) else []


def used_auto_styles(root: XNode) -> set[str] | None:
    """Automatic styles the part uses - directly, or through another used
    automatic style (parent, list, data or page-layout style); None when the
    part has no automatic styles."""
    auto = next((c for c in root.kids() if c.kind == "el" and c.tag == "office:automatic-styles"), None)
    if auto is None:
        return None
    defs = {c.attrs["style:name"]: c for c in auto.kids() if c.kind == "el" and "style:name" in c.attrs}
    used: set[str] = set()
    todo: list[str] = []

    def note(n: XNode) -> None:
        for k, v in n.attrs.items():
            for name in _style_names(k, v):
                if name in defs and name not in used:
                    used.add(name)
                    todo.append(name)

    def scan(n: XNode) -> None:
        if n is auto:
            return
        note(n)
        for c in n.kids():
            if c.kind == "el":
                scan(c)
    scan(root)
    while todo:
        for x in defs[todo.pop()].iter():
            note(x)
    return used


def doc_key(root: XNode) -> str:
    """Comparable form of a whole part: save noise left out - automatic styles
    nothing uses (LibreOffice writes leftovers on some saves and not on
    others), the order of automatic styles and of manifest entries."""
    used = used_auto_styles(root)

    def walk(n: XNode, in_default: bool = False) -> str:
        # LibreOffice 24.2 writes the plain left-to-right direction of a default style on every
        # second save only: style:writing-mode="lr-tb" there means the same as no value
        attrs = "".join(f' {k}="{v}"' for k, v in sorted(n.attrs.items()) if k not in NOISE_ATTRS
                        and not (in_default and k == "style:writing-mode" and v == "lr-tb"))
        kids = [c for c in n.kids() if c.kind == "el"]
        if n.tag == "office:automatic-styles":
            kids = sorted((c for c in kids if used is None or "style:name" not in c.attrs or c.attrs["style:name"] in used),
                          key=lambda c: c.attrs.get("style:name", ""))
        elif n.tag == "manifest:manifest":
            kids = sorted(kids, key=lambda c: c.attrs.get("manifest:full-path", ""))
        inside = in_default or n.tag == "style:default-style"
        inner = "".join(walk(c, inside) + (c.tail or "").strip() for c in kids)
        text = "" if volatile(n) else (n.text or "").strip()
        return f"<{n.tag}{attrs}>{text}{inner}</{n.tag}>"
    return walk(root)


def is_xml_part(n: str) -> bool:
    return n.endswith(".xml") and not n.startswith("Configurations2/")


def has_auto_styles(n: str) -> bool:
    return posixpath.basename(n) in ("content.xml", "styles.xml")
MAX_ROWS = 200_000


# --------------------------------------------------------------------------- reading

class OdfPackage:
    def __init__(self, data: bytes, name: str = "document"):
        self.pkg = Package.from_bytes(data, name, require_ct=False)
        mt = self.pkg.parts.get("mimetype", b"").decode("ascii", "replace").strip()
        if mt not in MIMETYPES:
            raise UnsupportedFormatError(f"{name} is not an OpenDocument text, spreadsheet or presentation ({mt or 'no mimetype'})")
        self.mimetype = mt
        self.kind = MIMETYPES[mt]
        self.parts = self.pkg.parts
        self.order = self.pkg.order
        self._docs: dict[str, XDoc] = {}

    def doc(self, part: str) -> XDoc | None:
        if part not in self._docs:
            data = self.parts.get(part)
            if data is None:
                return None
            d = parse(data, part)
            if has_auto_styles(part):
                vertical_anchors(d.root)
                canonical_auto_styles(d.root)
            self._docs[part] = d
        return self._docs[part]


# LibreOffice swaps the two axes of a text box's anchor when it reads vertical
# (top-to-bottom) text back: (center, top) is written as (right, middle) on the
# next save and as (center, top) again on the one after.  Both are one anchor.
_TO_H = {"top": "right", "middle": "center", "bottom": "left"}
_TO_V = {v: k for k, v in _TO_H.items()}
H_ALIGN, V_ALIGN = "draw:textarea-horizontal-align", "draw:textarea-vertical-align"


def vertical_anchors(root: XNode) -> int:
    """Write the text-area anchor of every style with vertical writing in one
    form (the smaller of a pair and its swapped image); returns how many changed."""
    changed = 0
    for st in root.iter("style:style"):
        props = [c for c in st.kids() if c.kind == "el" and c.tag.startswith("style:") and c.tag.endswith("-properties")]
        if not any(p.attrs.get("style:writing-mode", "").startswith("tb") for p in props):
            continue
        for g in props:
            h, v = g.attrs.get(H_ALIGN), g.attrs.get(V_ALIGN)
            if h in _TO_V and v in _TO_H:
                swapped = (_TO_H[v], _TO_V[h])
                if swapped < (h, v):
                    g.attrs[H_ALIGN], g.attrs[V_ALIGN] = swapped
                    changed += 1
    return changed


def _style_ref(attr: str) -> bool:
    """Attributes that name a style (or page layout) defined in the same part."""
    return attr.endswith(("style-name", "layout-name")) or attr == "style:data-style-name"


def _canon(n: XNode, names: dict[str, str]) -> str:
    attrs = "".join(f' {k}="{names.get(v, v) if _style_ref(k) else v}"' for k, v in sorted(n.attrs.items())
                    if k != "style:name" and k not in NOISE_ATTRS)
    kids = "".join(_canon(c, names) for c in n.kids() if c.kind == "el")
    text = "" if volatile(n) else (n.text or "").strip()
    return f"<{n.tag}{attrs}>{text}{kids}</{n.tag}>"


def _no_properties(d: XNode) -> bool:
    """A text style that only records the editing session (rsid)."""
    return (d.tag == "style:style" and d.attrs.get("style:family") == "text"
            and set(d.attrs) <= {"style:name", "style:family"}
            and all(c.kind == "el" and c.tag == "style:text-properties" and set(c.attrs) <= RSID and not c.kids()
                    for c in d.kids()))


def canonical_auto_styles(root: XNode) -> dict[str, str]:
    """Rename the automatic styles of one XML part after their definitions
    (and update every reference); duplicates are folded into one."""
    auto = next((c for c in root.kids() if c.kind == "el" and c.tag == "office:automatic-styles"), None)
    if auto is None:
        return {}
    defs = [c for c in auto.kids() if c.kind == "el" and "style:name" in c.attrs]
    names: dict[str, str] = {}
    for _ in range(4):                   # styles refer to other automatic styles: iterate to a fixpoint
        new: dict[str, str] = {}
        for d in defs:
            old = d.attrs["style:name"]
            prefix = re.match(r"[A-Za-z]*", old).group(0) or "S"      # "T_1a2b..." (already renamed) keeps "T"
            h = hashlib.sha1((d.tag + _canon(d, names)).encode()).hexdigest()[:10]
            new[old] = f"{prefix}_{h}"
            if _no_properties(d):
                EMPTY_STYLES.add(new[old])
        if new == names:
            break
        names = new
    # fold duplicates, rename definitions
    seen: set[str] = set()
    keep = []
    for c in auto.kids():
        if c.kind == "el" and "style:name" in c.attrs:
            nn = names[c.attrs["style:name"]]
            if nn in seen:
                continue
            seen.add(nn)
            c.attrs["style:name"] = nn
            for k in list(c.attrs):
                if k in RSID:
                    del c.attrs[k]
        keep.append(c)
    auto.children = keep
    auto.slots = None
    # references everywhere in the part
    for n in root.iter():
        for k, v in list(n.attrs.items()):
            if _style_ref(k) and v in names:
                n.attrs[k] = names[v]
    return names


# --------------------------------------------------------------------------- text and grids

def text_of(n: XNode) -> str:
    """Plain text of a paragraph (spaces, tabs and line breaks expanded; notes skipped)."""
    out: list[str] = [n.text or ""]

    def walk(x: XNode):
        for c in x.kids():
            if c.kind != "el":
                continue
            if c.tag == "text:s":
                out.append(" " * int(c.attrs.get("text:c", "1") or 1))
            elif c.tag == "text:tab":
                out.append("\t")
            elif c.tag == "text:line-break":
                out.append("\n")
            elif volatile(c):                      # refilled on every save: its kind, not its value
                out.append("‹" + c.tag.split(":", 1)[1].replace("-", " ") + "›")
            elif c.tag not in ("office:annotation", "text:note"):
                out.append(c.text or "")
                walk(c)
            out.append(c.tail or "")
    walk(n)
    return "".join(out)


def _paras(root: XNode, skip=("office:annotation",)) -> list[XNode]:
    out: list[XNode] = []

    def walk(n: XNode):
        for c in n.kids():
            if c.kind != "el" or c.tag in skip:
                continue
            if c.tag in ("text:p", "text:h"):
                out.append(c)
            else:
                walk(c)
    walk(root)
    return out


def _block(p: XNode) -> dict:
    tag = p.tag.split(":")[1] + (f"{p.attrs.get('text:outline-level', '')}" if p.tag == "text:h" else "")
    return {"key": None, "text": text_of(p), "tag": tag, "canon": _canon(p, {})}


def text_sections(od: OdfPackage) -> dict[str, list[dict]]:
    """Paragraph blocks per section: document body, or one per slide."""
    doc = od.doc("content.xml")
    body = _find(doc.root, "office:body") if doc else None
    secs: dict[str, list[dict]] = {}
    if body is None:
        return secs
    if od.kind == "odp":
        for i, page in enumerate(x for x in body.iter("draw:page")):
            name = page.attrs.get("draw:name") or f"Slide {i + 1}"
            secs[f"Slide {i + 1}: {name}" if not name.lower().startswith("page") else f"Slide {i + 1}"] = \
                [_block(p) for p in _paras(page)]
    else:
        secs["Document"] = [_block(p) for p in _paras(body)]
    styles = od.doc("styles.xml")
    master = _find(styles.root, "office:master-styles") if styles else None
    if master is not None and od.kind == "odt":
        hf = [_block(p) for p in _paras(master)]
        if hf:
            secs["Headers and footers"] = hf
    return secs


def _find(n: XNode, tag: str) -> XNode | None:
    return next((x for x in n.iter(tag)), None)


def sheet_grids(od: OdfPackage) -> dict[str, dict[tuple[int, int], object]]:
    """Cell values per sheet (repeated rows / cells expanded, trailing empties ignored)."""
    doc = od.doc("content.xml")
    out: dict[str, dict] = {}
    if doc is None:
        return out
    for t in doc.root.iter("table:table"):
        grid: dict[tuple[int, int], object] = {}
        r = 0
        for row in (x for x in t.iter("table:table-row")):
            rep = int(row.attrs.get("table:number-rows-repeated", "1") or 1)
            cells = [c for c in row.kids() if c.kind == "el" and c.tag in ("table:table-cell", "table:covered-table-cell")]
            if not any(_cell_value(c) not in (None, "") for c in cells):
                r += rep
                continue
            for _ in range(min(rep, MAX_ROWS)):
                r += 1
                col = 0
                for c in cells:
                    crep = int(c.attrs.get("table:number-columns-repeated", "1") or 1)
                    v = _cell_value(c)
                    for _k in range(min(crep, 1024)):
                        col += 1
                        if v not in (None, ""):
                            grid[(r, col)] = v
            if r > MAX_ROWS:
                break
        out[t.attrs.get("table:name", f"Sheet{len(out) + 1}")] = grid
    return out


def _cell_value(c: XNode):
    f = c.attrs.get("table:formula")
    if f:
        return f
    vt = c.attrs.get("office:value-type")
    if vt in ("float", "percentage", "currency"):
        try:
            v = float(c.attrs.get("office:value", "0"))
            return int(v) if v.is_integer() else v
        except ValueError:
            return c.attrs.get("office:value")
    if vt in ("date",):
        return c.attrs.get("office:date-value")
    if vt in ("time",):
        return c.attrs.get("office:time-value")
    if vt == "boolean":
        return c.attrs.get("office:boolean-value") == "true"
    t = "\n".join(text_of(p) for p in c.kids() if p.kind == "el" and p.tag == "text:p")
    return t or None


# --------------------------------------------------------------------------- merge profile

IDENT = {"table:table": "table:name", "draw:page": "draw:name", "manifest:file-entry": "manifest:full-path",
         "config:config-item": "config:name", "config:config-item-set": "config:name",
         "config:config-item-map-named": "config:name", "config:config-item-map-entry": "config:name",
         "draw:frame": "draw:name", "text:bookmark": "text:name", "text:bookmark-start": "text:name",
         "text:bookmark-end": "text:name", "office:annotation": "office:name", "table:named-range": "table:name",
         "table:named-expression": "table:name", "text:sequence-decl": "text:name", "style:master-page": "style:name"}
ATOMIC = {"text:p", "text:h", "table:table-cell", "table:covered-table-cell", "style:style", "style:page-layout",
          "text:list-style", "number:number-style", "number:date-style", "number:time-style",
          "number:currency-style", "number:percentage-style", "number:text-style", "number:boolean-style"}
META_NOISE = {"meta:editing-cycles", "meta:editing-duration", "dc:date", "meta:generator", "meta:document-statistic",
              "meta:print-date", "meta:printed-by"}
CHART_LAYOUT = {"svg:x", "svg:y", "svg:width", "svg:height"}
KINDS = {"text:p": "paragraph", "text:h": "heading", "table:table-cell": "cell", "table:table-row": "row",
         "table:table": "sheet", "draw:page": "slide", "draw:frame": "frame", "style:style": "style"}


class OdfProfile(Profile):
    def __init__(self, part: str, kind: str = "odt", open_cells: bool = False, chart: bool = False):
        self.part = part
        self.kind = kind
        self.open_cells = open_cells
        self.chart = chart

    def volatile_text(self, n: XNode) -> bool:
        return volatile(n)

    def ignore_attr(self, name: str) -> bool:
        # a chart's legend / plot area positions are laid out again whenever its data changes
        return name in NOISE_ATTRS or (self.chart and name in CHART_LAYOUT)

    def ident(self, n: XNode) -> str | None:
        a = IDENT.get(n.tag)
        if a is None and n.tag.startswith(("style:", "number:", "text:list-style")) and "style:name" in n.attrs:
            a = "style:name"
        v = n.attrs.get(a) if a else None
        return f"{a}={v}" if v is not None else None

    def atomic(self, n: XNode) -> bool:
        if self.open_cells and n.tag == "table:table-cell":
            return False
        return n.tag in ATOMIC

    def merge_atomic(self, b: XNode, o: XNode, t: XNode) -> XNode | None:
        if o.tag in ("text:p", "text:h"):
            return merge_paragraph(b, o, t, self.ignore_attr, merge_node=self.merge_nested)
        if o.tag == "table:table-cell" and self.kind != "ods":
            # a table cell in a text document or slide: merge its paragraphs one by one
            return OdfProfile(self.part, self.kind, open_cells=True).merge_nested(b, o, t)
        return None

    def prefer_ours(self, n: XNode) -> bool:
        # automatic styles are rebuilt from all versions after the merge (union by hash name)
        return (self.part.endswith("settings.xml") or n.tag in META_NOISE or n.tag == "office:automatic-styles"
                # a chart's copy of its data: LibreOffice reads the cells again when it opens the file
                or (self.chart and n.tag == "table:table"))

    def sim_text(self, n: XNode) -> str | None:
        if n.tag in ("text:p", "text:h", "table:table-cell"):
            return text_of(n)
        if n.tag == "table:table-row":
            return "\t".join(text_of(c) for c in n.kids() if c.kind == "el")
        return None

    def kind_of(self, n: XNode) -> str:
        return KINDS.get(n.tag, "element")

    def label(self, n: XNode) -> str:
        return n.tag if n.kind == "el" else f"{n.kind}()"

    def where(self, n: XNode, path: str) -> str:
        if n.tag in ("text:p", "text:h", "table:table-cell"):
            t = text_of(n)
            return f"{KINDS[n.tag]} “{t[:40] + ('…' if len(t) > 40 else '')}”"
        return path

    def describe(self, n: XNode | None):
        if n is None:
            return None
        if n.tag in ("text:p", "text:h", "table:table-cell"):
            return text_of(n)
        return super().describe(n)

    def manual_node(self, ours: XNode, value: str) -> XNode | None:
        if ours.tag not in ("text:p", "text:h"):
            return None
        p = XNode("el", ours.tag, dict(ours.attrs))
        lines = value.split("\n")
        p.text = lines[0]
        for line in lines[1:]:
            br = XNode("el", "text:line-break")
            br.empty = True
            br.tail = line
            p.children.append(br)
        return p


# --------------------------------------------------------------------------- session

class OdfMergeSession(MergeSession):
    format = "odf"

    def __init__(self, base: bytes | None, ours: bytes, theirs: bytes, path: str, options: dict | None = None):
        super().__init__(path)
        self.options = options or {}
        self.ours_bytes, self.theirs_bytes = ours, theirs
        self.taken: bytes | None = None
        if ours == theirs or theirs == base:
            self.taken = ours
            return
        if base is not None and ours == base:
            self.taken = theirs
            self.notes.append(MergeNote("theirs", "Took theirs' version (ours unchanged)"))
            return
        self.o = OdfPackage(ours, "ours")
        self.t = OdfPackage(theirs, "theirs")
        self.b = OdfPackage(base, "base") if base else None
        if self.o.mimetype != self.t.mimetype:
            raise UnsupportedFormatError("ours and theirs are different kinds of document")
        if not base:
            self.warnings.append("No common ancestor: the files were merged as if both started empty")
        self.trees: dict[str, TreeMerger] = {}
        self.docs: dict[str, XDoc] = {}
        self.files: dict[str, bytes | None] = {}         # non-XML parts: chosen bytes (None = removed)
        if self.o.kind == "ods" and self.b is not None:
            self._align_sheets()
        names = list(self.o.order) + [n for n in self.t.order if n not in self.o.parts]
        bparts = self.b.parts if self.b else {}
        for n in names + [n for n in bparts if n not in self.o.parts and n not in self.t.parts]:
            if n == "mimetype" or n in self.files or n in self.trees:
                continue
            if n == MANIFEST:
                # LibreOffice writes the file list again on every save: it is rebuilt from the merged parts
                self.files[n] = self.o.parts.get(n)
                continue
            bo, oo, to = bparts.get(n), self.o.parts.get(n), self.t.parts.get(n)
            if is_xml_part(n) and oo is not None and to is not None:
                self._merge_xml(n)
                continue
            self._merge_file(n, bo, oo, to)

    def _align_sheets(self) -> None:
        """Sheets changed on both branches (and, when rows or columns moved,
        every changed sheet) are merged on aligned grids first; the merged
        rows and columns are then put into all three versions, so the element
        merge that follows sees them as unchanged."""
        from binarygit.formats.odsgrid import ROW, COL, GridMerge
        docs = [p.doc("content.xml") for p in (self.b, self.o, self.t)]
        if any(d is None for d in docs):
            return
        tables = [{t.attrs.get("table:name", ""): t for t in d.root.iter("table:table")} for d in docs]
        tb, to, tt = tables
        names = [n for n in to if n in tb and n in tt]
        ign = OdfProfile("content.xml").ignore_attr

        def key(x):
            from binarygit.formats.odfwords import canon
            return canon(x, ign)
        kb = {n: key(tb[n]) for n in names}
        changed_o = {n for n in names if key(to[n]) != kb[n]}
        changed_t = {n for n in names if key(tt[n]) != kb[n]}
        if not changed_o or not changed_t:
            return
        gm = GridMerge(ign, _cell_value)
        plans = gm.plan(names, tb, to, tt, changed_o, changed_t)
        if gm.recalc:
            self.notes.append(MergeNote("both", "Formulas whose results both branches changed are written without "
                                                "their old results; LibreOffice calculates them when it opens the file"))
        for n, plan in plans.items():
            for t in (tb[n], to[n], tt[n]):
                kids = t.kids()
                first = next((i for i, c in enumerate(kids) if c.kind == "el" and c.tag in (ROW, COL)), len(kids))
                keep = [c for c in kids if not (c.kind == "el" and c.tag in (ROW, COL))]
                at = sum(1 for c in kids[:first] if not (c.kind == "el" and c.tag in (ROW, COL)))
                t.children = keep[:at] + plan.cols + plan.rows + keep[at:]
                t.slots = None
            self.conflicts += plan.conflicts
            self.notes += plan.notes

    def _merge_xml(self, n: str) -> None:
        bd = self.b.doc(n) if self.b else None
        od, td = self.o.doc(n), self.t.doc(n)
        chart = next(od.root.iter("office:chart"), None) is not None
        tm = TreeMerger(OdfProfile(n, self.o.kind, chart=chart), self.conflicts, self.notes, n)
        tm.merge(bd.root if bd else None, od.root, td.root)
        self.trees[n] = tm
        self.docs[n] = od

    def _merge_file(self, n: str, b, o, t) -> None:
        if o == t or t == b:
            self.files[n] = o
        elif o == b:
            self.files[n] = t
            self.notes.append(MergeNote("theirs", f"{n}: " + ("removed" if t is None else "added" if b is None else "updated")
                                        + " from theirs", None, n))
        elif n in NOISE_PARTS or n.startswith("Configurations2/"):
            self.files[n] = o
        else:
            self.files[n] = o
            c = Conflict(category="file", sheet=None, ref=n,
                         description=f"{n} changed differently on both branches (whole file)",
                         base="present" if b is not None else "absent", ours="modified" if o is not None else "removed",
                         theirs="modified" if t is not None else "removed")
            c.apply = lambda ch, mv, n=n, o=o, t=t, b=b: self.files.__setitem__(
                n, {CHOICE_OURS: o, CHOICE_THEIRS: t}.get(ch, b))
            self.conflicts.append(c)

    def _union_auto_styles(self, n: str, root: XNode) -> None:
        """Automatic styles of the merged part: every definition (named after
        its content) of ours, theirs and base that the merged part uses."""
        auto = next((c for c in root.kids() if c.kind == "el" and c.tag == "office:automatic-styles"), None)
        if auto is None:
            return
        defs: dict[str, XNode] = {}
        for pkg in (self.o, self.t, self.b):
            d = pkg.doc(n) if pkg is not None else None
            a = next((c for c in d.root.kids() if c.kind == "el" and c.tag == "office:automatic-styles"), None) if d else None
            for c in (a.kids() if a is not None else []):
                if c.kind == "el" and "style:name" in c.attrs:
                    defs.setdefault(c.attrs["style:name"], c)
        used: set[str] = set()

        def scan(x: XNode) -> None:          # everything but the automatic styles themselves
            if x is auto:
                return
            for k, v in x.attrs.items():
                used.update(n for n in _style_names(k, v) if n in defs)
            for c in x.kids():
                if c.kind == "el":
                    scan(c)
        scan(root)
        todo = list(used)
        while todo:                          # styles refer to other automatic styles
            for x in defs[todo.pop()].iter():
                for k, v in x.attrs.items():
                    for n in _style_names(k, v):
                        if n in defs and n not in used:
                            used.add(n)
                            todo.append(n)
        auto.children = [c.copy() for name, c in defs.items() if name in used]
        auto.slots = None
        auto.empty = not auto.children

    def build_output(self, allow_unresolved: bool = False) -> bytes:
        if self.whole_file_choice == CHOICE_OURS:
            return self.ours_bytes
        if self.whole_file_choice == CHOICE_THEIRS:
            return self.theirs_bytes
        if self.taken is not None:
            return self.taken
        if self.unresolved and not allow_unresolved:
            raise ValueError("unresolved conflicts")
        parts: dict[str, bytes] = {}
        for n, tm in self.trees.items():
            tm.finalize()
            if has_auto_styles(n):
                self._union_auto_styles(n, tm.result_root())
            d = self.docs[n]
            parts[n] = XDoc(d.prolog, tm.result_root(), d.epilog, d.crlf, d.slash, d.encoding).to_bytes()
        for n, data in self.files.items():
            if data is not None:
                parts[n] = data
        parts[MANIFEST] = _fix_manifest(parts.get(MANIFEST), parts, self.o.mimetype, self.t.parts.get(MANIFEST))
        order = [n for n in self.o.order if n in parts and n != "mimetype"]
        order += [n for n in parts if n not in order and n != "mimetype"]
        return write_odf(self.o.mimetype, parts, order)

    def validate(self, data: bytes) -> ValidationReport:
        rep = ValidationReport(ok=True)
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                first = z.infolist()[0]
                if first.filename != "mimetype" or first.compress_type != zipfile.ZIP_STORED:
                    rep.errors.append("mimetype must be the first, uncompressed entry")
            od = OdfPackage(data, "merged")
            rep.checks.append("Package opens; mimetype first and uncompressed")
            for n in od.parts:
                if is_xml_part(n):
                    parse(od.parts[n], n)
            rep.checks.append("All XML parts are well-formed")
            man = parse(od.parts["META-INF/manifest.xml"], "manifest")
            listed = {e.attrs.get("manifest:full-path") for e in man.root.iter("manifest:file-entry")}
            missing = [n for n in od.parts if n not in listed and n != "mimetype" and not n.startswith("META-INF/")]
            if missing:
                rep.errors.append(f"Manifest does not list {missing[:3]}")
            else:
                rep.checks.append("Manifest lists every part")
            if od.kind == "ods":
                sheet_grids(od)
            else:
                text_sections(od)
            rep.checks.append("Content readable")
        except Exception as exc:  # noqa: BLE001
            rep.errors.append(f"Merged file cannot be read: {exc}")
        mode = self.options.get("libreoffice", "off")
        if mode != "off" and not rep.errors:
            from binarygit.formats.excel.external import convert_with_libreoffice, find_soffice
            so = find_soffice(self.options.get("libreoffice_path") or None)
            if so:
                try:
                    kind = MIMETYPES[self.o.mimetype if self.taken is None else OdfPackage(data).mimetype]
                    convert_with_libreoffice(data, so, "." + kind, target=kind)
                    rep.checks.append("Opened by LibreOffice")
                except Exception as exc:  # noqa: BLE001
                    rep.errors.append(f"LibreOffice cannot open the merged file: {exc}")
            elif mode == "required":
                rep.errors.append("LibreOffice check is required but LibreOffice was not found")
        rep.ok = not rep.errors
        return rep


def _fix_manifest(data: bytes | None, parts: dict[str, bytes], mimetype: str, other: bytes | None = None) -> bytes:
    """Every file listed, nothing listed that is not in the package; entries
    only ``other`` (theirs' manifest) has - an embedded object's folder, a
    media type - are taken from it."""
    if data is None:
        data = (b'<?xml version="1.0" encoding="UTF-8"?>\n<manifest:manifest xmlns:manifest='
                b'"urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.2">'
                b'<manifest:file-entry manifest:full-path="/" manifest:media-type="' + mimetype.encode() + b'"/>'
                b"</manifest:manifest>")
    d = parse(data, "manifest")
    root = materialize(d.root)
    entries = [c for c in root.children if c.kind == "el" and c.tag == "manifest:file-entry"]
    listed = {e.attrs.get("manifest:full-path") for e in entries}
    keep = []
    for c in root.children:
        if c.kind == "el" and c.tag == "manifest:file-entry":
            p = c.attrs.get("manifest:full-path", "")
            if p != "/" and not p.endswith("/") and p not in parts:
                continue
        keep.append(c)
    theirs: dict[str, XNode] = {}
    if other:
        try:
            theirs = {e.attrs.get("manifest:full-path", ""): e
                      for e in parse(other, "manifest").root.iter("manifest:file-entry")}
        except Exception:  # noqa: BLE001 - unreadable: guess media types
            theirs = {}
    folders = {posixpath.dirname(n) + "/" for n in parts if "/" in n}
    for path, e in theirs.items():                    # embedded objects' folders theirs added
        if path.endswith("/") and path != "/" and path not in listed and path in folders:
            keep.append(e.copy())
            listed.add(path)
    for n in parts:
        if n not in listed and not n.startswith("META-INF/"):
            e = theirs[n].copy() if n in theirs else XNode(
                "el", "manifest:file-entry", {"manifest:full-path": n, "manifest:media-type": _media_type(n)})
            e.empty = True
            keep.append(e)
    root.children = keep
    return XDoc(d.prolog, root, d.epilog, d.crlf, d.slash, d.encoding).to_bytes()


def _media_type(n: str) -> str:
    ext = posixpath.splitext(n)[1].lower()
    return {".xml": "text/xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
            ".svg": "image/svg+xml", ".rdf": "application/rdf+xml"}.get(ext, "application/octet-stream")


def write_odf(mimetype: str, parts: dict[str, bytes], order: list[str]) -> bytes:
    """ODF rules: 'mimetype' first and stored (not compressed), then the rest."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), mimetype.encode("ascii"), compress_type=zipfile.ZIP_STORED)
        for n in order:
            z.writestr(n, parts[n])
    return buf.getvalue()


# --------------------------------------------------------------------------- plugin

class OdfPlugin(FormatPlugin):
    name = "odf"
    label = "OpenDocument (LibreOffice)"
    extensions = (".odt", ".ods", ".odp", ".ott", ".ots", ".otp")
    capabilities = Capabilities(diff=True, merge=True, textconv=True, visual="document")
    priority = 85

    def detect(self, data: bytes | None, path: str) -> bool:
        if path.lower().endswith(self.extensions):
            return True
        return bool(data) and data[:2] == b"PK" and b"mimetypeapplication/vnd.oasis.opendocument." in data[:200]

    def diff(self, old, new, path="", old_label="old", new_label="new", options=None) -> FileDiff:
        from binarygit.formats.grid import diff_grids
        from binarygit.formats.ooxml.word import diff_sections
        fd = FileDiff(path=path, format="odf", old_label=old_label, new_label=new_label)
        o = OdfPackage(old, old_label) if old is not None else None
        n = OdfPackage(new, new_label) if new is not None else None
        kind = (n or o).kind
        if kind == "ods":
            go, gn = (sheet_grids(o) if o else {}), (sheet_grids(n) if n else {})
            sheets = [diff_grids(fd, name, go.get(name), gn.get(name)) for name in list(gn) + [x for x in go if x not in gn]]
            fd.view = {"kind": "grid", "sheets": sheets, "features": {}}
        else:
            so, sn = (text_sections(o) if o else {}), (text_sections(n) if n else {})
            secs = diff_sections(fd, so, sn, "Paragraph")
            fd.view = {"kind": "document", "mode": "prose", "sections": secs}
        _part_changes(fd, o, n)
        fd.identical = not fd.changes
        return fd

    def merge(self, base, ours, theirs, path="", options=None) -> MergeSession:
        return OdfMergeSession(base, ours, theirs, path, options)

    def textconv(self, data: bytes, path: str = "") -> str:
        od = OdfPackage(data, path or "document")
        out = [f"# {od.kind} document"]
        if od.kind == "ods":
            for name, g in sheet_grids(od).items():
                out.append(f"[{name}]")
                from binarygit.formats.excel.refs import ref as a1
                out += [f"{a1(r, c)} = {v!r}" for (r, c), v in sorted(g.items())]
        else:
            for name, blocks in text_sections(od).items():
                out.append(f"[{name}]")
                out += [f"[{b['tag']}] {b['text']}" for b in blocks]
        return "\n".join(out) + "\n"


def _part_changes(fd: FileDiff, o: OdfPackage | None, n: OdfPackage | None) -> None:
    on = set(o.parts) if o else set()
    nn = set(n.parts) if n else set()
    for p in sorted(on | nn):
        if p in ("mimetype", "content.xml", "META-INF/manifest.xml", "settings.xml") or p in NOISE_PARTS \
                or p.startswith("Configurations2/"):
            continue
        a, b = (o.parts.get(p) if o else None), (n.parts.get(p) if n else None)
        if is_xml_part(p) and a is not None and b is not None:
            try:
                if doc_key(o.doc(p).root) == doc_key(n.doc(p).root):
                    continue              # only save noise (renumbered styles, save-time fields, ids)
            except Exception:  # noqa: BLE001 - unreadable: report as changed
                pass
        if p == "meta.xml" or a == b:
            continue
        if a is None:
            fd.add(Change("part_added", CAT_ADDED, "part", None, p, None, len(b), {}, f"{p} added"))
        elif b is None:
            fd.add(Change("part_removed", CAT_DELETED, "part", None, p, len(a), None, {}, f"{p} removed"))
        else:
            fd.add(Change("part_modified", CAT_FORMAT if p == "styles.xml" else CAT_METADATA, "part", None, p, None, None,
                          {}, f"{'Styles' if p == 'styles.xml' else p} changed"))
