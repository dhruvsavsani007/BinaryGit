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
