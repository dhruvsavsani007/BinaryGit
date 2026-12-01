"""Phase 1: array formulas as one unit (#5) and the LibreOffice check (#6)."""

import pytest
from openpyxl.worksheet.formula import ArrayFormula

import factory
from binarygit.formats.excel.external import find_soffice
from binarygit.formats.excel.parser import load_workbook
from binarygit.formats.excel.plugin import ExcelPlugin

P = ExcelPlugin()


def arr(mod=None):
    def m(wb):
        ws = wb["Sheet1"]
        ws["E1"] = ArrayFormula("E1:E3", "=A1:A3*2")
        if mod:
            mod(wb)
    return factory.simple(m)


def merge(mo, mt, opts=None):
    return P.merge(arr(), arr(mo), arr(mt), "a.xlsx", opts)


def out(s):
    data = s.build_output()
    rep = s.validate(data)
    assert rep.ok, rep.errors
    return data


def array_of(data, ref="E1"):
    c = load_workbook(data).sheet("Sheet1").cells.get(__import__("binarygit.formats.excel.refs", fromlist=["x"]).parse_ref(ref))
    return (c.fkind, c.formula, c.fattrs.get("ref")) if c else None


def test_array_parsed():
    assert array_of(arr()) == ("array", "A1:A3*2", "E1:E3")


def test_unrelated_edit_keeps_array_intact():
    s = merge(lambda wb: wb["Sheet1"].__setitem__("A1", 9), lambda wb: wb["Sheet1"].__setitem__("B5", 1))
    assert not s.conflicts
    assert array_of(out(s)) == ("array", "A1:A3*2", "E1:E3")


def test_one_side_changes_array():
    s = merge(None, lambda wb: wb["Sheet1"].__setitem__("E1", ArrayFormula("E1:E3", "=A1:A3*3")))
    assert not s.conflicts
    assert array_of(out(s)) == ("array", "A1:A3*3", "E1:E3")


def test_both_change_array_one_conflict():
    s = merge(lambda wb: wb["Sheet1"].__setitem__("E1", ArrayFormula("E1:E3", "=A1:A3*4")),
              lambda wb: wb["Sheet1"].__setitem__("E1", ArrayFormula("E1:E3", "=A1:A3*5")))
    assert [(c.category, c.ref) for c in s.conflicts] == [("formula", "E1:E3")]
    assert "{=A1:A3*4}" in s.conflicts[0].ours and "{=A1:A3*5}" in s.conflicts[0].theirs
    s.resolve(s.conflicts[0].id, "theirs")
    assert array_of(out(s)) == ("array", "A1:A3*5", "E1:E3")


def test_value_typed_into_array_vs_array_edit_conflicts_as_unit():
    s = merge(lambda wb: wb["Sheet1"].__setitem__("E1", ArrayFormula("E1:E3", "=A1:A3*4")),
              lambda wb: wb["Sheet1"].__setitem__("E2", 123))
    assert [c.category for c in s.conflicts] == ["formula"]
    assert len(s.conflicts) == 1


def test_array_moves_with_rows_inserted_on_other_side():
    def insert_like_excel(wb):
        # openpyxl does not adjust formulas on insert; do what Excel would do
        ws = wb["Sheet1"]
        ws.insert_rows(1, 2)
        ws["E3"] = ArrayFormula("E3:E5", "=A3:A5*2")
    s = merge(lambda wb: wb["Sheet1"].__setitem__("E1", ArrayFormula("E1:E3", "=A1:A3*7")), insert_like_excel)
    assert not s.conflicts
    assert array_of(out(s), "E3") == ("array", "A3:A5*7", "E3:E5")


# --- LibreOffice check ----------------------------------------------------------

needs_lo = pytest.mark.skipif(find_soffice() is None, reason="LibreOffice not installed")


@needs_lo
def test_libreoffice_check_passes_on_good_merge():
    s = P.merge(factory.build(), factory.build(lambda wb: wb["Sales"].__setitem__("B3", 5)),
                factory.build(lambda wb: wb["Sales"].__setitem__("C4", 6)), "b.xlsx", {"libreoffice": "required"})
    rep = s.validate(s.build_output())
    assert rep.ok, rep.errors
    assert any("LibreOffice" in c for c in rep.checks)
    assert any("No formula evaluates to an error" in c for c in rep.checks)


@needs_lo
def test_libreoffice_flags_formulas_that_become_errors():
    # theirs deletes the row that ours' new formula points at -> #REF! after recalculation
    s = P.merge(factory.simple(), factory.simple(lambda wb: wb["Sheet1"].__setitem__("D1", "=1/0")),
                factory.simple(), "b.xlsx", {"libreoffice": "required"})
    rep = s.validate(s.build_output())
    assert rep.ok          # an error value is a warning, not a failed validation
    assert any("evaluate to an error" in w and "D1" in w for w in rep.warnings)


def test_libreoffice_required_but_missing(monkeypatch):
    import binarygit.formats.excel.external as ext
    monkeypatch.setattr(ext, "find_soffice", lambda explicit=None: None)
    s = P.merge(factory.simple(), factory.simple(), factory.simple(lambda wb: wb["Sheet1"].__setitem__("A1", 2)),
                "b.xlsx", {"libreoffice": "required"})
    rep = s.validate(s.build_output())
    assert not rep.ok and "not found" in rep.errors[-1]
