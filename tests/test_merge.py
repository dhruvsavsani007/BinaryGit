"""Three-way merge scenarios (file level)."""

import pytest
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Font, PatternFill
from openpyxl.workbook.defined_name import DefinedName

import factory
from binarygit.formats.excel.plugin import ExcelPlugin
from binarygit.formats.excel.parser import load_workbook

P = ExcelPlugin()


def merge(mo, mt, builder=factory.build, **kw):
    base = builder(**kw)
    ours = builder(mo, **kw)
    theirs = builder(mt, **kw)
    return P.merge(base, ours, theirs, "book.xlsx")


def output(sess):
    data = sess.build_output()
    rep = sess.validate(data)
    assert rep.ok, rep.errors
    return data


def cats(sess):
    return sorted(c.category for c in sess.conflicts)


# --- the two canonical examples from the specification ----------------------

def test_independent_cells_merge_automatically():
    s = merge(lambda wb: wb["Sheet1"].__setitem__("A1", 100),
              lambda wb: wb["Sheet1"].__setitem__("B1", 200), factory.simple)
    assert s.conflicts == []
    wb = factory.load(output(s))
    assert wb["Sheet1"]["A1"].value == 100
    assert wb["Sheet1"]["B1"].value == 200


def test_same_cell_conflict_and_resolutions():
    s = merge(lambda wb: wb["Sheet1"].__setitem__("A1", 100),
              lambda wb: wb["Sheet1"].__setitem__("A1", 200), factory.simple)
    assert len(s.conflicts) == 1
    c = s.conflicts[0]
    assert (c.category, c.sheet, c.ref, c.base, c.ours, c.theirs) == ("cell_value", "Sheet1", "A1", 1, 100, 200)
    with pytest.raises(ValueError):
        s.build_output()                       # unresolved -> refused
    for choice, manual, expected in (("ours", None, 100), ("theirs", None, 200), ("base", None, 1),
                                     ("manual", "150", 150), ("manual", "=B1*3", "=B1*3"), ("manual", "text", "text")):
        s.resolve(c.id, choice, manual)
        assert factory.load(output(s))["Sheet1"]["A1"].value == expected


# --- formulas ---------------------------------------------------------------

def test_conflicting_formulas():
    s = merge(lambda wb: wb["Sales"].__setitem__("D3", "=B3*2"),
              lambda wb: wb["Sales"].__setitem__("D3", "=C3*2"))
    assert cats(s) == ["formula"]
    c = s.conflicts[0]
    assert (c.base, c.ours, c.theirs) == ("=B3+C3", "=B3*2", "=C3*2")
    s.resolve(c.id, "theirs")
    assert factory.load(output(s))["Sales"]["D3"].value == "=C3*2"


def test_formula_vs_value_on_different_cells_merges():
    s = merge(lambda wb: wb["Sales"].__setitem__("D3", "=B3*2"),
              lambda wb: wb["Sales"].__setitem__("D4", 42))
    assert not s.conflicts
    ws = factory.load(output(s))["Sales"]
    assert ws["D3"].value == "=B3*2" and ws["D4"].value == 42


# --- sheets -----------------------------------------------------------------

def test_sheet_added_on_one_side_deleted_unchanged_on_other():
    def mo(wb):
        wb.create_sheet("Forecast")["A1"] = "next year"

    def mt(wb):
        del wb["Notes"]
    s = merge(mo, mt)
    assert not s.conflicts
    wb = factory.load(output(s))
    assert wb.sheetnames == ["Sales", "Summary", "Forecast"]
    assert wb["Forecast"]["A1"].value == "next year"


def test_sheet_added_by_theirs_is_transplanted():
    def mt(wb):
        ws = wb.create_sheet("Theirs")
        ws["A1"] = "from theirs"
        ws["A1"].font = Font(bold=True, color="FF00AA00")
    s = merge(None, mt)
    wb = factory.load(output(s))
    assert wb["Theirs"]["A1"].value == "from theirs"
    assert wb["Theirs"]["A1"].font.b and wb["Theirs"]["A1"].font.color.rgb == "FF00AA00"


def test_delete_vs_modify_conflict():
    s = merge(lambda wb: wb["Notes"].__setitem__("B2", "edited"), lambda wb: wb.remove(wb["Notes"]))
    assert cats(s) == ["sheet_delete_modify"]
    c = s.conflicts[0]
    s.resolve(c.id, "ours")
    assert "Notes" in factory.load(output(s)).sheetnames
    s.resolve(c.id, "theirs")
    assert "Notes" not in factory.load(output(s)).sheetnames


def test_concurrent_sheet_rename():
    def mo(wb):
        wb["Summary"].title = "Overview"

    def mt(wb):
        wb["Summary"].title = "Totals"
    s = merge(mo, mt)
    assert cats(s) == ["sheet_rename"]
    s.resolve(s.conflicts[0].id, "manual", "Dashboard")
    assert "Dashboard" in factory.load(output(s)).sheetnames


def test_rename_propagates_into_other_branch_formulas():
    def mo(wb):
        wb["Notes"]["A5"] = "=Summary!B1*2"

    def mt(wb):
        wb["Summary"].title = "Overview"
    s = merge(mo, mt)
    assert not s.conflicts
    wb = factory.load(output(s))
    assert wb["Notes"]["A5"].value == "=Overview!B1*2"
    assert "Overview" in wb.sheetnames


def test_sheet_order_conflict():
    def mo(wb):
        wb.move_sheet("Notes", -2)

    def mt(wb):
        wb.move_sheet("Sales", 2)
    s = merge(mo, mt)
    assert "sheet_order" in cats(s)
    s.resolve(next(c.id for c in s.conflicts if c.category == "sheet_order"), "theirs")
    assert factory.load(output(s)).sheetnames == ["Summary", "Notes", "Sales"]


def test_both_add_same_sheet_name_cells_merged():
    def mo(wb):
        ws = wb.create_sheet("New")
        ws["A1"] = "same"
        ws["B1"] = "ours"

    def mt(wb):
        ws = wb.create_sheet("New")
        ws["A1"] = "same"
        ws["C1"] = "theirs"
    s = merge(mo, mt)
    assert not s.conflicts
    ws = factory.load(output(s))["New"]
    assert (ws["A1"].value, ws["B1"].value, ws["C1"].value) == ("same", "ours", "theirs")


# --- formatting ----------------------------------------------------------

def test_value_and_format_on_same_cell_combine():
    def mo(wb):
        wb["Sales"]["B3"] = 999

    def mt(wb):
        wb["Sales"]["B3"].font = Font(bold=True)
        wb["Sales"]["B3"].fill = PatternFill("solid", fgColor="FFFF00")
    s = merge(mo, mt)
    assert not s.conflicts
    c = factory.load(output(s))["Sales"]["B3"]
    assert c.value == 999 and c.font.b and c.fill.fgColor.rgb.endswith("FFFF00")


def test_conflicting_formatting():
    s = merge(lambda wb: setattr(wb["Sales"]["A2"], "font", Font(color="FFFF0000")),
              lambda wb: setattr(wb["Sales"]["A2"], "font", Font(color="FF0000FF")))
    assert cats(s) == ["format"]
    s.resolve(s.conflicts[0].id, "theirs")
    assert factory.load(output(s))["Sales"]["A2"].font.color.rgb == "FF0000FF"


def test_number_format_from_theirs():
    s = merge(None, lambda wb: setattr(wb["Sales"]["C5"], "number_format", "0.0%"))
    assert factory.load(output(s))["Sales"]["C5"].number_format == "0.0%"


# --- rows / columns --------------------------------------------------------

def test_theirs_inserts_rows_ours_edits_cells():
    def mo(wb):
        wb["Sales"]["B5"] = 7777
        wb["Sales"]["E5"] = "=B5*2"

    def mt(wb):
        wb["Sales"].insert_rows(3, 2)
        wb["Sales"]["A3"] = "New region"
    s = merge(mo, mt)
    assert not s.conflicts, [c.description for c in s.conflicts]
    ws = factory.load(output(s))["Sales"]
    assert ws["A3"].value == "New region"
    assert ws["B7"].value == 7777               # moved down by 2
    assert ws["E7"].value == "=B7*2"            # and its references adjusted
    assert ws["A7"].value == "West"


def test_ours_deletes_row_theirs_edits_other_row():
    def mo(wb):
        wb["Sales"].delete_rows(3)

    def mt(wb):
        wb["Sales"]["B8"] = 1234
    s = merge(mo, mt)
    assert not s.conflicts
    ws = factory.load(output(s))["Sales"]
    assert ws["B7"].value == 1234


def test_delete_row_vs_modify_cell_in_that_row_conflicts():
    s = merge(lambda wb: wb["Sales"].delete_rows(3), lambda wb: wb["Sales"].__setitem__("B3", 1))
    assert cats(s) == ["structure"]
    s.resolve(s.conflicts[0].id, "ours")
    output(s)


def test_insert_on_one_side_delete_on_other_merges():
    # Excel-like edits (formulas adjusted); see test_phase2_structure.py for more
    s = merge(lambda wb: factory.excel_insert_rows(wb, "Sales", 3),
              lambda wb: factory.excel_delete_rows(wb, "Sales", 6))
    assert not s.conflicts, [c.description for c in s.conflicts]
    ws = factory.load(output(s))["Sales"]
    assert ws.max_row == 12 and ws["A12"].value == "Total"


def test_same_place_insertions_conflict_and_resolve_to_one_sheet():
    def ins(text):
        def m(wb):
            factory.excel_insert_rows(wb, "Sales", 3)
            wb["Sales"]["A3"] = text
        return m
    s = merge(ins("ours"), ins("theirs"))
    assert cats(s) == ["structure"]
    s.resolve(s.conflicts[0].id, "theirs")
    assert factory.load(output(s))["Sales"]["A3"].value == "theirs"


def test_both_append_rows_at_end_merge_cellwise():
    def mo(wb):
        wb["Notes"]["A10"] = "ours line"

    def mt(wb):
        wb["Notes"]["A11"] = "theirs line"
    s = merge(mo, mt)
    assert not s.conflicts
    ws = factory.load(output(s))["Notes"]
    assert (ws["A10"].value, ws["A11"].value) == ("ours line", "theirs line")


def test_hidden_rows_and_column_widths():
    def mo(wb):
        wb["Sales"].row_dimensions[4].hidden = True

    def mt(wb):
        wb["Sales"].column_dimensions["B"].width = 30
    s = merge(mo, mt)
    assert not s.conflicts
    ws = factory.load(output(s))["Sales"]
    assert ws.row_dimensions[4].hidden
    assert ws.column_dimensions["B"].width == 30


# --- sheet-level collections & workbook metadata ----------------------------

def test_merged_cells_cf_dv_named_ranges_from_both_sides():
    def mo(wb):
        wb["Summary"].merge_cells("A6:B6")
        wb.defined_names["OursName"] = DefinedName("OursName", attr_text="Sales!$A$1")

    def mt(wb):
        wb["Sales"].conditional_formatting.add("B2:B11", CellIsRule(operator="lessThan", formula=["105"],
                                                                    fill=PatternFill("solid", fgColor="00FF00")))
        wb.defined_names["TheirsName"] = DefinedName("TheirsName", attr_text="Sales!$B$1")
    s = merge(mo, mt)
    assert not s.conflicts
    data = output(s)
    wb = load_workbook(data)
    assert "A6:B6" in wb.sheet("Summary").merged
    assert "B2:B11" in wb.sheet("Sales").cond_formats and "D2:D11" in wb.sheet("Sales").cond_formats
    names = {k[0] for k in wb.names}
    assert {"oursname", "theirsname", "salestotal"} <= names


def test_named_range_conflict():
    def mo(wb):
        wb.defined_names["SalesTotal"].attr_text = "Sales!$D$1"

    def mt(wb):
        wb.defined_names["SalesTotal"].attr_text = "Sales!$D$2"
    s = merge(mo, mt)
    assert cats(s) == ["defined_name"]
    s.resolve(s.conflicts[0].id, "theirs")
    assert load_workbook(output(s)).names[("salestotal", None)].value == "Sales!$D$2"


def test_overlapping_merged_ranges_conflict():
    s = merge(lambda wb: wb["Summary"].merge_cells("A8:C8"), lambda wb: wb["Summary"].merge_cells("B8:D8"))
    assert cats(s) == ["merged_cells"]


def test_conditional_format_conflict_same_range():
    def rule(color):
        return lambda wb: wb["Sales"].conditional_formatting.add(
            "C2:C11", CellIsRule(operator="greaterThan", formula=["1"], fill=PatternFill("solid", fgColor=color)))
    s = merge(rule("FF0000"), rule("0000FF"))
    assert cats(s) == ["conditional_format"]


def test_workbook_metadata_conflict():
    def mo(wb):
        wb.properties.title = "Ours title"

    def mt(wb):
        wb.properties.title = "Theirs title"
    s = merge(mo, mt)
    assert cats(s) == ["workbook_metadata"]


def test_sheet_protection_from_theirs():
    s = merge(None, lambda wb: setattr(wb["Notes"].protection, "sheet", True))
    assert load_workbook(output(s)).sheet("Notes").protection


# --- feature preservation -------------------------------------------------

def test_charts_images_tables_preserved():
    s = merge(lambda wb: wb["Sales"].__setitem__("B3", 1), lambda wb: wb["Sales"].__setitem__("C4", 2),
              chart=True, image=True, table=True)
    assert not s.conflicts
    data = output(s)
    names = factory.part_names(data)
    assert any("charts/chart" in n for n in names)
    assert any("media/" in n for n in names)
    assert any("tables/table" in n for n in names)
    wb = load_workbook(data)
    assert wb.features["charts"] == 1 and wb.features["images"] == 1 and wb.features["tables"] == 1


def test_chart_added_by_theirs_is_carried_over():
    base = factory.build()
    ours = factory.build(lambda wb: wb["Notes"].__setitem__("A2", "ours"))
    theirs = factory.build(chart=True)
    s = P.merge(base, ours, theirs, "b.xlsx")
    assert not s.conflicts
    data = output(s)
    assert any("charts/chart" in n for n in factory.part_names(data))
    assert factory.load(data)["Notes"]["A2"].value == "ours"


def test_macros_preserved_and_never_executed():
    base = factory.add_vba(factory.build())
    ours = factory.add_vba(factory.build(lambda wb: wb["Sales"].__setitem__("B3", 5)))
    theirs = factory.add_vba(factory.build(lambda wb: wb["Sales"].__setitem__("B4", 6)))
    s = P.merge(base, ours, theirs, "book.xlsm")
    assert not s.conflicts
    assert any("macros" in w.lower() for w in s.warnings)
    data = output(s)
    assert factory.read_part(data, "xl/vbaProject.bin") == factory.VBA_PAYLOAD
    assert load_workbook(data).fmt == "xlsm"


def test_macro_changed_on_both_sides_is_a_part_conflict():
    base = factory.add_vba(factory.build(), b"base-vba")
    ours = factory.add_vba(factory.build(), b"ours-vba")
    theirs = factory.add_vba(factory.build(), b"theirs-vba")
    s = P.merge(base, ours, theirs, "book.xlsm")
    assert cats(s) == ["part"]
    s.resolve(s.conflicts[0].id, "theirs")
    assert factory.read_part(output(s), "xl/vbaProject.bin") == b"theirs-vba"


def test_excel_namespaces_and_extensions_survive():
    base = factory.add_ext(factory.build())
    ours = factory.add_ext(factory.build(lambda wb: wb["Sales"].__setitem__("B3", 5)))
    theirs = factory.add_ext(factory.build(lambda wb: wb["Sales"].__setitem__("B4", 6)))
    s = P.merge(base, ours, theirs, "b.xlsx")
    data = output(s)
    x = factory.read_part(data, "xl/worksheets/sheet1.xml").decode()
    assert 'mc:Ignorable="x14ac"' in x and 'xmlns:x14ac=' in x
    assert "x14ac:dyDescent" in x
    assert "<extLst>" in x and "x14:dataValidations" in x


def test_unchanged_parts_are_byte_identical():
    s = merge(None, lambda wb: wb["Sales"].__setitem__("B3", 5), chart=True)
    data = output(s)
    ours = factory.build(chart=True)
    for part in ("xl/charts/chart1.xml", "xl/worksheets/sheet2.xml", "xl/theme/theme1.xml"):
        assert factory.read_part(data, part) == factory.read_part(ours, part), part


def test_whole_file_choice():
    s = merge(lambda wb: wb["Sheet1"].__setitem__("A1", 100),
              lambda wb: wb["Sheet1"].__setitem__("A1", 200), factory.simple)
    s.use_whole_file("theirs")
    assert factory.load(s.build_output())["Sheet1"]["A1"].value == 200


def test_resolve_category():
    def mo(wb):
        wb["Sheet1"]["A1"] = 100
        wb["Sheet1"]["A2"] = 100

    def mt(wb):
        wb["Sheet1"]["A1"] = 200
        wb["Sheet1"]["A2"] = 200
    s = merge(mo, mt, factory.simple)
    assert s.resolve_category("cell_value", "theirs") == 2
    ws = factory.load(output(s))["Sheet1"]
    assert (ws["A1"].value, ws["A2"].value) == (200, 200)


def test_missing_base_add_add():
    ours = factory.simple(lambda wb: wb["Sheet1"].__setitem__("D1", "o"))
    theirs = factory.simple(lambda wb: wb["Sheet1"].__setitem__("E1", "t"))
    s = P.merge(None, ours, theirs, "new.xlsx")
    assert not s.conflicts
    ws = factory.load(output(s))["Sheet1"]
    assert (ws["D1"].value, ws["E1"].value) == ("o", "t")


def test_validation_detects_tampered_output():
    s = merge(None, lambda wb: wb["Sheet1"].__setitem__("B1", 200), factory.simple)
    data = s.build_output()
    bad = factory.rewrite(data, lambda parts: parts.pop("xl/styles.xml"))
    rep = s.validate(bad)
    assert not rep.ok


def test_untouched_sheet_with_valueless_cells_stays_byte_identical():
    """Regression (real Excel files): Excel writes value-less cells such as
    <c r="V2" s="1"/>; they must not cause an untouched sheet to be rewritten."""
    def excel_like(data):
        def fn(parts):
            x = parts["xl/worksheets/sheet3.xml"].decode()          # "Notes" sheet
            x = x.replace('<c r="A1" t="s"><v>', '<c r="A1" t="s"><v>', 1)
            x = x.replace("</row>", '<c r="V1" s="1"/><c r="W1"/></row>', 1)
            parts["xl/worksheets/sheet3.xml"] = x.encode()
        return factory.rewrite(data, fn)
    base = excel_like(factory.build())
    ours = excel_like(factory.build(lambda wb: wb["Sales"].__setitem__("B3", 1)))
    theirs = excel_like(factory.build(lambda wb: wb["Sales"].__setitem__("C4", 2)))
    s = P.merge(base, ours, theirs, "b.xlsx")
    data = output(s)
    assert factory.read_part(data, "xl/worksheets/sheet3.xml") == factory.read_part(ours, "xl/worksheets/sheet3.xml")
