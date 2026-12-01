from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Font, PatternFill
from openpyxl.workbook.defined_name import DefinedName

import factory
from binarygit.formats.excel.plugin import ExcelPlugin

P = ExcelPlugin()


def diff(mod, **kw):
    return P.diff(factory.build(**kw), factory.build(mod, **kw), "book.xlsx")


def kinds(fd):
    return [c.kind for c in fd.changes]


def by_kind(fd, kind):
    return [c for c in fd.changes if c.kind == kind]


def test_identical():
    fd = P.diff(factory.build(), factory.build(), "b.xlsx")
    assert fd.identical, [c.description for c in fd.changes]


def test_value_formula_and_hardcode_changes():
    def m(wb):
        ws = wb["Sales"]
        ws["B3"] = 555                 # value
        ws["D4"] = "=B4*2"             # formula change
        ws["D5"] = 999                 # formula replaced by hard-coded value
        ws["A20"] = "new"              # added
        ws["A2"] = None                # deleted
        ws["C6"] = "=Summary!B1"       # value -> formula (cross sheet)
    fd = diff(m)
    assert by_kind(fd, "value_changed")[0].ref == "B3"
    f = by_kind(fd, "formula_changed")[0]
    assert (f.ref, f.old, f.new) == ("D4", "=B4+C4", "=B4*2")
    h = by_kind(fd, "formula_to_value")[0]
    assert h.ref == "D5" and h.detail["hardcoded"]
    assert by_kind(fd, "cell_added")[0].ref == "A20"
    assert by_kind(fd, "cell_deleted")[0].ref == "A2"
    v2f = by_kind(fd, "value_to_formula")[0]
    assert v2f.ref == "C6" and v2f.category == "formula"


def test_formatting_and_number_format():
    def m(wb):
        ws = wb["Sales"]
        ws["A3"].font = Font(italic=True, color="FF0000FF")
        ws["A4"].fill = PatternFill("solid", fgColor="FFFF00")
        ws["B2"].number_format = "0%"
    fd = diff(m)
    fmts = {c.ref: c for c in by_kind(fd, "cell_format")}
    assert "font" in fmts["A3"].detail["groups"]
    assert "fill" in fmts["A4"].detail["groups"]
    nf = by_kind(fd, "number_format")[0]
    assert (nf.ref, nf.old, nf.new) == ("B2", "#,##0.00", "0%")
    assert all(c.category == "format" for c in fd.changes)


def test_sheet_add_delete_rename_order():
    def m(wb):
        wb["Summary"].title = "Overview"
        del wb["Notes"]
        wb.create_sheet("Extra", 0)["A1"] = 1
    fd = diff(m)
    k = kinds(fd)
    assert "sheet_renamed" in k and "sheet_deleted" in k and "sheet_added" in k
    ren = by_kind(fd, "sheet_renamed")[0]
    assert (ren.old, ren.new) == ("Summary", "Overview")


def test_row_and_column_insertions_detected_structurally():
    def m(wb):
        ws = wb["Sales"]
        ws.insert_rows(4, 2)
        ws["A4"] = "Inserted"
        ws.insert_cols(2)
        ws["B1"] = "Q0"
    fd = diff(m)
    assert [c.ref for c in by_kind(fd, "row_inserted")] == ["4", "5"]
    assert [c.ref for c in by_kind(fd, "column_inserted")] == ["B"]
    # the shifted cells are NOT reported as modifications
    assert len(by_kind(fd, "value_changed")) == 0


def test_rows_deleted():
    def m(wb):
        wb["Sales"].delete_rows(3)
    fd = diff(m)
    assert [c.ref for c in by_kind(fd, "row_deleted")] == ["3"]


def test_sheet_level_features():
    def m(wb):
        ws = wb["Sales"]
        ws.merge_cells("F1:G1")
        ws.conditional_formatting.add("C2:C11", CellIsRule(operator="lessThan", formula=["210"],
                                                           fill=PatternFill("solid", fgColor="C6EFCE")))
        ws.row_dimensions[5].hidden = True
        ws.column_dimensions["C"].hidden = True
        ws.protection.sheet = True
        wb.defined_names["Extra"] = DefinedName("Extra", attr_text="Sales!$A$1")
    fd = diff(m)
    k = kinds(fd)
    for expected in ("merged_cells", "conditional_format", "row_hidden", "column_hidden", "sheet_protection",
                     "defined_name"):
        assert expected in k, expected


def test_data_validation_and_table_change():
    def m(wb):
        dv = wb["Sales"].data_validations.dataValidation[0]
        dv.formula2 = "500"
        wb["Sales"].tables["SalesTable"].ref = "A1:D12"
    fd = diff(m, table=True)
    assert "data_validation" in kinds(fd)
    assert "table" in kinds(fd)


def test_view_payload_alignment():
    def m(wb):
        wb["Sales"].insert_rows(3)
    fd = diff(m)
    sheet = next(s for s in fd.view["sheets"] if s["name"] == "Sales")
    assert [None, 3] in sheet["rows"]
    assert sheet["old_cells"]["A1"]["v"] == "Region"
    assert sheet["new_cells"]["D2"]["f"] == "=B2+C2"


def test_textconv_lines():
    text = P.textconv(factory.build())
    assert '[sheet "Sales"]' in text
    assert "D2 = =B2+C2" in text
    assert "merged A4:C4" in text
    assert "row 3 hidden" in text
