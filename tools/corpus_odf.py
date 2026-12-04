"""Regression harness for the OpenDocument (.odt / .ods / .odp) merge.

    python tools/corpus_odf.py [--resave] [--libreoffice] [--strict] DIR_OR_FILES...

For each file: ours edits a text paragraph (or a text cell) near the start,
theirs one near the end.  With --resave both versions are opened and saved
again by LibreOffice first, as a person would - LibreOffice then renumbers
its automatic styles, which must not cause conflicts.  The merge must be
clean, valid, contain both edits (and open in LibreOffice with
--libreoffice).  In text documents and slides, one side adding a word at the
start of a paragraph and the other at its end must merge word by word;
appending to the same paragraph on both sides must conflict.
Files are only read.
"""

from __future__ import annotations

import argparse
import io
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from binarygit.core.registry import find_plugin  # noqa: E402
from binarygit.core.xmltree import parse  # noqa: E402
from binarygit.formats.odf import MIMETYPES, OdfPackage, text_of, write_odf  # noqa: E402

EXTS = (".odt", ".ods", ".odp", ".ott", ".ots", ".otp")


def targets(root, kind: str):
    """Editable text paragraphs (with some text) in document order."""
    parent = {id(k): c for c in root.iter("table:table-cell") for k in c.kids()} if kind == "ods" else {}
    out = []
    for p in root.iter("text:p"):
        if len(text_of(p).split()) < 1:
            continue
        if kind == "ods":
            cell = parent.get(id(p))
            if cell is None or cell.attrs.get("office:value-type", "string") != "string" or "table:formula" in cell.attrs:
                continue
        out.append(p)
    return out


def edit(data: bytes, which: str, mark: str, start: bool = False) -> bytes:
    z = zipfile.ZipFile(io.BytesIO(data))
    parts = {n: z.read(n) for n in z.namelist() if not n.endswith("/")}
    order = [n for n in z.namelist() if not n.endswith("/") and n != "mimetype"]
    kind = MIMETYPES[parts["mimetype"].decode().strip()]
    doc = parse(parts["content.xml"], "content.xml")
    ps = targets(doc.root, kind)
    if len(ps) < 2:
        raise LookupError("fewer than two text paragraphs")
    p = ps[0] if which == "first" else ps[-1]
    if start:
        p.text = mark + (p.text or "")
        parts["content.xml"] = doc.to_bytes()
        return write_odf(parts["mimetype"].decode().strip(), parts, order)
    kids = [c for c in p.kids() if c.kind == "el"]
    if kids:
        kids[-1].tail = (kids[-1].tail or "") + mark
    else:
        p.text = (p.text or "") + mark
    parts["content.xml"] = doc.to_bytes()
    return write_odf(parts["mimetype"].decode().strip(), parts, order)


def first_difference(a: bytes, b: bytes) -> str:
    """Where two saves of a file differ after save noise is removed (for the
    log): the parts the diff compares, automatic styles found in one save only
    (and whether the part uses them), then the first differing position."""
    from binarygit.formats.odf import NOISE_PARTS, doc_key, is_xml_part, used_auto_styles
    oa, ob = OdfPackage(a), OdfPackage(b)
    out = []
    for part in sorted(set(oa.parts) & set(ob.parts)):
        if not is_xml_part(part) or part.startswith("META-INF/") or part in NOISE_PARTS \
                or part.endswith(("settings.xml", "meta.xml")):
            continue
        ra, rb = oa.doc(part).root, ob.doc(part).root
        ka, kb = doc_key(ra), doc_key(rb)
        if ka == kb:
            continue

        def autos(root):
            auto = next((c for c in root.kids() if c.kind == "el" and c.tag == "office:automatic-styles"), None)
            return {c.attrs["style:name"]: c for c in (auto.kids() if auto is not None else [])
                    if c.kind == "el" and "style:name" in c.attrs}
        da, db = autos(ra), autos(rb)
        ua, ub = used_auto_styles(ra) or set(), used_auto_styles(rb) or set()
        for label, only, defs, used in (("before only", da.keys() - db.keys(), da, ua),
                                        ("after only", db.keys() - da.keys(), db, ub)):
            for name in sorted(only)[:4]:
                d = defs[name]
                out.append(f"      {part}: automatic style {name} {label} ({'used' if name in used else 'unused'}): "
                           f"{d.tag} {dict(list(d.attrs.items())[:4])}")
        # the same style (family + parent) changed between the saves: every attribute that differs
        def ident(d):
            return d.tag, d.attrs.get("style:family"), d.attrs.get("style:parent-style-name")
        after_by = {}
        for name in db.keys() - da.keys():
            after_by.setdefault(ident(db[name]), []).append(db[name])
        for name in sorted(da.keys() - db.keys())[:4]:
            for other in after_by.get(ident(da[name]), [])[:1]:
                out.append(f"      {part}: {name} -> {other.attrs.get('style:name')} changed:")
                out += [f"        {line}" for line in _attr_diff(da[name], other)[:20]]
        i = next((k for k, (x, y) in enumerate(zip(ka, kb, strict=False)) if x != y), min(len(ka), len(kb)))
        out.append(f"      {part} differs at {i}:\n      before: {ka[max(0, i - 150):i + 150]}\n"
                   f"      after:  {kb[max(0, i - 150):i + 150]}")
    return ("\n" + "\n".join(out)) if out else ""


def _attr_diff(a, b, path: str = "") -> list[str]:
    """Attribute-level differences of two style definitions (children paired by tag, in order)."""
    out = []
    here = f"{path}/{a.tag}"
    for k in sorted(set(a.attrs) | set(b.attrs)):
        if k != "style:name" and a.attrs.get(k) != b.attrs.get(k):
            out.append(f"{here} @{k}: {a.attrs.get(k)!r} -> {b.attrs.get(k)!r}")
    if (a.text or "").strip() != (b.text or "").strip():
        out.append(f"{here} text: {(a.text or '').strip()!r} -> {(b.text or '').strip()!r}")
    ka = [c for c in a.kids() if c.kind == "el"]
    kb = [c for c in b.kids() if c.kind == "el"]
    for i in range(max(len(ka), len(kb))):
        x, y = (ka[i] if i < len(ka) else None), (kb[i] if i < len(kb) else None)
        if x is None or y is None or x.tag != y.tag:
            out.append(f"{here} child {i}: {x.tag if x is not None else None} -> {y.tag if y is not None else None}")
        else:
            out += _attr_diff(x, y, here)
    return out


def resave(data: bytes, kind: str) -> bytes:
    from binarygit.formats.excel.external import convert_with_libreoffice, find_soffice
    return convert_with_libreoffice(data, find_soffice(), "." + kind, target=kind)


def check(path: Path, do_resave: bool, lo: bool) -> tuple[str, str]:
    data = path.read_bytes()
    kind = OdfPackage(data, path.name).kind
    plugin = find_plugin(path.name, data)
    if do_resave:
        # LibreOffice normalises a file it did not write over its first saves (fonts, lists,
        # default styles): start from a copy it has saved twice
        data = resave(resave(data, kind), kind)
    try:
        ours = edit(data, "first", " OURSMARK")
        theirs = edit(data, "last", " THEIRSMARK")
    except LookupError as exc:
        return "skip", str(exc)
    if do_resave:
        ours, theirs = resave(ours, kind), resave(theirs, kind)
    s = plugin.merge(data, ours, theirs, path.name, {"libreoffice": "required" if lo else "off"})
    if s.conflicts:
        c = s.conflicts[0]
        return "FAIL", f"{len(s.conflicts)} conflict(s), e.g. {c.description} @ {c.ref}: {str(c.ours)[:60]!r} / {str(c.theirs)[:60]!r}"
    out = s.build_output()
    rep = s.validate(out)
    if not rep.ok:
        return "FAIL", "validation: " + "; ".join(rep.errors[:2])
    text = plugin.textconv(out, path.name)
    if "OURSMARK" not in text or "THEIRSMARK" not in text:
        return "FAIL", "merged file lacks an edit"
    # self-diff of a LibreOffice re-save must be clean of style renumbering
    if do_resave:
        again = resave(data, kind)
        fd = plugin.diff(data, again, path.name)
        if any(c.category == "format" for c in fd.changes):
            return "FAIL", (f"an unchanged re-save shows formatting changes: {fd.changes[0].description}"
                            f"{first_difference(data, again)}")
    words = ""
    if kind != "ods":
        o3, t3 = edit(data, "first", "OURSW ", start=True), edit(data, "first", " THEIRSW")
        if do_resave:
            o3, t3 = resave(o3, kind), resave(t3, kind)
        s3 = plugin.merge(data, o3, t3, path.name)
        if s3.conflicts:
            c = s3.conflicts[0]
            return "FAIL", f"word-level: {c.description}: {str(c.ours)[:50]!r} / {str(c.theirs)[:50]!r}"
        out3 = s3.build_output()
        if not s3.validate(out3).ok:
            return "FAIL", "word-level merge does not validate"
        t = plugin.textconv(out3, path.name)
        if "OURSW" not in t or "THEIRSW" not in t:
            return "FAIL", "word-level merge lacks an edit"
        words = ", words merged"
    o2, t2 = edit(data, "first", " OURS2"), edit(data, "first", " THEIRS2")
    s2 = plugin.merge(data, o2, t2, path.name)
    if not s2.conflicts:
        return "FAIL", "same paragraph edited on both sides did not conflict"
    return "ok", f"{len(s.notes)} auto-merged, {len(rep.checks)} checks{words}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--resave", action="store_true", help="let LibreOffice save ours and theirs (renumbers styles)")
    ap.add_argument("--libreoffice", action="store_true", help="open the merged file in LibreOffice")
    ap.add_argument("--strict", action="store_true")
    a = ap.parse_args()
    files: list[Path] = []
    for p in map(Path, a.paths):
        files += sorted(x for x in p.iterdir() if x.suffix.lower() in EXTS) if p.is_dir() else [p]
    counts: dict[str, int] = {}
    for f in files:
        t0 = time.perf_counter()
        try:
            status, msg = check(f, a.resave, a.libreoffice)
        except Exception as exc:  # noqa: BLE001
            status, msg = "FAIL", f"crash: {exc!r}"[:300]
        counts[status] = counts.get(status, 0) + 1
        print(f"{status:4} {f.name} ({time.perf_counter() - t0:.1f}s): {msg}", flush=True)
    print(counts)
    sys.exit(1 if counts.get("FAIL") or not files or (a.strict and counts.get("skip")) else 0)


if __name__ == "__main__":
    main()
