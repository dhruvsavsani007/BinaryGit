"""PowerPoint (.pptx) plugin: slide / shape level diff and three-way merge.

Slides are identified by their ``sldId`` (stable across saves) - not by part
name, because PowerPoint renames ``slideN.xml`` by position on every save.
Merging works slide by slide and, for a slide changed on both branches,
shape by shape (shapes are identified by their id) and paragraph by
paragraph inside a text box.  Slides added on both branches are both kept,
with fresh ids when they collide.
"""

from __future__ import annotations

import re

from binarygit.core.model import (CAT_ADDED, CAT_DELETED, CAT_FORMAT, CAT_MODIFIED, CAT_STRUCTURE, Change, FileDiff,
                                  MergeNote, MergeSession)
from binarygit.core.opc import Package
from binarygit.core.plugin import Capabilities, FormatPlugin
from binarygit.core.xmltree import XNode, parse
from binarygit.formats import docview
from binarygit.formats.ooxml.common import CoreProfile, OoxmlMergeSession, auto_ours
from binarygit.formats.ooxml.opcmerge import REL_NS, OpcMerger, fresh_name
from binarygit.formats.ooxml.word import _clip, part_changes
from binarygit.formats.treemerge import Profile, TreeMerger

SHAPES = {"p:sp", "p:pic", "p:graphicFrame", "p:grpSp", "p:cxnSp", "p:contentPart"}
KINDS = {"p:sp": "shape", "p:pic": "picture", "p:graphicFrame": "graphic frame", "p:grpSp": "group",
         "p:cxnSp": "connector", "a:p": "paragraph", "p:sldId": "slide", "a:tr": "table row", "a:tc": "table cell",
         "p:notes": "notes", "p:transition": "transition", "p:timing": "animation"}
# references to a shape id (p:cNvPr/@id) inside a slide
SHAPE_REFS = {"p:spTgt": "spid", "p:bldP": "spid", "p:bldGraphic": "spid", "p:bldDgm": "spid",
              "p:bldOleChart": "spid", "a:stCxn": "id", "a:endCxn": "id"}
ATOMIC = {"a:p", "a:xfrm", "p:spPr", "a:bodyPr", "p:transition", "p:timing", "a:tcPr"}


def shape_cnv(n: XNode) -> XNode | None:
    nv = next((c for c in n.elements() if c.tag.startswith("p:nv")), None)
    return nv.find("p:cNvPr") if nv is not None else None


def para_text(p: XNode) -> str:
    out = []
    for c in p.iter():
        if c.tag == "a:t":
            out.append(c.text)
        elif c.tag == "a:br":
            out.append("\n")
    return "".join(out)


def shape_paragraphs(n: XNode) -> list[str]:
    if n.tag == "p:graphicFrame":
        rows = []
        for tr in n.iter("a:tr"):
            rows.append(" | ".join(" ".join(para_text(p) for p in tc.iter("a:p")) for tc in tr.findall("a:tc")))
        return rows
    return [para_text(p) for p in n.iter("a:p")]


class PptProfile(Profile):
    def ignore_attr(self, name: str) -> bool:
        return name in ("dirty", "err", "smtClean", "smtId")

    def ident(self, n: XNode) -> str | None:
        if n.tag in SHAPES:
            c = shape_cnv(n)
            return f"shape={c.attrs.get('id')}" if c is not None else None
        if n.tag in ("p:sldId", "p:sldMasterId", "p:sldLayoutId", "p:notesMasterId", "p:handoutMasterId", "p:cmAuthor"):
            v = n.attrs.get("id")
            return f"id={v}" if v is not None else None
        if n.tag in ("p:cm",):
            return f"idx={n.attrs.get('idx')}"
        return None

    def atomic(self, n: XNode) -> bool:
        return n.tag in ATOMIC

    def sim_text(self, n: XNode) -> str | None:
        if n.tag == "a:p":
            return para_text(n)
        if n.tag in SHAPES:
            return "\n".join(shape_paragraphs(n))
        return None

    def kind_of(self, n: XNode) -> str:
        return KINDS.get(n.tag, "element")

    def label(self, n: XNode) -> str:
        return n.tag if n.kind == "el" else f"{n.kind}()"

    def where(self, n: XNode, path: str) -> str:
        if n.tag in SHAPES:
            c = shape_cnv(n)
            return f"{KINDS[n.tag]} “{c.attrs.get('name', '') if c is not None else ''}”"
        if n.tag == "a:p":
            return f"paragraph “{_clip(para_text(n), 40)}”"
        return path

    def describe(self, n: XNode | None):
        if n is None:
            return None
        if n.tag == "a:p":
            return para_text(n)
        if n.tag in SHAPES:
            c = shape_cnv(n)
            name = c.attrs.get("name", "") if c is not None else ""
            return f"[{name}] " + "\n".join(shape_paragraphs(n))
        return super().describe(n)

    def renumber_ok(self, n: XNode) -> bool:
        return n.tag in SHAPES

    def make_write_hook(self, root: XNode | None = None, is_theirs=None):
        """Shapes added on both branches may share an id (p:cNvPr/@id).  The
        copy that came from theirs gets a new id, and so do theirs' references
        to it: animation targets, build steps and connector ends."""
        if root is None:
            return None
        theirs = is_theirs or (lambda _n: False)
        shapes = [n for n in root.iter("p:cNvPr")]
        seen = {n.attrs.get("id", "") for n in shapes if not theirs(n)}
        top = max((int(v) for v in (n.attrs.get("id", "") for n in shapes) if v.isdigit()), default=0)
        new_id: dict[int, str] = {}
        moved: dict[str, str] = {}
        for n in shapes:
            if not theirs(n):
                continue
            v = n.attrs.get("id", "")
            if v in seen:
                top += 1
                new_id[id(n)] = moved[v] = str(top)
            seen.add(new_id.get(id(n), v))
        if not new_id:
            return None

        def hook(node: XNode, attrs: dict) -> dict:
            if node.tag == "p:cNvPr" and id(node) in new_id:
                return {**attrs, "id": new_id[id(node)]}
            ref = SHAPE_REFS.get(node.tag)
            if ref and theirs(node) and attrs.get(ref) in moved:
                return {**attrs, ref: moved[attrs[ref]]}
            return attrs
        return hook

    def merge_atomic(self, b: XNode, o: XNode, t: XNode) -> XNode | None:
        if o.tag != "a:p":
            return None
        from binarygit.formats.ooxml.runmerge import DRAWINGML, merge_paragraph
        return merge_paragraph(b, o, t, DRAWINGML, merge_node=self.merge_nested)

    def manual_node(self, ours: XNode, value: str) -> XNode | None:
        if ours.tag != "a:p":
            return None
        p = XNode("el", "a:p", dict(ours.attrs))
        ppr = ours.find("a:pPr")
        if ppr is not None:
            p.children.append(ppr.copy())
        first = next((r for r in ours.iter("a:r")), None)
        for i, line in enumerate(value.split("\n")):
            if i:
                br = XNode("el", "a:br")
                br.empty = True
                p.children.append(br)
            r = XNode("el", "a:r")
            rpr = first.find("a:rPr") if first is not None else None
            if rpr is not None:
                r.children.append(rpr.copy())
            r.children.append(XNode("el", "a:t", text=line))
            p.children.append(r)
        end = ours.find("a:endParaRPr")
        if end is not None:
            p.children.append(end.copy())
        return p


def profile_for(name: str) -> Profile | None:
    if name == "docProps/core.xml":
        return CoreProfile()
    if name.startswith("ppt/"):
        return PptProfile()
    return Profile()


def part_label(name: str) -> str:
    m = re.fullmatch(r"ppt/slides/slide(\d+)\.xml", name)
    if m:
        return f"Slide part {m.group(1)}"
    m = re.fullmatch(r"ppt/notesSlides/notesSlide(\d+)\.xml", name)
    if m:
        return f"Notes part {m.group(1)}"
    return {"ppt/presentation.xml": "Presentation (slide list)", "docProps/core.xml": "Document properties"}.get(name, name)


# ---------------------------------------------------------------------------
# slide identity

def _rid_attr(el: XNode, prefixes: set[str]) -> str | None:
    for k, v in el.attrs.items():
        if ":" in k and k.split(":", 1)[0] in prefixes and k.endswith(":id"):
            return v
    return None


def slide_list(pkg: Package) -> list[tuple[str, str]]:
    """[(sldId id, slide part name)] in presentation order."""
    pres = pkg.main_part()
    root = parse(pkg.get(pres), pres).root
    prefixes = {k[6:] for k, v in root.attrs.items() if k.startswith("xmlns:") and v == REL_NS}
    rels = {r.id: r for r in pkg.rels(pres)}
    lst = root.find("p:sldIdLst")
    out = []
    for el in (lst.findall("p:sldId") if lst is not None else []):
        rid = _rid_attr(el, prefixes)
        r = rels.get(rid or "")
        if r is None:
            continue
        part = Package.resolve(pres, r.target)
        out.append((el.attrs.get("id", ""), pkg.actual_name(part) or part))
    return out


def notes_of(pkg: Package, slide: str) -> str | None:
    for r in pkg.rels(slide):
        if r.short_type == "notesSlide" and r.mode != "External":
            t = Package.resolve(slide, r.target)
            return pkg.actual_name(t) or t
    return None


def alias_slides(pb: Package | None, po: Package, pt: Package) -> tuple[dict, dict]:
    ours = slide_list(po)
    base_ids = {sid for sid, _ in slide_list(pb)} if pb else set()
    canon = {sid: part for sid, part in ours}
    canon_notes = {sid: notes_of(po, part) for sid, part in ours}
    taken = {n.lower() for n in po.parts}
    # both branches added a slide and PowerPoint gave both the same id: renumber theirs
    theirs = slide_list(pt)
    all_ids = [int(s) for s, _ in ours + theirs if s.isdigit()] + [int(s) for s in base_ids if s.isdigit()]
    renum: dict[str, str] = {}
    for sid, part in theirs:
        if sid in canon and sid not in base_ids and pt.get(part) != po.get(canon[sid]):
            new = str(max(all_ids + [255]) + 1)
            all_ids.append(int(new))
            renum[sid] = new
    if renum:
        pres = pt.main_part()
        doc = parse(pt.get(pres), pres)
        lst = doc.root.find("p:sldIdLst")
        for el in (lst.findall("p:sldId") if lst is not None else []):
            if el.attrs.get("id") in renum:
                el.attrs["id"] = renum[el.attrs["id"]]
        pt.parts[pt.actual_name(pres)] = doc.to_bytes()

    def build(pkg: Package) -> dict[str, str]:
        alias: dict[str, str] = {}
        for sid, part in slide_list(pkg):
            if sid not in canon:
                canon[sid] = fresh_name("ppt/slides/slide1.xml", taken)
                taken.add(canon[sid].lower())
            alias[part] = canon[sid]
            np = notes_of(pkg, part)
            if np:
                if not canon_notes.get(sid):
                    canon_notes[sid] = fresh_name("ppt/notesSlides/notesSlide1.xml", taken)
                    taken.add(canon_notes[sid].lower())
                alias[np] = canon_notes[sid]
        return alias
    return (build(pb) if pb else {}), build(pt)


# ---------------------------------------------------------------------------
# reading

class PptxContent:
    def __init__(self, data: bytes, name: str = "presentation"):
        self.pkg = Package.from_bytes(data, name)
        self.slides: list[dict] = []
        tm = TreeMerger(PptProfile(), [], [])
        for i, (sid, part) in enumerate(slide_list(self.pkg)):
            root = parse(self.pkg.get(part), part).root
            shapes = []
            tree = root.find("p:cSld")
            sp_tree = tree.find("p:spTree") if tree is not None else None

            def walk(n: XNode, shapes: list = shapes):
                for c in n.elements():
                    if c.tag in SHAPES:
                        cnv = shape_cnv(c)
                        xfrm = next((x for x in c.iter("a:xfrm")), None) or next((x for x in c.iter("p:xfrm")), None)
                        shapes.append({"id": cnv.attrs.get("id") if cnv is not None else None,
                                       "name": cnv.attrs.get("name", "") if cnv is not None else "",
                                       "kind": KINDS.get(c.tag, c.tag), "paras": shape_paragraphs(c),
                                       "geom": tm.canon(xfrm) if xfrm is not None else None,
                                       "canon": tm.canon(c)})
                        if c.tag == "p:grpSp":
                            walk(c, shapes)
            if sp_tree is not None:
                walk(sp_tree)
            notes = []
            np = notes_of(self.pkg, part)
            if np and self.pkg.get(np):
                nroot = parse(self.pkg.get(np), np).root
                for sp in nroot.iter("p:sp"):
                    ph = next((x for x in sp.iter("p:ph")), None)
                    if ph is not None and ph.attrs.get("type") == "body":
                        notes += [para_text(p) for p in sp.iter("a:p")]
            title = next((s["paras"][0] for s in shapes if s["paras"] and s["paras"][0] and "title" in s["name"].lower()),
                         next((p for s in shapes for p in s["paras"] if p.strip()), ""))
            self.slides.append({"sid": sid, "part": part, "index": i + 1, "title": title, "shapes": shapes,
                                "notes": [n for n in notes if n.strip()], "canon": tm.canon(root)})

    def text(self) -> str:
        out = []
        for s in self.slides:
            out.append(f"== Slide {s['index']}: {s['title']} ==")
            for sh in s["shapes"]:
                for p in sh["paras"]:
                    if p.strip():
                        out.append(f"[{sh['name']}] {p}")
                if not any(p.strip() for p in sh["paras"]):
                    out.append(f"[{sh['name']}] ({sh['kind']})")
            for n in s["notes"]:
                out.append(f"[notes] {n}")
        return "\n".join(out) + "\n"


def _slide_rows(s: dict | None) -> tuple[list[str], list[str], list]:
    texts, tags, keys = [], [], []
    if s is None:
        return texts, tags, keys
    for sh in s["shapes"]:
        paras = [p for p in sh["paras"] if p.strip()] or [f"({sh['kind']})"]
        for p in paras:
            texts.append(p)
            tags.append(sh["name"])
            keys.append((sh["id"], p))
    for n in s["notes"]:
        texts.append(n)
        tags.append("notes")
        keys.append(("notes", n))
    return texts, tags, keys


def diff_slides(fd: FileDiff, old: PptxContent | None, new: PptxContent | None) -> list[dict]:
    os_ = {s["sid"]: s for s in (old.slides if old else [])}
    ns_ = {s["sid"]: s for s in (new.slides if new else [])}
    order = [s["sid"] for s in (new.slides if new else [])] + [sid for sid in os_ if sid not in ns_]
    # moved slides: relative order of common slides changed
    common_o = [s for s in os_ if s in ns_]
    common_n = [s for s in ns_ if s in os_]
    moved = set()
    if common_o != common_n:
        from difflib import SequenceMatcher
        sm = SequenceMatcher(None, common_o, common_n, autojunk=False)
        stay = {common_o[i] for blk in sm.get_matching_blocks() for i in range(blk.a, blk.a + blk.size)}
        moved = {s for s in common_o if s not in stay}
    sections = []
    for sid in order:
        o, n = os_.get(sid), ns_.get(sid)
        name = f"Slide {n['index']}" if n else f"Slide {o['index']} (removed)"
        title = (n or o)["title"]
        first = len(fd.changes)
        if o is None:
            fd.add(Change("slide_added", CAT_ADDED, "slide", name, None, None, title, {"section": name}, f"{name} added: {_clip(title, 50)}"))
        elif n is None:
            fd.add(Change("slide_removed", CAT_DELETED, "slide", name, None, title, None, {"section": name}, f"{name} removed: {_clip(title, 50)}"))
        elif sid in moved:
            fd.add(Change("slide_moved", CAT_STRUCTURE, "slide", name, None, o["index"], n["index"], {"section": name},
                          f"Slide moved from position {o['index']} to {n['index']}"))
        ot, otag, okeys = _slide_rows(o)
        nt, ntag, nkeys = _slide_rows(n)
        full, _, _ = docview.aligned_rows(ot, nt, otag, ntag, okeys, nkeys, collapse_rows=False,
                                          groups_old=[k[0] for k in okeys], groups_new=[k[0] for k in nkeys])
        if o and n:
            for k, row in enumerate(full):
                tag = row.get("tag", "")
                if row["s"] == "added":
                    fd.add(Change("text_added", CAT_ADDED, "shape", name, tag, None, row["n"], {"row_full": k}, f"{name} [{tag}]: added “{_clip(row['n'], 50)}”"))
                elif row["s"] == "deleted":
                    fd.add(Change("text_removed", CAT_DELETED, "shape", name, tag, row["o"], None, {"row_full": k}, f"{name} [{tag}]: removed “{_clip(row['o'], 50)}”"))
                elif row["s"] == "modified":
                    fd.add(Change("text_changed", CAT_MODIFIED, "shape", name, tag, row["o"], row["n"], {"row_full": k},
                                  f"{name} [{tag}]: “{_clip(row['o'], 35)}” → “{_clip(row['n'], 35)}”"))
            osh = {s["id"]: s for s in o["shapes"]}
            for sh in n["shapes"]:
                prev = osh.get(sh["id"])
                if prev is None:
                    if not any(p.strip() for p in sh["paras"]):
                        fd.add(Change("shape_added", CAT_ADDED, "shape", name, sh["name"], None, sh["kind"], {}, f"{name}: {sh['kind']} “{sh['name']}” added"))
                    continue
                if prev["geom"] != sh["geom"]:
                    fd.add(Change("shape_moved", CAT_FORMAT, "shape", name, sh["name"], None, None, {}, f"{name}: “{sh['name']}” moved or resized"))
                elif prev["paras"] == sh["paras"] and prev["canon"] != sh["canon"]:
                    fd.add(Change("shape_format", CAT_FORMAT, "shape", name, sh["name"], None, None, {}, f"{name}: formatting of “{sh['name']}” changed"))
            nids = {s["id"] for s in n["shapes"]}
            for sh in o["shapes"]:
                if sh["id"] not in nids and not any(p.strip() for p in sh["paras"]):
                    fd.add(Change("shape_removed", CAT_DELETED, "shape", name, sh["name"], sh["kind"], None, {}, f"{name}: {sh['kind']} “{sh['name']}” removed"))
            if len(fd.changes) == first and o["canon"] != n["canon"]:
                fd.add(Change("slide_format", CAT_FORMAT, "slide", name, None, None, None, {}, f"{name}: layout or formatting changed"))
        rows, omap, nmap = docview.collapse(full)
        back = {}
        for idx, r in enumerate(full):
            back[idx] = nmap.get(r["nl"] - 1) if r["nl"] is not None else omap.get((r["ol"] or 1) - 1)
        for ch in fd.changes[first:]:
            k = ch.detail.pop("row_full", None)
            if k is not None:
                ch.detail["row"] = back.get(k)
            ch.detail["section"] = name
        status = "added" if o is None else "deleted" if n is None else ("modified" if len(fd.changes) > first else "unchanged")
        sections.append(docview.section(name, status, rows, len(fd.changes) - first, title=title))
    return sections


SLIDE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide"


def listed_slides(v) -> list[str]:
    """Canonical names of the slides a version lists (its visible slides)."""
    try:
        return [v.alias.get(p, p) for _, p in slide_list(v.pkg)]
    except Exception:  # noqa: BLE001
        return []


def slide_presence(m: OpcMerger) -> None:
    """A slide exists when the presentation lists it (python-pptx and some
    tools leave unlisted slide parts behind).  Three-way merge that presence."""
    from binarygit.core.model import CHOICE_OURS, CHOICE_THEIRS, Conflict
    for c in m.conflicts:                 # part-level conflicts about slides are slide conflicts
        if c.category == "part" and str(c.ref).startswith("slide "):
            c.category = "slide"
    lb, lo, lt = (set(listed_slides(v)) for v in (m.B, m.O, m.T))
    for name in sorted(lb | lo | lt):
        if name in lo and name in lt:
            continue
        plan = m.plans.get(name)
        if plan is None or name not in lb:
            continue                     # added on one side: part plan already right
        if name not in lo and name not in lt:
            plan.decision = "deleted"
            continue
        remover, keeper = ("ours", m.T) if name not in lo else ("theirs", m.O)
        if name not in (m.O.parts if remover == "ours" else m.T.parts):
            continue                     # the part itself was deleted: the part-level plan handles it
        if m._same(keeper, m.B, name):
            plan.decision = "deleted"
            m.notes.append(MergeNote(remover, f"{m.describe_part(name, m)}: removed ({remover})", name, None))
            continue
        keep_side = "theirs" if remover == "ours" else "ours"
        label = m.describe_part(name, m)
        plan.decision = "deleted" if remover == "ours" else plan.decision
        c = Conflict(category="slide", sheet=None, ref=label,
                     description=f"{label} was removed on {remover} but edited on {keep_side}",
                     base="(slide)", ours="(removed)" if remover == "ours" else "(edited)",
                     theirs="(removed)" if remover == "theirs" else "(edited)", options=[CHOICE_OURS, CHOICE_THEIRS])
        kept_decision = plan.decision if remover == "theirs" else ("theirs" if plan.decision == "deleted" else plan.decision)

        def apply(ch, _mv, plan=plan, remover=remover, kept=kept_decision):
            plan.decision = "deleted" if ch == remover else kept
        c.apply = apply
        m.conflicts.append(c)


def fix_slide_list(m: OpcMerger, out: dict[str, bytes], out_rels: dict[str, dict]) -> None:
    """Keep presentation.xml's slide list in step with the slide parts written:
    a slide kept by a conflict decision is listed again (at its old position),
    entries whose slide was removed are dropped."""
    pres = m.O.pkg.main_part()
    if pres not in out:
        return
    doc = parse(out[pres], pres)
    root = doc.root
    lst = root.find("p:sldIdLst")
    if lst is None:
        return
    rels = out_rels.setdefault(pres, {})
    prefixes = {k[6:] for k, v in root.attrs.items() if k.startswith("xmlns:") and v == REL_NS}
    rprefix = next(iter(prefixes), "r")
    slide_parts = {n for n in out if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)}
    entries = lst.findall("p:sldId")
    keep = []
    listed = set()
    changed = False
    for el in entries:
        rid = _rid_attr(el, prefixes)
        rel = rels.get(rid or "")
        if rel is None or rel[2] == "External" or rel[1] not in out:
            changed = True
            continue
        keep.append(el)
        listed.add(rel[1])
    # only slides some version lists (kept by a decision) are listed again - never stray parts
    anywhere = set(listed_slides(m.B)) | set(listed_slides(m.O)) | set(listed_slides(m.T))
    missing = sorted((slide_parts - listed) & anywhere)
    if missing:
        # where did these slides sit (base / theirs order, canonical names)?
        orders = []
        for v in (m.B, m.T, m.O):
            try:
                orders.append([(sid, v.alias.get(p, p)) for sid, p in slide_list(v.pkg)])
            except Exception:  # noqa: BLE001
                continue
        for part in missing:
            sid, prev = None, None
            for order in orders:
                names = [p for _, p in order]
                if part in names:
                    i = names.index(part)
                    sid = order[i][0]
                    prev = next((p for p in reversed(names[:i]) if p in listed), None)
                    break
            used = {e.attrs.get("id") for e in keep}
            if sid is None or sid in used:
                sid = str(max([int(x) for x in used if x and x.isdigit()] + [255]) + 1)
            nums = [int(k[3:]) for k in rels if k.startswith("rId") and k[3:].isdigit()]
            rid = f"rId{max(nums, default=0) + 1}"
            rels[rid] = (SLIDE_REL, part, "Internal")
            el = XNode("el", "p:sldId", {"id": sid, f"{rprefix}:id": rid})
            el.empty = True
            pos = 0
            if prev is not None:
                for i, e in enumerate(keep):
                    r = rels.get(_rid_attr(e, prefixes) or "")
                    if r and r[1] == prev:
                        pos = i + 1
            keep.insert(pos, el)
            listed.add(part)
            changed = True
    if changed:
        lst.slots = None
        lst.children = keep
        for e in keep:
            e.tail = ""
        out[pres] = doc.to_bytes()


class PowerPointMergeSession(OoxmlMergeSession):
    format = "powerpoint"
    lo_suffix = ".pptx"

    def make_merger(self, base, ours, theirs, path) -> OpcMerger:
        return OpcMerger(base, ours, theirs, path, profile_for=profile_for, auto_ours=auto_ours,
                         alias_fn=alias_slides, describe_part=self._label, post_build=fix_slide_list,
                         post_plan=slide_presence,
                         conflicts=self.conflicts,
                         notes=self.notes, warnings=self.warnings)

    def _label(self, name: str, merger: OpcMerger | None = None) -> str:
        if merger is not None and name.startswith(("ppt/slides/", "ppt/notesSlides/")):
            data = merger.O.parts.get(name) or merger.T.parts.get(name) or merger.B.parts.get(name)
            if data and name.startswith("ppt/slides/"):
                try:
                    root = parse(data, name).root
                    texts = [para_text(p) for sp in root.iter("p:sp") for p in sp.iter("a:p")]
                    title = next((t for t in texts if t.strip()), "")
                    return f"slide “{_clip(title, 40)}”"
                except Exception:  # noqa: BLE001
                    pass
            if name.startswith("ppt/notesSlides/"):
                return "speaker notes " + name.rsplit("Slide", 1)[-1].replace(".xml", "")
        return part_label(name)

    def extra_checks(self, data, rep) -> None:
        try:
            c = PptxContent(data, self.path)
            ids = [s["sid"] for s in c.slides]
            if len(ids) != len(set(ids)):
                rep.errors.append("Duplicate slide ids in the merged presentation")
            rep.checks.append(f"{len(c.slides)} slides readable")
        except Exception as exc:  # noqa: BLE001
            rep.errors.append(f"Merged presentation cannot be read: {exc}")


class PowerPointPlugin(FormatPlugin):
    name = "powerpoint"
    label = "PowerPoint presentation"
    extensions = (".pptx", ".pptm", ".potx", ".ppsx")
    capabilities = Capabilities(diff=True, merge=True, textconv=True, visual="document")
    priority = 60

    def diff(self, old, new, path="", old_label="old", new_label="new", options=None) -> FileDiff:
        fd = FileDiff(path=path, format="powerpoint", old_label=old_label, new_label=new_label)
        co = PptxContent(old, old_label) if old is not None else None
        cn = PptxContent(new, new_label) if new is not None else None
        sections = diff_slides(fd, co, cn)
        skip = set()
        for c in (co, cn):
            if c:
                skip |= {s["part"] for s in c.slides} | {notes_of(c.pkg, s["part"]) for s in c.slides}
                skip.add(c.pkg.main_part())
        part_changes(fd, co.pkg if co else None, cn.pkg if cn else None,
                     {x for x in skip if x} | {"docProps/core.xml"} | {n for c in (co, cn) if c for n in c.pkg.parts if n.startswith(("ppt/slides/", "ppt/notesSlides/"))})
        fd.identical = not fd.changes
        fd.view = {"kind": "document", "mode": "slides", "sections": sections}
        return fd

    def merge(self, base, ours, theirs, path="", options=None) -> MergeSession:
        return PowerPointMergeSession(base, ours, theirs, path, options)

    def textconv(self, data: bytes, path: str = "") -> str:
        return PptxContent(data, path).text()
