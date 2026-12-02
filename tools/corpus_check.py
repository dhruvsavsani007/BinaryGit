"""Run BinaryGit against a folder of real-world workbooks.

    python tools/corpus_check.py <folder> [--libreoffice] [--strict] [--json report.json]

The files are only read.  For each workbook the harness:

1. parses it and renders the textconv output;
2. diffs it against itself (must be identical);
3. builds "ours" / "theirs" variants by editing two *different* numeric cells
   directly in the sheet XML (everything else stays exactly as Excel wrote
   it), merges them, validates the output (optionally with LibreOffice),
   checks both edits are present, and checks every other package part is
   byte-identical to ours;
4. edits the *same* cell differently on both sides and expects exactly one
   conflict.

Keep real corpora outside the repository - they may contain private data.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sys
import time
import traceback
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from binarygit.core.errors import BinaryGitError  # noqa: E402
from binarygit.core.registry import find_plugin  # noqa: E402
from binarygit.formats.excel.parser import load_workbook  # noqa: E402
from binarygit.formats.excel.refs import parse_range, parse_ref  # noqa: E402

# any constant (non-formula) cell element: <c r="B2" s="3" t="s"><v>5</v></c>
_CELL = re.compile(rb'<((?:\w+:)?)c r="([A-Z]{1,3}\d+)"([^>]*?)(?<!/)>(.*?)</\1c>', re.S)
_T_ATTR = re.compile(rb'\s+t="[^"]*"')


def _is_constant(m) -> bool:
    inner, p = m.group(4), m.group(1)
    return b"<" + p + b"f" not in inner and (b"<" + p + b"v" in inner or b"<" + p + b"is" in inner)


OURS_VALUE, THEIRS_VALUE, THEIRS_CONFLICT = b"424242", b"737373", b"515151"


def read_parts(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def write_parts(parts: dict[str, bytes], order: list[str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for n in order:
            zf.writestr(n, parts[n])
    return buf.getvalue()


def numeric_cells(wb, data: bytes) -> list[tuple[str, str, str]]:
    """(sheet name, sheet part, cell ref) of patchable constant cells."""
    parts = read_parts(data)
    found = []
    for s in wb.sheets:
        if s.kind != "worksheet" or not s.part or s.part not in parts:
            continue
        # cells inside an array formula hold its cached results (LibreOffice writes them as constants)
        arrays = [parse_range(c.fattrs["ref"]) for c in s.cells.values() if c.fkind == "array" and c.fattrs.get("ref")]
        for m in _CELL.finditer(parts[s.part]):
            if _is_constant(m):
                r, c = parse_ref(m.group(2).decode())
                if any(r1 <= r <= r2 and c1 <= c <= c2 for r1, c1, r2, c2 in arrays):
                    continue
                found.append((s.name, s.part, m.group(2).decode()))
    return found


def patch(data: bytes, part: str, ref: str, value: bytes) -> bytes:
    """Replace one constant cell by a plain number, keeping its style."""
    parts = read_parts(data)
    order = list(parts)
    xml = parts[part]

    def repl(m):
        if m.group(2).decode() != ref or not _is_constant(m):
            return m.group(0)
        p = m.group(1)
        attrs = _T_ATTR.sub(b"", m.group(3))
        return b"<" + p + b'c r="' + m.group(2) + b'"' + attrs + b"><" + p + b"v>" + value + b"</" + p + b"v></" + p + b"c>"
    new = _CELL.sub(repl, xml)
    assert new != xml, f"could not patch {ref}"
    parts[part] = new
    return write_parts(parts, order)


def check_file(path: Path, libreoffice: bool) -> dict:
    res: dict = {"file": path.name, "size": path.stat().st_size, "status": "ok", "notes": []}
    data = path.read_bytes()
    t0 = time.time()
    plugin = find_plugin(path.name, data)
    res["plugin"] = plugin.name
    if plugin.name != "excel":
        try:
            fd = plugin.diff(data, data, path.name)
            res["notes"].append(f"{plugin.name}: values-only diff, identical={fd.identical}")
        except BinaryGitError as exc:
            res.update(status="error", error=str(exc))
        return res
    try:
        wb = load_workbook(data, path.name)
    except BinaryGitError as exc:
        res.update(status="rejected", error=str(exc))
        return res
    res["sheets"] = len(wb.sheets)
    res["cells"] = sum(len(s.cells) for s in wb.sheets)
    res["features"] = wb.features
    app = read_parts(data).get("docProps/app.xml", b"")
    m = re.search(rb"<Application>([^<]*)</Application>", app)
    res["generator"] = m.group(1).decode(errors="replace") if m else "?"
    plugin.textconv(data, path.name)
    fd = plugin.diff(data, data, path.name)
    if not fd.identical:
        res["status"] = "fail"
        res["notes"].append(f"self-diff not identical: {[c.description for c in fd.changes[:3]]}")
    cells = numeric_cells(wb, data)
    if len(cells) < 2:
        res["notes"].append("fewer than 2 constant cells: merge scenarios skipped")
        res["seconds"] = round(time.time() - t0, 2)
        return res
    (s1, p1, r1), (s2, p2, r2) = cells[0], cells[-1]
    if (p1, r1) == (p2, r2):
        (s2, p2, r2) = cells[1]
    ours = patch(data, p1, r1, OURS_VALUE)
    theirs = patch(data, p2, r2, THEIRS_VALUE)
    opts = {"libreoffice": "required" if libreoffice else "off"}
    sess = plugin.merge(data, ours, theirs, path.name, opts)
    if sess.conflicts:
        res["status"] = "fail"
        res["notes"].append(f"independent edits produced conflicts: {[c.description for c in sess.conflicts[:3]]}")
    else:
        out = sess.build_output()
        rep = sess.validate(out)
        res["validation_checks"] = len(rep.checks)
        if rep.warnings:
            res["notes"] += [f"warning: {w}" for w in rep.warnings]
        if not rep.ok:
            res["status"] = "fail"
            res["notes"] += [f"validation: {e}" for e in rep.errors[:5]]
        merged = load_workbook(out, "merged")
        got1 = merged.sheet(s1).cells.get(parse_ref(r1))
        got2 = merged.sheet(s2).cells.get(parse_ref(r2))
        if not (got1 and got1.value == int(OURS_VALUE) and got2 and got2.value == int(THEIRS_VALUE)):
            res["status"] = "fail"
            res["notes"].append(f"edits missing: {s1}!{r1}={got1 and got1.value}, {s2}!{r2}={got2 and got2.value}")
        # everything not touched by the merge must be byte-identical to ours
        po, pm = read_parts(ours), read_parts(out)
        allowed = {p2, "[Content_Types].xml", "xl/workbook.xml", "xl/_rels/workbook.xml.rels", "xl/calcChain.xml",
                   "xl/styles.xml", "xl/sharedStrings.xml"}
        changed = sorted(n for n in set(po) | set(pm) if po.get(n) != pm.get(n) and n not in allowed)
        if changed:
            res["status"] = "fail"
            res["notes"].append(f"unexpected part changes: {changed[:6]}")
        lost = sorted(set(po) - set(pm) - {"xl/calcChain.xml"})
        if lost:
            res["status"] = "fail"
            res["notes"].append(f"parts lost: {lost[:6]}")
    # same cell edited differently -> exactly one conflict
    theirs_c = patch(data, p1, r1, THEIRS_CONFLICT)
    sess2 = plugin.merge(data, ours, theirs_c, path.name)
    kinds = [c.category for c in sess2.conflicts]
    if kinds != ["cell_value"]:
        res["status"] = "fail"
        res["notes"].append(f"same-cell edit: expected one cell_value conflict, got {kinds}")
    res["seconds"] = round(time.time() - t0, 2)
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--libreoffice", action="store_true", help="also verify merged output with LibreOffice")
    ap.add_argument("--json", help="write the detailed report here")
    ap.add_argument("--strict", action="store_true", help="fail unless every file is fully checked (no rejections)")
    a = ap.parse_args(argv)
    files = sorted(p for p in Path(a.folder).iterdir()
                   if p.suffix.lower() in (".xlsx", ".xlsm", ".xls", ".xlsb") and not p.name.startswith("~$"))
    results = []
    for p in files:
        try:
            r = check_file(p, a.libreoffice)
        except Exception as exc:  # noqa: BLE001
            r = {"file": p.name, "status": "crash", "error": f"{exc!r}",
                 "trace": traceback.format_exc(limit=4)}
        results.append(r)
        extra = r.get("error") or "; ".join(r.get("notes", []))[:160]
        print(f"{r['status']:<8} {p.name:<22} {r.get('generator', ''):<28} "
              f"{r.get('cells', ''):>7} cells {r.get('seconds', '')}s  {extra}")
    summary: dict[str, int] = {}
    for r in results:
        summary[r["status"]] = summary.get(r["status"], 0) + 1
    print("summary:", summary)
    if a.json:
        Path(a.json).write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    good = ("ok",) if a.strict else ("ok", "rejected")
    return 0 if results and all(r["status"] in good for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
