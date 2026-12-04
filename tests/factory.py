"""Programmatic generation of realistic test workbooks.

Every version (base / ours / theirs) is generated *from scratch* by the same
builder followed by version-specific modifications.  This mirrors how a
real workbook evolves while letting us include features that openpyxl cannot
round-trip (charts, images) in every version.
"""

from __future__ import annotations

import io
import re
import zipfile
from typing import Callable

import openpyxl
from openpyxl.chart import BarChart, Reference
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.table import Table, TableStyleInfo

Mod = Callable[[openpyxl.Workbook], None] | None


def build(mod: Mod = None, *, chart: bool = False, image: bool = False, table: bool = False,
          rows: int = 10) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sales"
    ws.append(["Region", "Q1", "Q2", "Total"])
    for c in ws[1]:
        c.font = Font(bold=True)
    regions = ["North", "South", "East", "West", "Central", "Islands", "Metro", "Rural", "Coast", "Hills",
               "Lakes", "Plains"]
    for i in range(rows):
        r = i + 2
        ws.append([regions[i % len(regions)], 100 + i * 10, 200 + i * 5, f"=B{r}+C{r}"])
    last = rows + 1
    ws[f"A{last + 1}"] = "Total"
    ws[f"B{last + 1}"] = f"=SUM(B2:B{last})"
    ws[f"C{last + 1}"] = f"=SUM(C2:C{last})"
    ws[f"D{last + 1}"] = f"=SUM(D2:D{last})"
    ws["B2"].number_format = "#,##0.00"
    ws.column_dimensions["A"].width = 18
    ws.conditional_formatting.add(f"D2:D{last}", CellIsRule(operator="greaterThan", formula=["320"],
                                                            fill=PatternFill("solid", fgColor="FFC7CE")))
    dv = DataValidation(type="whole", operator="between", formula1="0", formula2="100000", showErrorMessage=True)
    dv.add(f"B2:C{last}")
    ws.add_data_validation(dv)
    wb.defined_names["SalesTotal"] = DefinedName("SalesTotal", attr_text=f"Sales!$D${last + 1}")
    if table:
        tab = Table(displayName="SalesTable", ref=f"A1:D{last}")
        tab.tableStyleInfo = TableStyleInfo(name="TableStyleMedium9", showRowStripes=True)
        ws.add_table(tab)
    if chart:
        ch = BarChart()
        ch.title = "Sales"
        ch.add_data(Reference(ws, min_col=2, min_row=1, max_col=3, max_row=last), titles_from_data=True)
        ch.set_categories(Reference(ws, min_col=1, min_row=2, max_row=last))
        ws.add_chart(ch, "F2")
    if image:
        from openpyxl.drawing.image import Image as XLImage
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (8, 8), (200, 30, 30)).save(buf, "PNG")
        buf.seek(0)
        ws.add_image(XLImage(buf), "H20")

    summary = wb.create_sheet("Summary")
    summary["A1"] = "Grand total"
    summary["B1"] = f"=Sales!D{last + 1}"
    summary["A2"] = "Regions"
    summary["B2"] = f"=COUNTA(Sales!A2:A{last})"
    summary.merge_cells("A4:C4")
    summary["A4"] = "Merged header"
    summary["A4"].alignment = Alignment(horizontal="center")
    summary["A4"].border = Border(bottom=Side(style="thin"))
    notes = wb.create_sheet("Notes")
    notes["A1"] = "Internal notes"
    notes.row_dimensions[3].hidden = True
    if mod:
        mod(wb)
    out = io.BytesIO()
    wb.save(out)
    return fixed_timestamps(out.getvalue())


def fixed_timestamps(data: bytes) -> bytes:
    """openpyxl stamps docProps/core.xml with the time of saving: two builds a
    second apart would differ in their 'modified' property.  Pin it, so equal
    builds are equal."""
    zin = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            body = zin.read(info.filename)
            if info.filename == "docProps/core.xml":
                body = re.sub(rb"(<dcterms:(?:created|modified)\b[^>]*>)[^<]*", rb"\g<1>2026-01-01T00:00:00Z", body)
            zout.writestr(info, body)
    return out.getvalue()


def simple(mod: Mod = None) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    for r in range(1, 6):
        ws.cell(r, 1, r)
        ws.cell(r, 2, r * 10)
    ws["C1"] = "=SUM(A1:A5)"
    if mod:
        mod(wb)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# ---------------------------------------------------------------------------
# package-level manipulation (features openpyxl cannot produce)
# ---------------------------------------------------------------------------

def rewrite(xlsx: bytes, fn: Callable[[dict[str, bytes]], None]) -> bytes:
    with zipfile.ZipFile(io.BytesIO(xlsx)) as zf:
        parts = {n: zf.read(n) for n in zf.namelist()}
    fn(parts)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for n in ["[Content_Types].xml"] + [n for n in parts if n != "[Content_Types].xml"]:
            zf.writestr(n, parts[n])
    return out.getvalue()


VBA_PAYLOAD = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"FAKE-VBA-PROJECT-" * 64


def add_vba(xlsx: bytes, payload: bytes = VBA_PAYLOAD) -> bytes:
    """Turn an .xlsx into a macro-enabled .xlsm with a vbaProject.bin part."""
    def fn(parts):
        ct = parts["[Content_Types].xml"].decode()
        ct = ct.replace("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
                        "application/vnd.ms-excel.sheet.macroEnabled.main+xml")
        if 'Extension="bin"' not in ct:
            ct = ct.replace("</Types>", '<Default Extension="bin" ContentType="application/vnd.ms-office.vbaProject"/></Types>')
        parts["[Content_Types].xml"] = ct.encode()
        rels = parts["xl/_rels/workbook.xml.rels"].decode()
        rels = rels.replace("</Relationships>",
                            '<Relationship Id="rIdVba" Type="http://schemas.microsoft.com/office/2006/relationships/vbaProject" '
                            'Target="vbaProject.bin"/></Relationships>')
        parts["xl/_rels/workbook.xml.rels"] = rels.encode()
        parts["xl/vbaProject.bin"] = payload
    return rewrite(xlsx, fn)


def add_ext(xlsx: bytes, sheet_part: str = "xl/worksheets/sheet1.xml") -> bytes:
    """Add Excel-style namespace declarations, mc:Ignorable, x14ac row
    attributes and an extLst - things a naive XML re-serialiser destroys."""
    def fn(parts):
        x = parts[sheet_part].decode()
        x = re.sub(r"<worksheet ([^>]*)>",
                   lambda m: '<worksheet ' + m.group(1) +
                   ' xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
                   ' xmlns:x14ac="http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac"'
                   ' mc:Ignorable="x14ac">', x, count=1)
        x = re.sub(r'<row r="(\d+)"', r'<row r="\1" x14ac:dyDescent="0.25"', x)
        x = x.replace("</worksheet>",
                      '<extLst><ext uri="{CCE6A557-97BC-4b89-ADB6-D9C93CAAB3DF}" '
                      'xmlns:x14="http://schemas.microsoft.com/office/spreadsheetml/2009/9/main">'
                      '<x14:dataValidations count="0" xmlns:xm="http://schemas.microsoft.com/office/excel/2006/main"/>'
                      '</ext></extLst></worksheet>')
        parts[sheet_part] = x.encode()
    return rewrite(xlsx, fn)


def part_names(xlsx: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(xlsx)) as zf:
        return zf.namelist()


def read_part(xlsx: bytes, name: str) -> bytes:
    with zipfile.ZipFile(io.BytesIO(xlsx)) as zf:
        return zf.read(name)


def load(xlsx: bytes) -> openpyxl.Workbook:
    return openpyxl.load_workbook(io.BytesIO(xlsx))


# ---------------------------------------------------------------------------
# Excel-like structural edits (openpyxl moves cells but does not update
# formulas; Excel does - tests must model what users really produce)
# ---------------------------------------------------------------------------

def _excel_shift(wb, sheet: str, rmap, cmap) -> None:
    from openpyxl.worksheet.formula import ArrayFormula

    from binarygit.formats.excel import formula as fx
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                v = c.value
                if isinstance(v, ArrayFormula):
                    continue
                if isinstance(v, str) and v.startswith("="):
                    c.value = "=" + fx.remap_axes(v[1:], ws.title, sheet, rmap, cmap)
    for name in list(wb.defined_names):
        dn = wb.defined_names[name]
        dn.attr_text = fx.remap_axes(dn.attr_text, "", sheet, rmap, cmap)

    def rng(text):
        out = [fx.remap_axes(p, "#", "#", rmap, cmap) for p in str(text).split()]
        return " ".join(p for p in out if p != "#REF!")

    ws = wb[sheet]
    # merged cells
    old = [str(r) for r in ws.merged_cells.ranges]
    for r in old:
        ws.merged_cells.remove(r)
    for r in old:
        new = rng(r)
        if new:
            ws.merge_cells(new)
    # conditional formatting
    from openpyxl.formatting.formatting import ConditionalFormattingList
    cfl = ConditionalFormattingList()
    for cf in ws.conditional_formatting:
        new = rng(cf.sqref)
        for rule in cf.rules:
            rule.formula = [fx.remap_axes(f, "#", "#", rmap, cmap) for f in (rule.formula or [])]
            if new:
                cfl.add(new, rule)
    ws.conditional_formatting = cfl
    # hyperlinks stay attached to their (moved) cells
    for row in ws.iter_rows():
        for c in row:
            if c.hyperlink is not None:
                c.hyperlink.ref = c.coordinate
    # autofilter and tables
    if ws.auto_filter.ref:
        ws.auto_filter.ref = rng(ws.auto_filter.ref) or None
    for tab in ws.tables.values():
        tab.ref = rng(tab.ref)
        if tab.autoFilter is not None and tab.autoFilter.ref:
            tab.autoFilter.ref = rng(tab.autoFilter.ref)
    # data validations
    for dv in ws.data_validations.dataValidation:
        dv.sqref = rng(dv.sqref)
        for attr in ("formula1", "formula2"):
            v = getattr(dv, attr)
            if v:
                setattr(dv, attr, fx.remap_axes(v, "#", "#", rmap, cmap))


def excel_insert_rows(wb, sheet: str, idx: int, amount: int = 1) -> None:
    wb[sheet].insert_rows(idx, amount)
    _excel_shift(wb, sheet, lambda r: r if r < idx else r + amount, None)


def excel_delete_rows(wb, sheet: str, idx: int, amount: int = 1) -> None:
    wb[sheet].delete_rows(idx, amount)
    _excel_shift(wb, sheet, lambda r: r if r < idx else (None if r < idx + amount else r - amount), None)


def excel_insert_cols(wb, sheet: str, idx: int, amount: int = 1) -> None:
    wb[sheet].insert_cols(idx, amount)
    _excel_shift(wb, sheet, None, lambda c: c if c < idx else c + amount)
