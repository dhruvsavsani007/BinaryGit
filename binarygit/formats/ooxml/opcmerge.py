"""Three-way merge of Open XML packages (Word, PowerPoint) part by part.

* Parts are compared under *canonical names*: a format can alias parts whose
  names are not stable between saves (PowerPoint renames ``slideN.xml`` by
  position; media files are matched by content).
* A part changed on one side only is taken from that side, together with its
  relationships.  A part changed on both sides is merged as an XML tree (see
  :mod:`binarygit.formats.treemerge`) when the format supplies a profile,
  otherwise it becomes a conflict.
* Content that comes from theirs (or base) keeps working in the merged part:
  its relationship ids are renumbered against the output relationships while
  writing, adding relationships (and parts) as needed.
* ``[Content_Types].xml`` is kept in sync with the parts that are written.
"""

from __future__ import annotations

import hashlib
import posixpath
import re
from dataclasses import dataclass, field
from typing import Callable

from binarygit.core.errors import CorruptFileError, MergeError
from binarygit.core.model import (CHOICE_OURS, CHOICE_THEIRS, Conflict, MergeNote, ValidationReport)
from binarygit.core.opc import CT_PART, Package, Rel, build_rels, part_ext
from binarygit.core.xmltree import XDoc, XNode, parse
from binarygit.formats.treemerge import Profile, TreeMerger

REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_CT = "http://schemas.openxmlformats.org/package/2006/content-types"
XML_EXTS = {"xml", "rels", "vml"}
DEPENDENT_TYPES = {"notesSlide"}      # relationship types whose target lives and dies with its source

NRel = tuple  # (type, target (canonical part name or external URI), mode)


def is_xml_part(name: str, ct: str | None) -> bool:
    return part_ext(name) in XML_EXTS or bool(ct and (ct.endswith("+xml") or ct.endswith("/xml")))


@dataclass
class Version:
    label: str
    pkg: Package
    alias: dict[str, str]                       # original name -> canonical
    parts: dict[str, bytes] = field(default_factory=dict)      # canonical -> bytes
    orig: dict[str, str] = field(default_factory=dict)         # canonical -> original
    rels: dict[str, dict[str, NRel]] = field(default_factory=dict)  # canonical source ('' = package) -> rid -> rel

    def ct(self, canonical: str) -> str | None:
        return self.pkg.content_type(self.orig.get(canonical, canonical))


def content_names(pkg: Package) -> list[str]:
    return [n for n in pkg.order if n != CT_PART and not n.endswith(".rels")]


def load_version(label: str, pkg: Package, alias: dict[str, str]) -> Version:
    v = Version(label, pkg, alias)
    for n in content_names(pkg):
        c = alias.get(n, n)
        v.parts[c] = pkg.parts[n]
        v.orig[c] = n
    for src in [""] + content_names(pkg):
        try:
            rels = pkg.rels(src)
        except CorruptFileError:
            continue
        if not rels:
            continue
        d: dict[str, NRel] = {}
        for r in rels:
            if r.mode == "External":
                d[r.id] = (r.type, r.target, "External")
            else:
                try:
                    tgt = Package.resolve(src, r.target)
                except Exception:  # noqa: BLE001
                    continue
                real = pkg.actual_name(tgt) or tgt
                d[r.id] = (r.type, alias.get(real, real), "Internal")
        v.rels[alias.get(src, src)] = d
    return v


def media_alias(ours: Package, other: Package, preset: dict[str, str], base: Package | None = None) -> dict[str, str]:
    """Match binary parts (images, embeddings) by content so renumbered media
    files are recognised; extends ``preset``."""
    alias = dict(preset)
    used = set(alias.values())
    by_hash: dict[str, str] = {}
    for n in content_names(ours):
        if part_ext(n) not in XML_EXTS:
            by_hash.setdefault(hashlib.sha1(ours.parts[n]).hexdigest(), n)
    ours_names = {n.lower() for n in ours.parts}
    for n in content_names(other):
        if n in alias or part_ext(n) in XML_EXTS:
            continue
        data = other.parts[n]
        if ours.get(n) == data:
            continue
        m = by_hash.get(hashlib.sha1(data).hexdigest())
        if m and m not in used and other.get(m) is None:
            alias[n] = m
            used.add(m)
            continue
        if n.lower() in ours_names and base is not None:
            # same name, different content: a modification of the same file if the
            # name existed in the common ancestor - otherwise both added a file
            if base.get(n) is None:
                alias[n] = fresh_name(n, ours_names | {x.lower() for x in other.parts} | {a.lower() for a in alias.values()})
                used.add(alias[n])
    return alias


def fresh_name(name: str, taken: set[str]) -> str:
    d, b = posixpath.split(name)
    stem, dot, ext = b.rpartition(".")
    if not dot:
        stem, ext = b, ""
    m = re.match(r"(.*?)(\d+)$", stem)
    root, num = (m.group(1), int(m.group(2))) if m else (stem, 1)
    while True:
        num += 1
        cand = posixpath.join(d, f"{root}{num}{'.' + ext if ext else ''}")
        if cand.lower() not in taken:
            return cand


@dataclass
class PartPlan:
    name: str
    decision: str                      # ours | theirs | merged | deleted
    tm: TreeMerger | None = None
    doc_o: XDoc | None = None
    origin_t: set[int] = field(default_factory=set)
    origin_b: set[int] = field(default_factory=set)
    rel_prefix_t: set[str] = field(default_factory=set)
    rel_prefix_b: set[str] = field(default_factory=set)
    rel_prefix_o: set[str] = field(default_factory=set)


class OpcMerger:
    def __init__(self, base: bytes | None, ours: bytes, theirs: bytes, path: str, *,
                 profile_for: Callable[[str], Profile | None],
                 auto_ours: Callable[[str], bool] = lambda n: False,
                 alias_fn: Callable[[Package | None, Package, Package], tuple[dict, dict]] | None = None,
                 describe_part: Callable[..., str] = lambda n, m=None: n,
                 post_build: Callable[["OpcMerger", dict, dict], None] | None = None,
                 post_plan: Callable[["OpcMerger"], None] | None = None,
                 conflicts: list[Conflict], notes: list[MergeNote], warnings: list[str]):
        self.path = path
        self.conflicts, self.notes, self.warnings = conflicts, notes, warnings
        self.describe_part = describe_part
        self.post_build = post_build
        pb = Package.from_bytes(base, "base") if base else None
        po = Package.from_bytes(ours, "ours")
        pt = Package.from_bytes(theirs, "theirs")
        ab, at = alias_fn(pb, po, pt) if alias_fn else ({}, {})
        at = media_alias(po, pt, at, pb)
        if pb is not None:
            ab = media_alias(po, pb, ab, None)
        self.B = load_version("base", pb, ab) if pb else Version("base", Package({CT_PART: b""}), {})
        self.O = load_version("ours", po, {})
        self.T = load_version("theirs", pt, at)
        self.plans: dict[str, PartPlan] = {}
        names = list(self.O.parts) + [n for n in self.T.parts if n not in self.O.parts]
        names += [n for n in self.B.parts if n not in self.O.parts and n not in self.T.parts]
        self.order = names
        for n in names:
            self._plan(n, profile_for, auto_ours)
        if post_plan is not None:
            post_plan(self)

    # ---- planning --------------------------------------------------------
    def _same(self, a: Version, b: Version, n: str) -> bool:
        return a.parts.get(n) == b.parts.get(n) and a.rels.get(n, {}) == b.rels.get(n, {})

    def _plan(self, n: str, profile_for, auto_ours) -> None:
        vb, vo, vt = self.B, self.O, self.T
        b, o, t = vb.parts.get(n), vo.parts.get(n), vt.parts.get(n)
        label = self.describe_part(n, self)
        if o is None and t is None:
            self.plans[n] = PartPlan(n, "deleted")
            return
        if b is None:
            if t is None:
                self.plans[n] = PartPlan(n, "ours")
            elif o is None:
                self.plans[n] = PartPlan(n, "theirs")
                self.notes.append(MergeNote("theirs", f"{label}: added (theirs)", n, None))
            elif self._same(vo, vt, n):
                self.plans[n] = PartPlan(n, "ours")
            else:
                self._both_changed(n, None, profile_for, auto_ours, label)
            return
        if o is None:
            if self._same(vt, vb, n):
                self.plans[n] = PartPlan(n, "deleted")
            else:
                self._presence_conflict(n, label, deleted_by="ours")
            return
        if t is None:
            if self._same(vo, vb, n):
                self.plans[n] = PartPlan(n, "deleted")
                self.notes.append(MergeNote("theirs", f"{label}: removed (theirs)", n, None))
            else:
                self._presence_conflict(n, label, deleted_by="theirs")
            return
        if self._same(vt, vb, n) or self._same(vo, vt, n):
            self.plans[n] = PartPlan(n, "ours")
        elif self._same(vo, vb, n):
            self.plans[n] = PartPlan(n, "theirs")
            self.notes.append(MergeNote("theirs", f"{label}: took theirs' version", n, None))
        else:
            self._both_changed(n, b, profile_for, auto_ours, label)

    def _both_changed(self, n: str, b: bytes | None, profile_for, auto_ours, label: str) -> None:
        if auto_ours(n):
            self.plans[n] = PartPlan(n, "ours")
            self.notes.append(MergeNote("ours", f"{label}: changed on both branches; kept ours (it only records the save)", n, None))
            return
        prof = profile_for(n) if is_xml_part(n, self.O.ct(n)) else None
        if prof is not None:
            try:
                plan = PartPlan(n, "merged")
                doc_o = parse(self.O.parts[n], n)
                doc_t = parse(self.T.parts[n], n)
                doc_b = parse(b, n) if b is not None else None
                plan.doc_o = doc_o
                plan.tm = TreeMerger(prof, self.conflicts, self.notes, part=label)
                plan.tm.merge(doc_b.root if doc_b else None, doc_o.root, doc_t.root)
                plan.origin_t = {id(x) for x in _walk(doc_t.root)}
                plan.origin_b = {id(x) for x in _walk(doc_b.root)} if doc_b else set()
                plan.rel_prefix_o = _rel_prefixes(doc_o.root)
                plan.rel_prefix_t = _rel_prefixes(doc_t.root)
                plan.rel_prefix_b = _rel_prefixes(doc_b.root) if doc_b else set()
                plan._keep = (doc_t, doc_b)   # keep origin trees alive (ids stay unique)
                self.plans[n] = plan
                return
            except CorruptFileError as exc:
                self.warnings.append(f"{label}: cannot merge as XML ({exc}); choose one version")
        plan = PartPlan(n, "ours")
        self.plans[n] = plan
        c = Conflict(category="part", sheet=None, ref=label,
                     description=f"{label} changed differently on both branches",
                     base=_part_info(b), ours=_part_info(self.O.parts[n]), theirs=_part_info(self.T.parts[n]),
                     options=[CHOICE_OURS, CHOICE_THEIRS])
        c.apply = lambda ch, _mv, plan=plan: setattr(plan, "decision", ch)
        self.conflicts.append(c)

    def _presence_conflict(self, n: str, label: str, deleted_by: str) -> None:
        keep = "theirs" if deleted_by == "ours" else "ours"
        plan = PartPlan(n, "deleted" if deleted_by == "ours" else "ours")
        self.plans[n] = plan
        c = Conflict(category="part", sheet=None, ref=label,
                     description=f"{label} was removed on {deleted_by} but changed on {keep}",
                     base=_part_info(self.B.parts.get(n)),
                     ours="(removed)" if deleted_by == "ours" else _part_info(self.O.parts.get(n)),
                     theirs="(removed)" if deleted_by == "theirs" else _part_info(self.T.parts.get(n)),
                     options=[CHOICE_OURS, CHOICE_THEIRS])

        def apply(ch, _mv, plan=plan):
            if ch == deleted_by:
                plan.decision = "deleted"
            else:
                plan.decision = ch
        c.apply = apply
        self.conflicts.append(c)

    # ---- output -----------------------------------------------------------
    def merged_root(self, n: str) -> XNode | None:
        p = self.plans.get(n)
        if p is None:
            return None
        if p.decision == "merged":
            p.tm.finalize()
            return p.tm.result_root()
        data = {"ours": self.O, "theirs": self.T}.get(p.decision)
        return parse(data.parts[n], n).root if data else None

    def part_bytes(self, n: str) -> bytes | None:
        """The output bytes of one part with the current decisions (no rels renumbering)."""
        p = self.plans.get(n)
        if p is None or p.decision == "deleted":
            return None
        if p.decision == "merged":
            return self.build_parts()[0].get(n)
        return (self.O if p.decision == "ours" else self.T).parts[n]

    def build_parts(self) -> tuple[dict[str, bytes], dict[str, dict[str, NRel]], dict[str, str]]:
        """(parts, rels per source part, content types of parts that need one)."""
        out: dict[str, bytes] = {}
        out_rels: dict[str, dict[str, NRel]] = {}
        cts: dict[str, str] = {}
        for n in self.order:
            p = self.plans[n]
            if p.decision == "deleted":
                continue
            if p.decision in ("ours", "theirs"):
                v = self.O if p.decision == "ours" else self.T
                out[n] = v.parts[n]
                rels = dict(v.rels.get(n, {}))
                if p.decision == "ours":
                    rels = self._retarget(n, rels)
                if rels:
                    out_rels[n] = rels
                cts[n] = v.ct(n) or ""
                continue
            # merged XML part
            rels = self._retarget(n, dict(self.O.rels.get(n, {})))
            out[n] = self._write_merged(p, rels)
            if rels:
                out_rels[n] = rels
            cts[n] = self.O.ct(n) or ""
        root = self._retarget("", dict(self.O.rels.get("", {})))
        # package-level relationships theirs added (e.g. a new custom property part)
        for rel in self.T.rels.get("", {}).values():
            if rel not in root.values() and rel not in self.B.rels.get("", {}).values() and rel[1] in out:
                root[_fresh_id(root)] = rel
        out_rels[""] = root
        # parts that belong to a kept part (speaker notes of a kept slide) come back with it
        restored = True
        while restored:
            restored = False
            for rels in list(out_rels.values()):
                for r in list(rels.values()):
                    tgt = r[1]
                    if r[2] == "External" or tgt in out or r[0].rsplit("/", 1)[-1] not in DEPENDENT_TYPES:
                        continue
                    v = self.O if tgt in self.O.parts else self.T if tgt in self.T.parts else None
                    if v is None:
                        continue
                    out[tgt] = v.parts[tgt]
                    cts[tgt] = v.ct(tgt) or ""
                    if v.rels.get(tgt):
                        out_rels[tgt] = dict(v.rels[tgt])
                    restored = True
        # drop relationships to parts that are no longer written
        for rels in out_rels.values():
            for rid in [k for k, r in rels.items() if r[2] != "External" and r[1] not in out]:
                del rels[rid]
        return out, out_rels, cts

    def _retarget(self, n: str, rels: dict[str, NRel]) -> dict[str, NRel]:
        """Three-way merge of relationship targets for ids present everywhere."""
        b, t = self.B.rels.get(n, {}), self.T.rels.get(n, {})
        for rid, r in list(rels.items()):
            if rid in b and rid in t and r == b[rid] and t[rid] != b[rid]:
                rels[rid] = t[rid]
        return rels

    def _write_merged(self, p: PartPlan, rels: dict[str, NRel]) -> bytes:
        tm = p.tm
        tm.finalize()
        n = p.name
        t_rels, b_rels = self.T.rels.get(n, {}), self.B.rels.get(n, {})

        def rel_for(rel: NRel, prefer: str) -> str:
            if rels.get(prefer) == rel:
                return prefer
            for k, r in rels.items():
                if r == rel:
                    return k
            new = prefer if prefer not in rels else _fresh_id(rels)
            rels[new] = rel
            return new

        extra = tm.p.make_write_hook(tm.result_root(), lambda node: id(node) in p.origin_t)

        def hook(node: XNode, attrs: dict) -> dict:
            if extra is not None:
                attrs = extra(node, attrs)
            nid = id(node)
            src = None
            if nid in p.origin_t:
                src, prefixes = t_rels, p.rel_prefix_t
            elif nid in p.origin_b:
                src, prefixes = b_rels, p.rel_prefix_b
            changed = None
            for k, v in attrs.items():
                pre = k.split(":", 1)[0] if ":" in k else None
                if src is not None and pre in prefixes and v in src:
                    nv = rel_for(src[v], v)
                elif (nid, k) in tm.theirs_attrs and pre in p.rel_prefix_t and v in t_rels:
                    nv = rel_for(t_rels[v], v)
                else:
                    continue
                if nv != v:
                    changed = changed or dict(attrs)
                    changed[k] = nv
            return changed or attrs

        d = p.doc_o
        return XDoc(d.prolog, tm.result_root(), d.epilog, d.crlf, d.slash, d.encoding).to_bytes(attr_hook=hook)

    def build(self) -> bytes:
        out, out_rels, cts = self.build_parts()
        if self.post_build is not None:
            self.post_build(self, out, out_rels)
        po = self.O.pkg
        parts: dict[str, bytes] = {}
        order: list[str] = []
        for n, data in out.items():
            parts[n] = data
            order.append(n)
        for src, rels in out_rels.items():
            rp = Package.rels_path(src)
            orig = self.O.rels.get(src)
            if orig == rels and po.get(rp) is not None and (src == "" or self.plans.get(src, PartPlan(src, "x")).decision != "theirs"):
                parts[rp] = po.get(rp)
            else:
                parts[rp] = build_rels([Rel(rid, r[0], r[1] if r[2] == "External" else _rel_target(src, r[1]), r[2])
                                        for rid, r in rels.items()])
            order.append(rp)
        parts[CT_PART] = self._content_types(out, cts)
        # keep ours' part order, new parts after
        rank = {n: i for i, n in enumerate(po.order)}
        order.sort(key=lambda n: rank.get(n, len(rank)))
        return Package(parts, [CT_PART] + order).to_bytes()

    def _content_types(self, out: dict[str, bytes], cts: dict[str, str]) -> bytes:
        po = self.O.pkg
        doc = parse(po.parts[CT_PART], CT_PART)
        root = doc.root
        defaults = {c.attrs.get("Extension", "").lower(): c.attrs.get("ContentType", "")
                    for c in root.elements() if c.local() == "Default"}
        names = {n.lower() for n in out}
        changed = False
        keep = []
        overrides: dict[str, str] = {}
        for c in root.kids():
            if c.kind == "el" and c.local() == "Override":
                pn = c.attrs.get("PartName", "").lstrip("/").lower()
                if pn not in names:
                    changed = True
                    continue
                overrides[pn] = c.attrs.get("ContentType", "")
            keep.append(c)
        prefix = root.tag.split(":", 1)[0] + ":" if ":" in root.tag else ""
        for n in out:
            want = cts.get(n)
            if not want:
                continue
            have = overrides.get(n.lower()) or defaults.get(part_ext(n))
            if have == want:
                continue
            el = XNode("el", prefix + "Override", {"PartName": "/" + n, "ContentType": want})
            el.empty = True
            keep.append(el)
            overrides[n.lower()] = want
            changed = True
        if not changed:
            return po.parts[CT_PART]
        for c in keep:
            c.tail = ""
        root.slots = None
        root.children = keep
        root.text = ""
        return doc.to_bytes()

    # ---- validation ---------------------------------------------------------
    def _unchanged_input(self, pkg: Package, n: str) -> bool:
        """Part (and its relationships) byte-identical to an input version: already checked by its author."""
        if n.endswith(".rels"):
            return False
        for v in (self.O.pkg, self.T.pkg):
            if v.get(n) is not None and _same_part(pkg, v, n):
                return True
        return False

    def validate(self, data: bytes) -> ValidationReport:
        rep = ValidationReport(ok=True)
        try:
            pkg = Package.from_bytes(data, self.path)
        except Exception as exc:  # noqa: BLE001
            rep.ok = False
            rep.errors.append(f"Output is not a readable package: {exc}")
            return rep
        rep.checks.append("Package opens")
        bad = 0
        for n in pkg.order:
            ct = pkg.content_type(n) if n != CT_PART else "x"
            if n != CT_PART and not n.endswith(".rels") and not ct:
                src = self.O.pkg if self.O.pkg.get(n) is not None else self.T.pkg
                if src.get(n) is not None and not src.content_type(n):
                    rep.warnings.append(f"{n} has no content type (as in the original)")
                else:
                    rep.errors.append(f"{n} has no content type")
            if n != CT_PART and self._unchanged_input(pkg, n):
                continue
            if is_xml_part(n, ct if n != CT_PART else None) or n == CT_PART:
                try:
                    doc = parse(pkg.parts[n], n)
                except Exception as exc:  # noqa: BLE001
                    rep.errors.append(f"{n} is not well-formed: {exc}")
                    bad += 1
                    continue
                if not n.endswith(".rels") and n != CT_PART:
                    ids = {r.id for r in pkg.rels(n)}
                    pre = _rel_prefixes(doc.root)
                    if pre:
                        for el in _walk(doc.root):
                            for k, v in el.attrs.items():
                                if ":" in k and k.split(":", 1)[0] in pre and v and v not in ids:
                                    rep.errors.append(f"{n}: {k}=\"{v}\" refers to a missing relationship")
                                    break
        rep.checks.append("All XML parts are well-formed")
        for src in [""] + [n for n in pkg.order if not n.endswith(".rels") and n != CT_PART]:
            for r in pkg.rels(src):
                if r.mode == "External":
                    continue
                tgt = Package.resolve(src, r.target)
                if not pkg.has(tgt):
                    rep.errors.append(f"{src or 'package'}: relationship {r.id} points to missing part {tgt}")
        rep.checks.append("Every relationship target exists")
        rep.ok = not rep.errors
        return rep


def _same_part(a: Package, b: Package, n: str) -> bool:
    rp = Package.rels_path(n)
    return a.get(n) == b.get(n) and a.get(rp) == b.get(rp)


def _walk(n: XNode):
    yield n
    for c in n.kids():
        yield from _walk(c)


def _rel_prefixes(root: XNode) -> set[str]:
    return {k[6:] for k, v in root.attrs.items() if k.startswith("xmlns:") and v == REL_NS}


def _fresh_id(rels: dict) -> str:
    nums = [int(m.group(1)) for k in rels for m in [re.fullmatch(r"rId(\d+)", k)] if m]
    return f"rId{max(nums, default=0) + 1}"


def _rel_target(src: str, target: str) -> str:
    if src == "":
        return target
    return Package.relative(src, target)


def _part_info(b: bytes | None) -> str | None:
    if b is None:
        return None
    return f"{len(b):,} bytes, sha1 {hashlib.sha1(b).hexdigest()[:10]}"


def ensure(cond: bool, msg: str) -> None:
    if not cond:
        raise MergeError(msg)
