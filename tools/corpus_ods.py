"""Regression harness for row / column alignment in .ods merges.

    python tools/corpus_ods.py [--strict] [--keep DIR] DIR_OR_FILES...

Edits are made by LibreOffice itself (tools/lo_edit.py, run with
LibreOffice's Python), so its own formula updates are part of the test.  For
each spreadsheet and scenario:

    ours      rows (or columns) inserted / deleted, plus a value
    theirs    values and new formulas below / right of ours' change
    expected  LibreOffice applying ours' edits, then theirs' at the moved positions

The merge must be clean and valid; after LibreOffice recalculates it, every
cell value and formula must equal the expected file's.  Files are only read.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from binarygit.core.registry import find_plugin  # noqa: E402
from binarygit.formats.excel.external import find_soffice  # noqa: E402
from binarygit.formats.excel.refs import col_letter  # noqa: E402
from binarygit.formats.odf import OdfPackage, sheet_grids  # noqa: E402

HERE = Path(__file__).resolve().parent


def lo_python(soffice: str) -> str:
    """LibreOffice's own Python (Windows, macOS), or the system Python 3 with
    the ``uno`` module (Linux packages: python3-uno)."""
    p = Path(soffice).resolve().with_name("python.exe" if sys.platform == "win32" else "python")
    if p.exists():
        return str(p)
    for cand in ("/usr/bin/python3", shutil.which("python3")):   # the system Python, not a CI tool cache one
        if sys.platform != "win32" and cand and Path(cand).exists():
            return cand
    raise SystemExit(f"LibreOffice's Python not found next to {soffice}")


def run_jobs(soffice: str, jobs: list[dict], work: Path) -> set[str]:
    """Run LibreOffice edit jobs; returns the outputs that were written."""
    if not jobs:
        return set()
    spec = work / f"jobs{len(list(work.glob('jobs*.json')))}.json"
    spec.write_text(json.dumps({"soffice": soffice, "jobs": jobs}), encoding="utf-8")
    subprocess.run([lo_python(soffice), str(HERE / "lo_edit.py"), str(spec)], capture_output=True, text=True,
                   timeout=60 + 20 * len(jobs))
    return {j["out"] for j in jobs if Path(j["out"]).exists()}


# ---- scenarios: (name, ours ops, theirs ops, axis, at, count) - theirs' rows / columns >= at move by count

def _f(col: int, row: int, rcol: int, rrow: int) -> list:
    return ["set", None, col, row, f"={col_letter(rcol + 1)}{rrow + 1}*2"]


def scenarios(n_rows: int, n_cols: int) -> list[tuple]:
    a, b, low = max(1, n_rows // 3), max(2, (2 * n_rows) // 3), n_rows - 1
    right = n_cols                      # first empty column
    return [
        ("rows inserted", [["insert_rows", None, a, 2], ["set", None, 0, a, "OURS-ROW"]],
         [["set", None, 0, low, "THEIRS-VALUE"], _f(right, low, 0, low), _f(right, a, 0, a)], 0, a, 2),
        ("row deleted", [["delete_rows", None, a, 1]],
         [["set", None, 0, low, "THEIRS-VALUE"], _f(right, low, 0, low)], 0, a, -1),
        ("rows inserted on both sides", [["insert_rows", None, a, 1], ["set", None, 0, a, "OURS-ROW"]],
         [["insert_rows", None, b, 1], ["set", None, 0, b, "THEIRS-ROW"], _f(right, b, 0, low)], 0, a, 1),
        ("column inserted", [["insert_cols", None, 1, 1], ["set", None, 1, 0, "OURS-COL"]],
         [["set", None, n_cols - 1, 0, "THEIRS-VALUE"], _f(right, 0, n_cols - 1, 0)], 1, 1, 1),
    ]


def shift(op: list, axis: int, at: int, count: int) -> list:
    op = list(op)
    if op[0] in ("insert_rows", "delete_rows") and axis == 0 and op[2] >= at:
        op[2] += count
    if op[0] in ("insert_cols", "delete_cols") and axis == 1 and op[2] >= at:
        op[2] += count
    if op[0] == "set":
        k = 3 if axis == 0 else 2
        if op[k] >= at:
            op[k] += count
        v = op[4]
        if isinstance(v, str) and v.startswith("="):
            import re
            m = re.fullmatch(r"=([A-Z]+)(\d+)\*2", v)
            if m:
                from binarygit.formats.excel.refs import col_index
                c, r = col_index(m.group(1)) - 1, int(m.group(2)) - 1
                if axis == 0 and r >= at:
                    r += count
                if axis == 1 and c >= at:
                    c += count
                op[4] = f"={col_letter(c + 1)}{r + 1}*2"
    return op


def pick_sheet(data: bytes) -> tuple[int, str, int, int] | None:
    grids = sheet_grids(OdfPackage(data))
    for i, (name, g) in enumerate(grids.items()):
        if not g:
            continue
        n_rows = max(r for r, _ in g)
        n_cols = max(c for _, c in g)
        if n_rows >= 6 and n_cols >= 2:
            return i, name, n_rows, n_cols
    return None


def _norm(v):
    # LibreOffice writes a reference to a deleted cell as [#REF!] when it deletes the cell,
    # and as #REF! after loading such a file again
    return v.replace("[#REF!]", "#REF!") if isinstance(v, str) else v


def compare(merged: bytes, expected: bytes) -> list[str]:
    gm, ge = sheet_grids(OdfPackage(merged)), sheet_grids(OdfPackage(expected))
    gm = {n: {k: _norm(v) for k, v in g.items()} for n, g in gm.items()}
    ge = {n: {k: _norm(v) for k, v in g.items()} for n, g in ge.items()}
    out = []
    for name in ge:
        a, b = gm.get(name, {}), ge[name]
        for k in sorted(set(a) | set(b)):
            if a.get(k) != b.get(k):
                if isinstance(a.get(k), float) and isinstance(b.get(k), float) and abs(a[k] - b[k]) < 1e-9:
                    continue
                out.append(f"{name}!{col_letter(k[1])}{k[0]}: merged {a.get(k)!r}, expected {b.get(k)!r}")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--keep", help="keep the generated versions in this folder")
    a = ap.parse_args()
    soffice = find_soffice()
    if not soffice:
        raise SystemExit("LibreOffice not found")
    files: list[Path] = []
    for p in map(Path, a.paths):
        files += sorted(x for x in p.iterdir() if x.suffix.lower() == ".ods") if p.is_dir() else [p]
    work = Path(a.keep) if a.keep else Path(tempfile.mkdtemp(prefix="bg-ods-"))
    work.mkdir(parents=True, exist_ok=True)
    results: dict[str, list[tuple[str, str]]] = {f.name: [] for f in files}

    # 1. base: a copy LibreOffice has saved (normalised the way it writes)
    jobs = [{"in": str(f), "out": str(work / f"{i}_base.ods"), "ops": []} for i, f in enumerate(files)]
    done = run_jobs(soffice, jobs, work)
    plan = []
    for i, f in enumerate(files):
        base = work / f"{i}_base.ods"
        if str(base) not in done:
            results[f.name].append(("FAIL", "LibreOffice could not open it"))
            continue
        pick = pick_sheet(base.read_bytes())
        if pick is None:
            results[f.name].append(("skip", "no sheet with 6 rows and 2 columns"))
            continue
        sheet, _name, n_rows, n_cols = pick
        for k, (label, ours, theirs, axis, at, count) in enumerate(scenarios(n_rows, n_cols)):
            def fix(ops, sheet=sheet):
                return [[op[0], sheet] + op[2:] for op in ops]
            expected = fix(ours) + [shift(op, axis, at, count) for op in fix(theirs)]
            plan.append((f, i, k, label, base, fix(ours), fix(theirs), expected))

    # 2. ours, theirs and the expected result, all made by LibreOffice
    jobs = []
    for _f, i, k, _label, base, ours, theirs, expected in plan:
        for side, ops in (("ours", ours), ("theirs", theirs), ("expected", expected)):
            jobs.append({"in": str(base), "out": str(work / f"{i}_{k}_{side}.ods"), "ops": ops})
    done = run_jobs(soffice, jobs, work)

    # 3. merge, then let LibreOffice recalculate the merged file
    merged_jobs = []
    pending = []
    for f, i, k, label, base, *_ in plan:
        paths = [work / f"{i}_{k}_{s}.ods" for s in ("ours", "theirs", "expected")]
        if not all(str(p) in done for p in paths):
            results[f.name].append(("skip", f"{label}: LibreOffice could not make the edits (protected sheet?)"))
            continue
        plugin = find_plugin(f.name)
        s = plugin.merge(base.read_bytes(), paths[0].read_bytes(), paths[1].read_bytes(), f.name)
        if s.conflicts:
            c = s.conflicts[0]
            results[f.name].append(("FAIL", f"{label}: {len(s.conflicts)} conflict(s), e.g. {c.ref}: {c.description}"))
            continue
        out = s.build_output()
        rep = s.validate(out)
        if not rep.ok:
            results[f.name].append(("FAIL", f"{label}: validation: {rep.errors[:2]}"))
            continue
        mp = work / f"{i}_{k}_merged.ods"
        mp.write_bytes(out)
        merged_jobs.append({"in": str(mp), "out": str(work / f"{i}_{k}_recalc.ods"), "ops": []})
        pending.append((f, label, work / f"{i}_{k}_recalc.ods", paths[2]))
    done = run_jobs(soffice, merged_jobs, work)
    for f, label, recalc, expected in pending:
        if str(recalc) not in done:
            results[f.name].append(("FAIL", f"{label}: LibreOffice cannot open the merged file"))
            continue
        diffs = compare(recalc.read_bytes(), expected.read_bytes())
        if diffs:
            results[f.name].append(("FAIL", f"{label}: {len(diffs)} cell(s) differ, e.g. {diffs[0]}"))
        else:
            results[f.name].append(("ok", label))

    counts: dict[str, int] = {}
    for name, res in results.items():
        bad = [m for st, m in res if st == "FAIL"]
        skips = [m for st, m in res if st == "skip"]
        st = "FAIL" if bad else "skip" if skips and not any(s == "ok" for s, _ in res) else "ok"
        counts[st] = counts.get(st, 0) + 1
        detail = "; ".join(bad or skips) or f"{len(res)} scenarios"
        print(f"{st:4} {name}: {detail}", flush=True)
    print(counts)
    if not a.keep:
        shutil.rmtree(work, ignore_errors=True)
    sys.exit(1 if counts.get("FAIL") or not files or (a.strict and counts.get("skip")) else 0)


if __name__ == "__main__":
    main()
