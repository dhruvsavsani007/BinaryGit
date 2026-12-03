"""Regression harness for the object-by-object merge of Excel drawings.

    python tools/corpus_objects.py [--strict] DIR_OR_FILES...

* drawings with at least two shapes: ours moves the first shape a little,
  theirs renames the last one;
* charts: ours and theirs make two different edits (legend position, text,
  how blanks are drawn ...);
* threaded comments: ours edits the first comment, theirs adds one.

The merge must be clean, contain both edits and pass validation; the same
shape moved differently on both sides must be one conflict.  Files are only
read.
"""

from __future__ import annotations

import argparse
import io
import re
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from binarygit.core.registry import find_plugin  # noqa: E402

ANCHOR = re.compile(rb"<(?:xdr:)?(twoCellAnchor|oneCellAnchor|absoluteAnchor)\b.*?</(?:xdr:)?\1>", re.S)
ROWOFF = re.compile(rb"(<(?:xdr:)?rowOff>)(\d+)(</(?:xdr:)?rowOff>)")
NAME = re.compile(rb'(<(?:xdr:)?cNvPr\b[^>]*?\bname=")([^"]*)(")')


CHART_EDITS = [
    (re.compile(rb'(<(?:c:)?legendPos val=")(\w+)(")'), lambda m: m.group(1) + (b"t" if m.group(2) != b"t" else b"b") + m.group(3), b"legendPos"),
    (re.compile(rb'(<(?:c:)?dispBlanksAs val=")(\w+)(")'), lambda m: m.group(1) + (b"zero" if m.group(2) != b"zero" else b"gap") + m.group(3), b"dispBlanksAs"),
    (re.compile(rb"(<a:t>)([^<]*)(</a:t>)"), lambda m: m.group(1) + m.group(2) + b" EDITED" + m.group(3), b"EDITED"),
    (re.compile(rb'(<(?:c:)?plotVisOnly val=")(\w+)(")'), lambda m: m.group(1) + (b"0" if m.group(2) in (b"1", b"true") else b"1") + m.group(3), b"plotVisOnly"),
]


def replace_part(data: bytes, part: str, fn) -> bytes:
    z = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as w:
        for info in z.infolist():
            body = z.read(info.filename)
            w.writestr(info, fn(body) if info.filename == part else body)
    return out.getvalue()


def merge_ok(plugin, name, base, ours, theirs, label) -> str | None:
    s = plugin.merge(base, ours, theirs, name)
    if s.conflicts:
        c = s.conflicts[0]
        return f"{label}: {len(s.conflicts)} conflict(s), e.g. {c.category} {c.ref}: {c.description}"
    out = s.build_output()
    rep = s.validate(out)
    if not rep.ok:
        return f"{label}: validation: {rep.errors[:2]}"
    return None


def check_charts(path: Path, data: bytes, plugin) -> list[tuple[str, str]]:
    z = zipfile.ZipFile(io.BytesIO(data))
    res = []
    for c in [n for n in z.namelist() if re.fullmatch(r"xl/charts/chart\d+\.xml", n)]:
        body = z.read(c)
        edits = [e for e in CHART_EDITS if e[0].search(body)]
        if len(edits) < 2:
            continue
        (ra, fa, ka), (rb_, fb, kb) = edits[0], edits[-1]
        ours = replace_part(data, c, lambda b, ra=ra, fa=fa: ra.sub(fa, b, count=1))
        theirs = replace_part(data, c, lambda b, rb_=rb_, fb=fb: rb_.sub(fb, b, count=1))
        err = merge_ok(plugin, path.name, data, ours, theirs, c)
        if err:
            res.append(("FAIL", err))
            continue
        s = plugin.merge(data, ours, theirs, path.name)
        merged = zipfile.ZipFile(io.BytesIO(s.build_output())).read(c)
        want_a = ra.sub(fa, body, count=1)
        if ra.search(merged).group(0) != ra.search(want_a).group(0) or \
                rb_.search(merged).group(0) != rb_.search(rb_.sub(fb, body, count=1)).group(0):
            res.append(("FAIL", f"{c}: the merged chart lacks an edit ({ka!r} / {kb!r})"))
            continue
        res.append(("ok", f"{c}: two edits combined"))
    return res


TC = re.compile(rb"<threadedComment\b.*?</threadedComment>", re.S)


def check_threaded(path: Path, data: bytes, plugin) -> list[tuple[str, str]]:
    z = zipfile.ZipFile(io.BytesIO(data))
    res = []
    for p in [n for n in z.namelist() if "threadedComments/" in n and n.endswith(".xml")]:
        body = z.read(p)
        first = TC.search(body)
        if first is None or b"<text>" not in first.group(0):
            continue
        ours = replace_part(data, p, lambda b: b.replace(b"</text>", b" OURS</text>", 1))
        new = re.sub(rb'\sid="\{[^}]*\}"', b' id="{00000000-0000-0000-0000-0000000000AB}"', first.group(0), count=1)
        new = re.sub(rb"<text>.*?</text>", b"<text>THEIRS</text>", new, flags=re.S)
        new = re.sub(rb'\sparentId="[^"]*"', b"", new)
        old = first.group(0)
        theirs = replace_part(data, p, lambda b, old=old, new=new: b.replace(old, old + new, 1))
        err = merge_ok(plugin, path.name, data, ours, theirs, p)
        if err:
            res.append(("FAIL", err))
            continue
        merged = zipfile.ZipFile(io.BytesIO(plugin.merge(data, ours, theirs, path.name).build_output())).read(p)
        if b" OURS</text>" not in merged or b"<text>THEIRS</text>" not in merged:
            res.append(("FAIL", f"{p}: the merged comments lack an edit"))
            continue
        res.append(("ok", f"{p}: edited and added comments combined"))
    return res


def rewrite(data: bytes, part: str, which: int, fn) -> bytes:
    z = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as w:
        for info in z.infolist():
            body = z.read(info.filename)
            if info.filename == part:
                anchors = list(ANCHOR.finditer(body))
                m = anchors[which]
                body = body[:m.start()] + fn(m.group(0)) + body[m.end():]
            w.writestr(info, body)
    return out.getvalue()


def move(anchor: bytes, by: int) -> bytes:
    return ROWOFF.sub(lambda m: m.group(1) + str(int(m.group(2)) + by).encode() + m.group(3), anchor, count=1)


def rename(anchor: bytes) -> bytes:
    return NAME.sub(lambda m: m.group(1) + m.group(2) + b" THEIRS" + m.group(3), anchor, count=1)


def check(path: Path) -> list[tuple[str, str]]:
    data = path.read_bytes()
    z = zipfile.ZipFile(io.BytesIO(data))
    drawings = [n for n in z.namelist() if re.fullmatch(r"xl/drawings/drawing\d+\.xml", n)]
    plugin = find_plugin(path.name, data)
    res = []
    for d in drawings:
        body = z.read(d)
        anchors = list(ANCHOR.finditer(body))
        if len(anchors) < 2 or not ROWOFF.search(anchors[0].group(0)) or not NAME.search(anchors[-1].group(0)):
            continue
        ours = rewrite(data, d, 0, lambda a: move(a, 12700))
        theirs = rewrite(data, d, len(anchors) - 1, rename)
        s = plugin.merge(data, ours, theirs, path.name)
        if s.conflicts:
            c = s.conflicts[0]
            res.append(("FAIL", f"{d}: {len(s.conflicts)} conflict(s), e.g. {c.category} {c.ref}: {c.description}"))
            continue
        out = s.build_output()
        rep = s.validate(out)
        if not rep.ok:
            res.append(("FAIL", f"{d}: validation: {rep.errors[:2]}"))
            continue
        merged = zipfile.ZipFile(io.BytesIO(out)).read(d)
        first = ROWOFF.search(list(ANCHOR.finditer(merged))[0].group(0))
        if b" THEIRS" not in merged or first is None or int(first.group(2)) != int(ROWOFF.search(anchors[0].group(0)).group(2)) + 12700:
            res.append(("FAIL", f"{d}: the merged drawing lacks an edit"))
            continue
        s2 = plugin.merge(data, ours, rewrite(data, d, 0, lambda a: move(a, 25400)), path.name)
        if len(s2.conflicts) != 1:
            res.append(("FAIL", f"{d}: the same shape moved differently gave {len(s2.conflicts)} conflicts"))
            continue
        res.append(("ok", f"{d}: {len(anchors)} shapes"))
    res += check_charts(path, data, plugin) + check_threaded(path, data, plugin)
    return res or [("skip", "no drawing with two shapes, chart or threaded comment")]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--strict", action="store_true")
    a = ap.parse_args()
    files: list[Path] = []
    for p in map(Path, a.paths):
        files += sorted(x for x in p.iterdir() if x.suffix.lower() in (".xlsx", ".xlsm")) if p.is_dir() else [p]
    counts: dict[str, int] = {}
    for f in files:
        try:
            res = check(f)
        except Exception as exc:  # noqa: BLE001
            res = [("FAIL", f"crash: {exc!r}"[:300])]
        st = "FAIL" if any(s == "FAIL" for s, _ in res) else "ok" if any(s == "ok" for s, _ in res) else "skip"
        counts[st] = counts.get(st, 0) + 1
        if st != "skip":
            print(f"{st:4} {f.name}: " + "; ".join(m for _, m in res), flush=True)
    print(counts)
    sys.exit(1 if counts.get("FAIL") or not files or (a.strict and not counts.get("ok")) else 0)


if __name__ == "__main__":
    main()
