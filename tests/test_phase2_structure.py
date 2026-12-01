"""Phase 2: both branches change rows/columns (#4) and ranges move with
inserted rows (#3).  Structural edits are made the way Excel makes them
(formulas, names, CF, DV and merged ranges are adjusted)."""

from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

import factory
from binarygit.formats.excel.parser import load_workbook
from binarygit.formats.excel.plugin import ExcelPlugin

P = ExcelPlugin()
X = factory


def merge(mo, mt):
    return P.merge(factory.build(), factory.build(mo), factory.build(mt), "b.xlsx")


def output(s):
    data = s.build_output()
    rep = s.validate(data)
    assert rep.ok, rep.errors
    return data


def col_a(ws, rows):
    return [ws.cell(r, 1).value for r in rows]


def test_ours_inserts_theirs_deletes_rows_merge_cleanly():
    def mo(wb):
        X.excel_insert_rows(wb, "Sales", 3)
        wb["Sales"]["A3"] = "Inserted"
        wb["Sales"]["B3"] = 1

    def mt(wb):
        X.excel_delete_rows(wb, "Sales", 8)          # removes "Metro"
        wb["Sales"]["B4"] = 4444                     # edit on theirs (base row 4)
    s = merge(mo, mt)
    assert not s.conflicts, [c.description for c in s.conflicts]
    ws = factory.load(output(s))["Sales"]
    assert col_a(ws, range(1, 13)) == ["Region", "North", "Inserted", "South", "East", "West", "Central",
                                       "Islands", "Rural", "Coast", "Hills", "Total"]
    assert ws["B5"].value == 4444                    # theirs' edit moved down by ours' insertion
    assert ws["D5"].value == "=B5+C5"
    assert ws["B12"].value == "=SUM(B2:B11)"         # +1 inserted, -1 deleted
    assert factory.load(output(s))["Summary"]["B1"].value == "=Sales!D12"


def test_both_insert_rows_at_different_places():
    def mo(wb):
        X.excel_insert_rows(wb, "Sales", 3)
        wb["Sales"]["A3"] = "Ours new"

    def mt(wb):
        X.excel_insert_rows(wb, "Sales", 9)
        wb["Sales"]["A9"] = "Theirs new"
        wb["Sales"]["C10"] = 999                     # edit on the row below theirs' insertion (base row 9)
    s = merge(mo, mt)
    assert not s.conflicts, [c.description for c in s.conflicts]
    data = output(s)
    ws = factory.load(data)["Sales"]
    assert ws["A3"].value == "Ours new"
    assert ws["A10"].value == "Theirs new"
    assert ws["A11"].value == "Rural" and ws["C11"].value == 999
    assert ws["A14"].value == "Total" and ws["B14"].value == "=SUM(B2:B13)"
    assert ws["D11"].value == "=B11+C11"
    wb = load_workbook(data)
    assert wb.names[("salestotal", None)].value == "Sales!$D$14"
    assert "D2:D13" in wb.sheet("Sales").cond_formats


def test_both_insert_different_rows_at_same_place_conflicts():
    def mo(wb):
        X.excel_insert_rows(wb, "Sales", 3)
        wb["Sales"]["A3"] = "Ours"

    def mt(wb):
        X.excel_insert_rows(wb, "Sales", 3)
        wb["Sales"]["A3"] = "Theirs"
    s = merge(mo, mt)
    assert [c.category for c in s.conflicts] == ["structure"]


def test_both_insert_identical_rows_at_same_place():
    def ins(wb):
        X.excel_insert_rows(wb, "Sales", 3)
        wb["Sales"]["A3"] = "Same row"
        wb["Sales"]["B3"] = 5

    def mo(wb):
        ins(wb)
        wb["Notes"]["A5"] = "ours"
    s = merge(mo, ins)
    assert not s.conflicts
    ws = factory.load(output(s))["Sales"]
    assert ws["A3"].value == "Same row" and ws["A4"].value == "South"


def test_ranges_from_other_branch_move_with_inserted_rows():
    def mo(wb):
        X.excel_insert_rows(wb, "Sales", 2, 2)

    def mt(wb):
        ws = wb["Sales"]
        ws.conditional_formatting.add("C2:C11", CellIsRule(operator="lessThan", formula=["C2"],
                                                           fill=PatternFill("solid", fgColor="00FF00")))
        dv = DataValidation(type="list", formula1='"North,South"')
        dv.add("A2:A11")
        ws.add_data_validation(dv)
        ws.merge_cells("E2:E3")
    s = merge(mo, mt)
    assert not s.conflicts, [c.description for c in s.conflicts]
    sheet = load_workbook(output(s)).sheet("Sales")
    assert "C4:C13" in sheet.cond_formats                       # theirs' new rule, shifted by 2
    assert "C4" in sheet.cond_formats["C4:C13"].desc            # ...including its formula
    assert "D4:D13" in sheet.cond_formats                       # base rule, shifted by ours
    assert "A4:A13" in sheet.validations and "B4:C13" in sheet.validations
    assert "E4:E5" in sheet.merged


def test_columns_on_one_side_rows_on_the_other():
    def mo(wb):
        X.excel_insert_cols(wb, "Sales", 2)
        wb["Sales"]["B1"] = "Q0"

    def mt(wb):
        X.excel_insert_rows(wb, "Sales", 5)
        wb["Sales"]["A5"] = "New region"
    s = merge(mo, mt)
    assert not s.conflicts, [c.description for c in s.conflicts]
    ws = factory.load(output(s))["Sales"]
    assert ws["B1"].value == "Q0" and ws["A5"].value == "New region"
    assert ws["E3"].value == "=C3+D3"                           # base D3 =B3+C3 -> one column right
    assert ws["E7"].value == "=C7+D7"                           # base D6 -> one row down, one column right


def test_delete_row_vs_edit_in_that_row_still_conflicts():
    def mo(wb):
        X.excel_insert_rows(wb, "Sales", 2)

    def mt(wb):
        X.excel_delete_rows(wb, "Sales", 5)
    s = merge(lambda wb: (mo(wb), wb["Sales"].__setitem__("B6", 1)), mt)   # ours edits base row 5
    assert [c.category for c in s.conflicts] == ["structure"]
