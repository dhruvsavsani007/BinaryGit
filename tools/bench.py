"""Performance benchmark for the Excel engine.

    python tools/bench.py [--profile] [--rows N] [file.xlsx ...]

Without files it generates a synthetic workbook (N rows x 6 columns, with
formulas) and runs a three-way merge where ours inserts rows and theirs edits
a block of cells.  With files, each real workbook is merged against itself
with two cell edits (like tools/corpus_check.py).  Timings are printed per
stage: parse (x3), merge, write, validate.
"""

from __future__ import annotations

import argparse
import cProfile
import io
import pstats
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from binarygit.formats.excel.merge import ExcelMergeSession  # noqa: E402
from binarygit.formats.excel.parser import load_workbook  # noqa: E402


def synthetic(rows: int, sheets: int = 1):
    import openpyxl

    def make(mod=None):
        wb = openpyxl.Workbook()
        for k in range(sheets):
            ws = wb.active if k == 0 else wb.create_sheet()
            ws.title = "Big" if k == 0 else f"Big{k + 1}"
            for r in range(1, rows + 1):
                ws.append([f"row{r}", r, r * 1.5, f"=B{r}*C{r}", "text", r % 7])
        if mod:
            mod(wb)
        b = io.BytesIO()
        wb.save(b)
        return b.getvalue()

    base = make()
    ours = make(lambda wb: wb["Big"].insert_rows(100, 3))
    theirs = make(lambda wb: [wb["Big"].__setitem__(f"B{r}", -r) for r in range(rows // 4, rows // 4 + 100)])
    return "synthetic", base, ours, theirs


def real(path: Path):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import corpus_check as cc
    data = path.read_bytes()
    wb = load_workbook(data)
    cells = cc.numeric_cells(wb, data)
    (_s1, p1, r1), (_s2, p2, r2) = cells[0], cells[-1]
    return path.name, data, cc.patch(data, p1, r1, cc.OURS_VALUE), cc.patch(data, p2, r2, cc.THEIRS_VALUE)


def run(name, base, ours, theirs):
    t = {}
    t0 = time.perf_counter()
    b = load_workbook(base, "base")
    o = load_workbook(ours, "ours")
    th = load_workbook(theirs, "theirs")
    t["parse x3"] = time.perf_counter() - t0
    t0 = time.perf_counter()
    s = ExcelMergeSession(b, o, th, name)
    t["merge"] = time.perf_counter() - t0
    t0 = time.perf_counter()
    out = s.build_output()
    t["write"] = time.perf_counter() - t0
    t0 = time.perf_counter()
    rep = s.validate(out)
    t["validate"] = time.perf_counter() - t0
    cells = sum(len(x.cells) for x in b.sheets)
    total = sum(t.values())
    print(f"{name}: {cells} cells, {len(s.conflicts)} conflicts, valid={rep.ok}  "
          + "  ".join(f"{k}={v:.2f}s" for k, v in t.items()) + f"  total={total:.2f}s")
    return total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    ap.add_argument("--rows", type=int, default=20000)
    ap.add_argument("--sheets", type=int, default=1, help="synthetic: number of sheets")
    ap.add_argument("--profile", action="store_true")
    a = ap.parse_args()
    cases = [real(Path(f)) for f in a.files] or [synthetic(a.rows, a.sheets)]
    for case in cases:
        if a.profile:
            pr = cProfile.Profile()
            pr.enable()
            run(*case)
            pr.disable()
            pstats.Stats(pr).sort_stats("tottime").print_stats(22)
        else:
            run(*case)


if __name__ == "__main__":
    main()
