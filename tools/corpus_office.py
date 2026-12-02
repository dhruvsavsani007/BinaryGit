"""Regression harness for the Word / PowerPoint merge on real documents.

    python tools/corpus_office.py [--libreoffice] [--strict] DIR_OR_FILES...

For every .docx / .pptx: ours edits a paragraph near the start, theirs edits
one near the end and inserts a new paragraph after it.  The merge must be
conflict-free, validate, contain all three edits and open in python-docx /
python-pptx (and LibreOffice with --libreoffice).  Then both sides edit the
same paragraph: that must be a conflict, and resolving it must give a valid
file.  Files are only read; edited copies live in memory.
"""

from __future__ import annotations

import argparse
import io
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from binarygit.core.opc import Package  # noqa: E402
from binarygit.core.registry import find_plugin  # noqa: E402
from binarygit.core.xmltree import XNode, parse  # noqa: E402

OURS, THEIRS, NEW = " [OURS]", " [THEIRS]", "[THEIRS NEW]"


def text_paragraphs(root: XNode, para_tag: str, t_tag: str) -> list[tuple[XNode, XNode]]:
    out = []
    for p in root.iter(para_tag):
        ts = [t for t in p.iter(t_tag) if t.text.strip()]
        if ts:
            out.append((p, ts[-1]))
    return out


def targets(pkg: Package, kind: str) -> list[str]:
    if kind == "word":
        return [pkg.main_part()]
    from binarygit.formats.ooxml.powerpoint import slide_list
    return [part for _, part in slide_list(pkg)]


def edit(data: bytes, kind: str, which: str, insert: bool = False, same: bool = False) -> bytes:
    pkg = Package.from_bytes(data)
    para, t = ("w:p", "w:t") if kind == "word" else ("a:p", "a:t")
    cands = []
    for part in targets(pkg, kind):
        doc = parse(pkg.parts[part], part)
        for p, tn in text_paragraphs(doc.root, para, t):
            cands.append((part, doc, p, tn))
    if len(cands) < 2:
        raise LookupError("fewer than two text paragraphs")
    idx = int(len(cands) * 0.2) if which == "ours" or same else int(len(cands) * 0.8)
    if idx == int(len(cands) * 0.2) and which == "theirs" and not same:
        idx = len(cands) - 1
    part, doc, p, tn = cands[idx]
    tn.text += OURS if which == "ours" else THEIRS
    if insert:
        parent = _parent(doc.root, p)
        new = p.copy()
        last = [x for x in new.iter(t) if x.text.strip()]
        for x in new.iter(t):
            x.text = ""
        last[-1].text = NEW
        for a in [k for k in new.attrs if k.endswith(("paraId", "textId"))]:
            del new.attrs[a]
        kids = parent.children
        kids.insert(kids.index(p) + 1, new)
    pkg.parts[part] = doc.to_bytes()
    return pkg.to_bytes()


def edit_ends(data: bytes, kind: str, which: str) -> bytes:
    """ours prefixes, theirs suffixes the same paragraph (a word-level merge)."""
    pkg = Package.from_bytes(data)
    para, t = ("w:p", "w:t") if kind == "word" else ("a:p", "a:t")
    for part in targets(pkg, kind):
        doc = parse(pkg.parts[part], part)
        for p in doc.root.iter(para):
            if any(x is not p for x in p.iter(para)):
                continue          # holds a text box: its paragraphs are separate
            ts = [x for x in p.iter(t) if x.text.strip()]
            if len(" ".join(x.text for x in ts).split()) < 3:
                continue
            if which == "ours":
                ts[0].text = "OURSWORD " + ts[0].text
            else:
                ts[-1].text = ts[-1].text + " THEIRSWORD"
            pkg.parts[part] = doc.to_bytes()
            return pkg.to_bytes()
    raise LookupError("no paragraph with three words")


def _parent(root: XNode, child: XNode) -> XNode:
    for n in root.iter():
        if child in n.children:
            return n
    raise LookupError


def open_with_python_lib(data: bytes, kind: str) -> str:
    if kind == "word":
        import docx
        from docx.oxml.ns import qn
        d = docx.Document(io.BytesIO(data))
        # all text runs (content controls and text boxes included), read through python-docx / lxml
        return "".join(t.text or "" for t in d.element.body.iter(qn("w:t")))
    import pptx

    def walk(shapes):
        for sh in shapes:
            if sh.shape_type == 6:          # MSO_SHAPE_TYPE.GROUP
                yield from walk(sh.shapes)
            else:
                yield sh
    p = pptx.Presentation(io.BytesIO(data))
    shapes = [sh for s in p.slides for sh in walk(s.shapes)]
    return "\n".join(sh.text_frame.text for sh in shapes if sh.has_text_frame) + "\n".join(
        c.text for sh in shapes if getattr(sh, "has_table", False) for r in sh.table.rows for c in r.cells)


def check(path: Path, lo: bool) -> tuple[str, str]:
    data = path.read_bytes()
    plugin = find_plugin(path.name, data)
    kind = plugin.name
    opts = {"libreoffice": "required" if lo else "off"}
    try:
        ours = edit(data, kind, "ours")
        theirs = edit(data, kind, "theirs", insert=True)
    except LookupError as exc:
        return "skip", str(exc)
    except Exception as exc:  # noqa: BLE001
        return "skip", f"cannot prepare edits: {exc!r}"
    s = plugin.merge(data, ours, theirs, path.name, opts)
    if s.conflicts:
        return "FAIL", f"clean merge expected, got {len(s.conflicts)} conflict(s): {s.conflicts[0].description} @ {s.conflicts[0].ref}"
    out = s.build_output()
    rep = s.validate(out)
    if not rep.ok:
        return "FAIL", "validation: " + "; ".join(rep.errors[:3])
    text = plugin.textconv(out, path.name)
    for mark in (OURS.strip(), THEIRS.strip(), NEW):
        if mark not in text:
            return "FAIL", f"merged text lacks {mark}"
    try:
        lib = open_with_python_lib(out, kind)
    except Exception as exc:  # noqa: BLE001
        return "FAIL", f"python-{'docx' if kind == 'word' else 'pptx'} cannot open the result: {exc!r}"
    if OURS.strip() not in lib or THEIRS.strip() not in lib:
        return "FAIL", "independent reader does not see both edits"
    fd = plugin.diff(data, out, path.name)
    if not fd.changes:
        return "FAIL", "diff of base vs merged shows no changes"
    # same paragraph edited on both sides -> conflict
    o2 = edit(data, kind, "ours", same=True)
    t2 = edit(data, kind, "theirs", same=True)
    s2 = plugin.merge(data, o2, t2, path.name, {"libreoffice": "off"})
    if not s2.conflicts:
        return "FAIL", "same paragraph edited on both sides did not conflict"
    s2.resolve_all("theirs")
    out2 = s2.build_output()
    if not s2.validate(out2).ok or THEIRS.strip() not in plugin.textconv(out2, path.name):
        return "FAIL", "conflict resolution produced an invalid or wrong file"
    # start and end of the same paragraph -> merged word by word
    word_level = "n/a"
    try:
        o3, t3 = edit_ends(data, kind, "ours"), edit_ends(data, kind, "theirs")
    except LookupError:
        o3 = t3 = None
    if o3 is not None:
        s3 = plugin.merge(data, o3, t3, path.name, opts)
        if s3.conflicts:
            return "FAIL", f"edits at both ends of one paragraph conflicted: {s3.conflicts[0].description}"
        out3 = s3.build_output()
        rep3 = s3.validate(out3)
        if not rep3.ok:
            return "FAIL", "word-level merge: " + "; ".join(rep3.errors[:3])
        lib3 = open_with_python_lib(out3, kind)
        if "OURSWORD" not in lib3 or "THEIRSWORD" not in lib3:
            return "FAIL", "word-level merge lost an edit"
        word_level = "ok"
    return "ok", (f"{len(s.notes)} auto-merged, {len(rep.checks)} checks, {len(s2.conflicts)} conflict(s) when editing "
                  f"the same paragraph, word-level merge {word_level}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--libreoffice", action="store_true")
    ap.add_argument("--strict", action="store_true", help="a skipped file is a failure")
    a = ap.parse_args()
    files: list[Path] = []
    for p in map(Path, a.paths):
        files += sorted(x for x in p.iterdir() if x.suffix.lower() in (".docx", ".pptx")) if p.is_dir() else [p]
    counts: dict[str, int] = {}
    t0 = time.perf_counter()
    for f in files:
        t = time.perf_counter()
        try:
            status, msg = check(f, a.libreoffice)
        except Exception as exc:  # noqa: BLE001
            status, msg = "FAIL", f"crash: {exc!r}"
        counts[status] = counts.get(status, 0) + 1
        print(f"{status:4} {f.name} ({time.perf_counter() - t:.1f}s): {msg}", flush=True)
    print(f"\n{counts} in {time.perf_counter() - t0:.0f}s")
    sys.exit(1 if counts.get("FAIL") or not files or (a.strict and counts.get("skip")) else 0)


if __name__ == "__main__":
    main()
