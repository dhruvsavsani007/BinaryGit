"""Phase 9: speed - sheets parsed only when needed, faster validation and cell history."""

import io
import json
import subprocess
import sys

import openpyxl

from binarygit.formats.excel.align import AxisMap, align_sheets
from binarygit.formats.excel.merge import ExcelMergeSession
from binarygit.formats.excel.parser import _MISSING, load_workbook, read_cell


def book(edits=(), insert=None, extra_formula=None) -> bytes:
    wb = openpyxl.Workbook()
    for k in range(3):
        ws = wb.active if k == 0 else wb.create_sheet(f"S{k}")
        if k == 0:
            ws.title = "Main"
        for r in range(1, 31):
            ws.append([f"r{r}", r, f"=B{r}*2"])
    if extra_formula:
        wb["S2"]["E1"] = extra_formula
    if insert:
        wb["Main"].insert_rows(insert, 1)
        wb["Main"][f"A{insert}"] = "new row"
    for sheet, ref, v in edits:
        wb[sheet][ref] = v
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def merge(base, ours, theirs):
    wb_b, wb_o, wb_t = (load_workbook(x, lbl) for x, lbl in ((base, "base"), (ours, "ours"), (theirs, "theirs")))
    return (wb_b, wb_o, wb_t), ExcelMergeSession(wb_b, wb_o, wb_t, "x.xlsx")


def test_sheets_identical_everywhere_are_never_parsed():
    (wb_b, wb_o, wb_t), s = merge(book(), book(insert=5), book(edits=[("Main", "B20", 99)]))
    assert not s.conflicts
    out = s.build_output()
    rep = s.validate(out)
    assert rep.ok, rep.errors
    parsed = sorted((w.label, sh.name) for w in (wb_b, wb_o, wb_t) for sh in w.sheets if sh.loaded)
    assert parsed == [("base", "Main"), ("ours", "Main"), ("theirs", "Main")]
    m = load_workbook(out)
    assert m.sheet("Main").cells[(21, 2)].value == 99            # theirs' edit, moved by ours' row


def test_untouched_sheet_pointing_at_a_moved_sheet_is_still_rewritten():
    base = book(extra_formula="=Main!B10")
    (_, wb_o, _), s = merge(base, book(insert=5, extra_formula="=Main!B11"), book(extra_formula="=Main!B10"))
    out = s.build_output()
    assert s.validate(out).ok
    assert load_workbook(out).sheet("S2").cells[(1, 5)].formula == "Main!B11"
    assert wb_o.sheet("S2").loaded                                   # it had to be checked


def test_read_cell_matches_the_full_parse_and_falls_back_when_it_must():
    data = book(edits=[("Main", "D4", "hello")])
    lazy, full = load_workbook(data), load_workbook(data)
    sh = lazy.sheet("Main")
    for ref in [(4, 4), (3, 3), (1, 1), (500, 2)]:
        got = read_cell(sh, *ref)
        want = full.sheet("Main").cells.get(ref)
        assert (got.content_key() if got else None) == (want.content_key() if want else None)
    assert not sh.loaded
    # a shared formula's text lives in another cell: the fast path declines
    import zipfile
    src, buf = zipfile.ZipFile(io.BytesIO(data)), io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in src.namelist():
            x = src.read(n)
            if n == "xl/worksheets/sheet1.xml":
                x = x.replace(b"<f>B3*2</f>", b'<f t="shared" ref="C3:C4" si="0">B3*2</f>').replace(
                    b"<f>B4*2</f>", b'<f t="shared" si="0"/>')
                assert b'si="0"/>' in x
            z.writestr(n, x)
    shared = load_workbook(buf.getvalue()).sheet("Main")
    assert read_cell(shared, 4, 3) is _MISSING
    assert shared.cells[(4, 3)].formula == "B4*2"                    # the full parse expands it


def test_alignment_maps_survive_the_cache_round_trip():
    from binarygit.services.cellhistory import _pack, _unpack
    old, new = load_workbook(book()), load_workbook(book(insert=5))
    rm, cm = align_sheets(old.sheet("Main").cells, new.sheet("Main").cells)
    assert not rm.is_identity
    back = _unpack(json.loads(json.dumps(_pack(rm))))
    assert all(back.map(i) == rm.map(i) for i in range(1, 40))
    assert all(back.inverse_map(j) == rm.inverse_map(j) for j in range(1, 40))
    assert _unpack(_pack(AxisMap.identity(7, 7))).is_identity


def test_cell_history_uses_and_reuses_the_cache(repo):
    from binarygit.git.repo import GitRepo
    from binarygit.services import cellhistory
    repo.write("b.xlsx", book())
    repo.commit("1")
    repo.write("b.xlsx", book(edits=[("S1", "B2", 5)]))          # other sheet only
    repo.commit("2")
    repo.write("b.xlsx", book(insert=3))
    repo.commit("3")
    repo.write("b.xlsx", book(insert=3, edits=[("Main", "B11", 42)]))
    repo.commit("4")
    r = GitRepo.discover(repo.path)
    first = cellhistory.cell_history(r, "b.xlsx", "Main", "B11", "HEAD")
    cellhistory._CACHE.clear()
    cache = repo.path / ".git" / "binarygit" / "cache" / cellhistory.CACHE_FILE
    assert cache.exists() and json.loads(cache.read_text())
    second = cellhistory.cell_history(r, "b.xlsx", "Main", "B11", "HEAD")
    assert first["entries"] == second["entries"]
    assert [e["kind"] for e in first["entries"]] == ["changed", "moved", "created"]


def test_parallel_independent_reader_reports_errors(monkeypatch):
    from binarygit.formats.excel import validate as V
    out = subprocess.run([sys.executable, "-m", "binarygit", "_openpyxl-check", "null"], input=b"not a zip",
                         capture_output=True, timeout=120)
    assert "error" in json.loads(out.stdout)
    (_, _, _), s = merge(book(), book(edits=[("Main", "B2", 1)]), book(edits=[("Main", "B3", 2)]))
    monkeypatch.setattr(V, "PARALLEL_READ_BYTES", 0)               # always use the second process
    rep = s.validate(s.build_output())
    assert rep.ok and any("1 changed sheet(s) read completely" in c for c in rep.checks), rep.checks
