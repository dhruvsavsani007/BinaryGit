"""Phase 2 (#3): hyperlinks, autofilters and tables are merged individually
and move with rows/columns inserted on the other branch."""

import factory
from binarygit.formats.excel.parser import load_workbook
from binarygit.formats.excel.plugin import ExcelPlugin

P = ExcelPlugin()
X = factory


def merge(mo, mt, **kw):
    return P.merge(factory.build(**kw), factory.build(mo, **kw), factory.build(mt, **kw), "b.xlsx")


def output(s):
    data = s.build_output()
    rep = s.validate(data)
    assert rep.ok, rep.errors
    return data


def cats(s):
    return sorted(c.category for c in s.conflicts)


def test_hyperlink_and_autofilter_move_with_other_branch_rows():
    def mo(wb):
        X.excel_insert_rows(wb, "Sales", 3)

    def mt(wb):
        wb["Sales"]["A5"].hyperlink = "https://example.com/east"
        wb["Sales"].auto_filter.ref = "A1:D11"
    s = merge(mo, mt)
    assert not s.conflicts, [c.description for c in s.conflicts]
    data = output(s)
    sheet = load_workbook(data).sheet("Sales")
    assert sheet.hyperlinks["A6"].url == "https://example.com/east"
    assert sheet.autofilter.get("ref") == "A1:D12"
    ws = factory.load(data)["Sales"]
    assert ws["A6"].hyperlink.target == "https://example.com/east"


def test_links_added_on_both_branches_merge_without_layout_conflict():
    def mo(wb):
        wb["Sales"]["A2"].hyperlink = "https://example.com/north"
        wb["Sales"].auto_filter.ref = "A1:D11"

    def mt(wb):
        wb["Sales"]["A3"].hyperlink = "https://example.com/south"
        wb["Summary"]["A1"].hyperlink = "https://example.com/summary"
    s = merge(mo, mt)
    assert not s.conflicts, [c.description for c in s.conflicts]
    wb = load_workbook(output(s))
    links = {k: h.url for k, h in wb.sheet("Sales").hyperlinks.items()}
    assert links == {"A2": "https://example.com/north", "A3": "https://example.com/south"}
    assert wb.sheet("Summary").hyperlinks["A1"].url == "https://example.com/summary"
    assert wb.sheet("Sales").autofilter.get("ref") == "A1:D11"


def test_same_cell_different_links_conflict():
    s = merge(lambda wb: setattr(wb["Sales"]["A2"], "hyperlink", "https://a.example"),
              lambda wb: setattr(wb["Sales"]["A2"], "hyperlink", "https://b.example"))
    assert cats(s) == ["hyperlink"]
    s.resolve(s.conflicts[0].id, "theirs")
    assert load_workbook(output(s)).sheet("Sales").hyperlinks["A2"].url == "https://b.example"


def test_autofilter_conflict():
    s = merge(lambda wb: setattr(wb["Sales"].auto_filter, "ref", "A1:B11"),
              lambda wb: setattr(wb["Sales"].auto_filter, "ref", "A1:C11"))
    assert cats(s) == ["autofilter"]          # the hidden _FilterDatabase name follows the filter
    s.resolve(s.conflicts[0].id, "theirs")
    wb = load_workbook(output(s))
    assert wb.sheet("Sales").autofilter.get("ref") == "A1:C11"
    assert wb.names[("_xlnm._filterdatabase", "Sales")].value == "Sales!$A$1:$C$11"


def test_table_moves_with_rows_inserted_on_both_branches():
    def mo(wb):
        X.excel_insert_rows(wb, "Sales", 3)          # inside the table: A1:D11 -> A1:D12
        wb["Sales"]["A3"] = "Ours"

    def mt(wb):
        X.excel_insert_rows(wb, "Sales", 8)          # also inside the table, elsewhere
        wb["Sales"]["A8"] = "Theirs"
    s = merge(mo, mt, table=True)
    assert not s.conflicts, [c.description for c in s.conflicts]
    sheet = load_workbook(output(s)).sheet("Sales")
    assert sheet.tables[0].ref == "A1:D13"


def test_table_resized_on_one_branch_rows_inserted_on_other():
    def mo(wb):
        wb["Sales"].tables["SalesTable"].ref = "A1:D12"           # ours extends the table by a row

    def mt(wb):
        X.excel_insert_rows(wb, "Sales", 2)
    s = merge(mo, mt, table=True)
    assert not s.conflicts, [c.description for c in s.conflicts]
    assert load_workbook(output(s)).sheet("Sales").tables[0].ref == "A1:D13"


def test_diff_reports_links_and_filter():
    def m(wb):
        wb["Sales"]["A2"].hyperlink = "https://example.com"
        wb["Sales"].auto_filter.ref = "A1:D11"
    fd = P.diff(factory.build(), factory.build(m), "b.xlsx")
    kinds = {c.kind for c in fd.changes}
    assert {"hyperlink", "autofilter"} <= kinds
    assert "sheet_objects" not in kinds


def _add_chart(sheet: str, title: str):
    def m(wb):
        from openpyxl.chart import BarChart, Reference
        ws = wb[sheet]
        ch = BarChart()
        ch.title = title
        ch.add_data(Reference(wb["Sales"], min_col=2, min_row=1, max_row=11), titles_from_data=True)
        ws.add_chart(ch, "H2")
    return m


def test_charts_added_on_both_branches_with_same_part_names_are_both_kept():
    ours = factory.build(_add_chart("Sales", "Ours chart"))
    theirs = factory.build(_add_chart("Summary", "Theirs chart"))
    assert "xl/charts/chart1.xml" in factory.part_names(ours) and "xl/charts/chart1.xml" in factory.part_names(theirs)
    s = P.merge(factory.build(), ours, theirs, "b.xlsx")
    assert not s.conflicts, [c.description for c in s.conflicts]
    data = output(s)
    charts = sorted(n for n in factory.part_names(data) if n.startswith("xl/charts/chart"))
    assert charts == ["xl/charts/chart1.xml", "xl/charts/chart2.xml"]
    texts = {n: factory.read_part(data, n) for n in charts}
    assert b"Ours chart" in texts["xl/charts/chart1.xml"] and b"Theirs chart" in texts["xl/charts/chart2.xml"]
    wb = load_workbook(data)
    assert wb.features["charts"] == 2
    # each sheet's drawing points at its own chart
    from binarygit.core.opc import Package
    pkg = Package.from_bytes(data)

    def chart_of(sheet_name):
        sh = wb.sheet(sheet_name)
        drawing = [Package.resolve(sh.part, r.target) for r in pkg.rels(sh.part) if r.short_type == "drawing"][0]
        return [Package.resolve(drawing, r.target) for r in pkg.rels(drawing) if r.short_type == "chart"][0]
    assert chart_of("Sales") == "xl/charts/chart1.xml"
    assert chart_of("Summary") == "xl/charts/chart2.xml"


def test_same_existing_part_changed_on_both_branches_still_conflicts():
    base = factory.add_vba(factory.build(), b"base")
    s = P.merge(base, factory.add_vba(factory.build(), b"ours"), factory.add_vba(factory.build(), b"theirs"), "b.xlsm")
    assert cats(s) == ["part"]
