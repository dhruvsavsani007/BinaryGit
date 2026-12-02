"""Generate a shareable regression corpus of synthetic files.

    python tools/make_corpus.py OUTDIR [--libreoffice]

Writes Excel workbooks, Word documents, PowerPoint decks and SQLite
databases that exercise the features the merge has to carry over (styles,
merged cells, conditional formatting, validation, names, tables, charts,
images, comments, hyperlinks, array formulas, rich text, headers/footers,
notes, views, triggers, WITHOUT ROWID tables ...).  With --libreoffice every
Office file is also round-tripped through LibreOffice, which adds files
written by a second application (shared formulas, different XML layout).

The output feeds the corpus harnesses, as CI does:

    python tools/corpus_check.py OUTDIR
    python tools/corpus_office.py OUTDIR
    python tools/corpus_sqlite.py OUTDIR

All content is made up, so the corpus can be shared and generated anywhere.
"""

from __future__ import annotations

import argparse
import datetime as dt
import io
import random
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

FIXED = dt.datetime(2026, 1, 15, 9, 30)
WORDS = ("alpha beta gamma delta budget forecast region north south east west revenue cost margin "
         "quarter target actual plan review status open closed pending").split()


def png(w: int = 64, h: int = 48, color=(40, 120, 200)) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


def sentence(rnd: random.Random, n: int = 8) -> str:
    return " ".join(rnd.choice(WORDS) for _ in range(n)).capitalize() + "."


# --------------------------------------------------------------------------- Excel

def _wb():
    from openpyxl import Workbook
    wb = Workbook()
    wb.properties.creator = "BinaryGit corpus"
    wb.properties.created = wb.properties.modified = FIXED
    return wb


def _save(wb) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def xl_basic() -> bytes:
    wb = _wb()
    ws = wb.active
    ws.title = "Data"
    ws.append(["Item", "Qty", "Price", "Total", "Date", "Paid"])
    for i in range(2, 32):
        ws.append([f"item {i}", i, round(i * 1.25, 2), f"=B{i}*C{i}", FIXED.date() + dt.timedelta(days=i), i % 2 == 0])
        ws.cell(i, 5).number_format = "yyyy-mm-dd"
        ws.cell(i, 3).number_format = "#,##0.00"
    ws["D33"] = "=SUM(D2:D31)"
    ws["A33"] = "Total"
    return _save(wb)


def xl_styled() -> bytes:
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    wb = _wb()
    ws = wb.active
    ws.title = "Styled"
    thin = Side(style="thin", color="999999")
    for r in range(1, 21):
        for c in range(1, 9):
            cell = ws.cell(r, c, r * 10 + c)
            cell.border = Border(top=thin, bottom=thin, left=thin, right=thin)
            if r == 1:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="305496")
                cell.alignment = Alignment(horizontal="center")
    ws.merge_cells("A22:D22")
    ws["A22"] = "Merged heading"
    ws.freeze_panes = "B2"
    ws.column_dimensions["B"].width = 22
    ws.column_dimensions["F"].hidden = True
    ws.row_dimensions[7].hidden = True
    ws.row_dimensions[3].height = 30
    ws.sheet_properties.tabColor = "C00000"
    return _save(wb)


def xl_features() -> bytes:
    from openpyxl.comments import Comment
    from openpyxl.formatting.rule import CellIsRule, ColorScaleRule
    from openpyxl.styles import PatternFill
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.worksheet.datavalidation import DataValidation
    wb = _wb()
    ws = wb.active
    ws.title = "Features"
    ws.append(["Name", "Score", "Grade", "Link"])
    rnd = random.Random(3)
    for i in range(2, 42):
        ws.append([f"person {i}", rnd.randint(0, 100), "B", None])
    ws["D2"] = "docs"
    ws["D2"].hyperlink = "https://example.invalid/docs"
    ws["A2"].comment = Comment("Checked by QA", "corpus")
    ws.conditional_formatting.add("B2:B41", CellIsRule(operator="greaterThan", formula=["90"],
                                                       fill=PatternFill("solid", fgColor="C6EFCE")))
    ws.conditional_formatting.add("B2:B41", ColorScaleRule(start_type="min", start_color="FFFFFF",
                                                           end_type="max", end_color="63BE7B"))
    dv = DataValidation(type="list", formula1='"A,B,C,D,F"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add("C2:C41")
    ws.auto_filter.ref = "A1:C41"
    wb.defined_names["Scores"] = DefinedName("Scores", attr_text="Features!$B$2:$B$41")
    ws["F1"] = "Average"
    ws["G1"] = "=AVERAGE(Scores)"
    ws.protection.sheet = False
    return _save(wb)


def xl_table() -> bytes:
    from openpyxl.worksheet.table import Table, TableStyleInfo
    wb = _wb()
    ws = wb.active
    ws.title = "Sales"
    ws.append(["Region", "Q1", "Q2", "Q3", "Q4"])
    for i, reg in enumerate(["North", "South", "East", "West", "Central", "Online"]):
        ws.append([reg, 100 + i, 120 + i, 90 + i, 150 + i])
    t = Table(displayName="SalesTable", ref="A1:E7")
    t.tableStyleInfo = TableStyleInfo(name="TableStyleMedium9", showRowStripes=True)
    ws.add_table(t)
    ws["G1"] = "Total Q1"
    ws["G2"] = "=SUM(SalesTable[Q1])"
    return _save(wb)


def xl_chart_image() -> bytes:
    from openpyxl.chart import BarChart, LineChart, Reference
    from openpyxl.drawing.image import Image as XLImage
    wb = _wb()
    ws = wb.active
    ws.title = "Chart"
    ws.append(["Month", "Plan", "Actual"])
    for m in range(1, 13):
        ws.append([f"M{m}", m * 10, m * 9 + (m % 3)])
    bar = BarChart()
    bar.title = "Plan vs actual"
    bar.add_data(Reference(ws, min_col=2, min_row=1, max_col=3, max_row=13), titles_from_data=True)
    bar.set_categories(Reference(ws, min_col=1, min_row=2, max_row=13))
    ws.add_chart(bar, "E2")
    line = LineChart()
    line.add_data(Reference(ws, min_col=3, min_row=1, max_row=13), titles_from_data=True)
    ws.add_chart(line, "E20")
    img = XLImage(io.BytesIO(png()))
    ws.add_image(img, "M2")
    cs = wb.create_chartsheet("ChartSheet")
    bar2 = BarChart()
    bar2.add_data(Reference(ws, min_col=2, min_row=1, max_row=13), titles_from_data=True)
    cs.add_chart(bar2)
    return _save(wb)


def xl_multisheet() -> bytes:
    wb = _wb()
    names = ["Summary", "Jan", "Feb", "Mar", "Hidden"]
    wb.active.title = names[0]
    for n in names[1:]:
        ws = wb.create_sheet(n)
        for r in range(1, 21):
            ws.append([f"line {r}", r * 3, r * 5, f"=B{r}+C{r}"])
    wb["Hidden"].sheet_state = "hidden"
    s = wb["Summary"]
    for i, n in enumerate(names[1:4], start=1):
        s.cell(i, 1, n)
        s.cell(i, 2, f"=SUM('{n}'!D1:D20)")
    s["A6"] = "Grand"
    s["B6"] = "=SUM(B1:B3)+Hidden!B1"
    return _save(wb)


def xl_large() -> bytes:
    wb = _wb()
    ws = wb.active
    ws.title = "Big"
    rnd = random.Random(7)
    ws.append([f"col{c}" for c in range(1, 21)])
    for _ in range(2, 1502):
        ws.append([rnd.randint(0, 10_000) if c % 4 else rnd.choice(WORDS) for c in range(1, 21)])
    ws["V1"] = "=SUM(A2:A1501)"
    return _save(wb)


def xl_formulas() -> bytes:
    from openpyxl.cell.rich_text import CellRichText, TextBlock
    from openpyxl.cell.text import InlineFont
    from openpyxl.worksheet.formula import ArrayFormula
    wb = _wb()
    ws = wb.active
    ws.title = "Calc"
    for r in range(1, 11):
        ws.cell(r, 1, r)
        ws.cell(r, 2, r * r)
    ws["D1"] = ArrayFormula("D1:D10", "=A1:A10*B1:B10")
    ws["E1"] = '=IFERROR(VLOOKUP(3,A1:B10,2,FALSE),"none")'
    ws["E2"] = '=TEXT(DATE(2026,1,15),"yyyy-mm-dd")'
    ws["E3"] = "=INDEX(B1:B10,MATCH(5,A1:A10,0))"
    ws["E4"] = '=CONCATENATE("a","b")'
    ws["E5"] = "=1/0"
    ws["F1"] = CellRichText([TextBlock(InlineFont(b=True), "bold"), " and ", TextBlock(InlineFont(i=True), "italic")])
    ws["F2"] = "  leading and trailing spaces  "
    ws["F3"] = "line one\nline two"
    ws["F4"] = "special <&> \"chars\" ünïcödé €"
    ws["F5"] = 1e-12
    ws["F6"] = 123456789012345
    ws["F7"] = -0.5
    return _save(wb)


def xl_protected() -> bytes:
    wb = _wb()
    ws = wb.active
    ws.title = "Locked"
    for r in range(1, 11):
        ws.append([r, r * 2, f"=A{r}+B{r}"])
    ws.protection.sheet = True
    ws.protection.formatCells = False
    wb.create_sheet("Open").append(["free", 1, 2, 3])
    return _save(wb)


EXCEL = {
    "xl_basic.xlsx": xl_basic, "xl_styled.xlsx": xl_styled, "xl_features.xlsx": xl_features,
    "xl_table.xlsx": xl_table, "xl_chart_image.xlsx": xl_chart_image, "xl_multisheet.xlsx": xl_multisheet,
    "xl_large.xlsx": xl_large, "xl_formulas.xlsx": xl_formulas, "xl_protected.xlsx": xl_protected,
}


# --------------------------------------------------------------------------- Word

def _doc():
    import docx
    d = docx.Document()
    d.core_properties.author = "BinaryGit corpus"
    d.core_properties.created = d.core_properties.modified = FIXED
    return d


def _dsave(d) -> bytes:
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def doc_report() -> bytes:
    from docx.enum.text import WD_BREAK
    from docx.shared import Inches, Pt
    rnd = random.Random(11)
    d = _doc()
    d.add_heading("Quarterly report", 0)
    for sec in ("Summary", "Details", "Outlook"):
        d.add_heading(sec, 1)
        for _ in range(4):
            p = d.add_paragraph(sentence(rnd, 14))
            r = p.add_run(" " + sentence(rnd, 5))
            r.bold = True
            r.font.size = Pt(12)
        for _ in range(3):
            d.add_paragraph(sentence(rnd, 6), style="List Bullet")
        d.add_paragraph(sentence(rnd, 6), style="List Number")
    d.paragraphs[-1].add_run().add_break(WD_BREAK.PAGE)
    d.add_picture(io.BytesIO(png(120, 80)), width=Inches(2))
    d.add_paragraph("Figure 1: " + sentence(rnd, 4))
    sec = d.sections[0]
    sec.header.paragraphs[0].text = "Corpus report - header"
    sec.footer.paragraphs[0].text = "Confidential (made-up content)"
    return _dsave(d)


def doc_tables() -> bytes:
    rnd = random.Random(12)
    d = _doc()
    d.add_heading("Tables", 1)
    d.add_paragraph(sentence(rnd))
    t = d.add_table(rows=6, cols=4)
    t.style = "Table Grid"
    for r, row in enumerate(t.rows):
        for c, cell in enumerate(row.cells):
            cell.text = f"r{r}c{c} {rnd.choice(WORDS)}"
    t.cell(5, 0).merge(t.cell(5, 1))
    d.add_paragraph(sentence(rnd))
    inner = d.add_table(rows=2, cols=2).cell(0, 0).add_table(2, 2)
    inner.cell(0, 0).text = "nested"
    for _ in range(5):
        d.add_paragraph(sentence(rnd, 10))
    return _dsave(d)


def doc_comments_sections() -> bytes:
    from docx.enum.section import WD_ORIENT
    rnd = random.Random(13)
    d = _doc()
    d.add_heading("Review copy", 1)
    paras = [d.add_paragraph(sentence(rnd, 12)) for _ in range(8)]
    d.add_comment(paras[1].runs, text="Please check this figure.", author="Reviewer", initials="RV")
    s = d.add_section()
    s.orientation = WD_ORIENT.LANDSCAPE
    s.page_width, s.page_height = s.page_height, s.page_width
    for _ in range(6):
        d.add_paragraph(sentence(rnd, 9))
    p = d.add_paragraph()
    p.add_run("Text with ")
    p.add_run("italic").italic = True
    p.add_run(", ")
    p.add_run("underline").underline = True
    p.add_run(" and unicode: ünïcödé € ✓.")
    return _dsave(d)


WORD = {"doc_report.docx": doc_report, "doc_tables.docx": doc_tables, "doc_comments_sections.docx": doc_comments_sections}


# --------------------------------------------------------------------------- PowerPoint

def _psave(p) -> bytes:
    p.core_properties.author = "BinaryGit corpus"
    p.core_properties.created = p.core_properties.modified = FIXED
    buf = io.BytesIO()
    p.save(buf)
    return buf.getvalue()


def ppt_deck() -> bytes:
    import pptx
    from pptx.util import Inches
    rnd = random.Random(21)
    p = pptx.Presentation()
    s = p.slides.add_slide(p.slide_layouts[0])
    s.shapes.title.text = "Corpus deck"
    s.placeholders[1].text = "Made-up content for regression tests"
    for i in range(5):
        s = p.slides.add_slide(p.slide_layouts[1])
        s.shapes.title.text = f"Topic {i + 1}"
        tf = s.placeholders[1].text_frame
        tf.text = sentence(rnd, 6)
        for lvl in (0, 1, 1, 0):
            para = tf.add_paragraph()
            para.text = sentence(rnd, 5)
            para.level = lvl
        s.notes_slide.notes_text_frame.text = "Speaker notes: " + sentence(rnd, 8)
    s = p.slides.add_slide(p.slide_layouts[5])
    s.shapes.title.text = "Picture"
    s.shapes.add_picture(io.BytesIO(png(200, 120, (200, 80, 40))), Inches(1), Inches(2))
    box = s.shapes.add_textbox(Inches(5), Inches(2), Inches(3), Inches(1))
    box.text_frame.text = sentence(rnd, 4)
    return _psave(p)


def ppt_objects() -> bytes:
    import pptx
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches
    rnd = random.Random(22)
    p = pptx.Presentation()
    s = p.slides.add_slide(p.slide_layouts[5])
    s.shapes.title.text = "Table"
    tbl = s.shapes.add_table(4, 3, Inches(1), Inches(2), Inches(6), Inches(2)).table
    for r in range(4):
        for c in range(3):
            tbl.cell(r, c).text = f"{rnd.choice(WORDS)} {r}{c}"
    s = p.slides.add_slide(p.slide_layouts[5])
    s.shapes.title.text = "Chart"
    cd = CategoryChartData()
    cd.categories = ["Q1", "Q2", "Q3", "Q4"]
    cd.add_series("Plan", (10, 12, 14, 16))
    cd.add_series("Actual", (9, 13, 12, 17))
    s.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(2), Inches(6), Inches(4), cd)
    s = p.slides.add_slide(p.slide_layouts[6])
    grp = s.shapes.add_group_shape()
    for i in range(3):
        sh = grp.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(1 + 2.5 * i), Inches(2), Inches(2), Inches(1))
        sh.text_frame.text = f"Step {i + 1}: {rnd.choice(WORDS)}"
    for i in range(3):
        s = p.slides.add_slide(p.slide_layouts[1])
        s.shapes.title.text = f"Detail {i}"
        s.placeholders[1].text_frame.text = sentence(rnd, 7)
    return _psave(p)


POWERPOINT = {"ppt_deck.pptx": ppt_deck, "ppt_objects.pptx": ppt_objects}


# --------------------------------------------------------------------------- SQLite

def _db(script: str, wal: bool = False) -> bytes:
    c = sqlite3.connect(":memory:")
    c.executescript(script)
    data = c.serialize()
    c.close()
    if wal:
        data = data[:18] + b"\x02\x02" + data[20:]
    return data


def _rows(table: str, n: int, seed: int, cols: str) -> str:
    rnd = random.Random(seed)
    out = []
    for i in range(1, n + 1):
        vals = []
        for kind in cols:
            if kind == "i":
                vals.append(str(i))
            elif kind == "t":
                vals.append("'" + " ".join(rnd.choice(WORDS) for _ in range(3)) + "'")
            elif kind == "r":
                vals.append(f"{rnd.random() * 1000:.3f}")
            elif kind == "n":
                vals.append(str(rnd.randint(0, 999)))
            elif kind == "b":
                vals.append(f"x'{rnd.randbytes(8).hex()}'")
        out.append(f"INSERT INTO {table} VALUES ({','.join(vals)});")
    return "".join(out)


def db_app() -> bytes:
    return _db(
        "PRAGMA foreign_keys=ON;"
        "CREATE TABLE customers(id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT UNIQUE, score INT);"
        "CREATE TABLE orders(id INTEGER PRIMARY KEY, customer_id INT REFERENCES customers(id), note TEXT, total REAL);"
        "CREATE INDEX ix_orders_customer ON orders(customer_id);"
        "CREATE VIEW big_orders AS SELECT * FROM orders WHERE total > 500;"
        + "".join(f"INSERT INTO customers VALUES ({i},'cust {i}','c{i}@example.invalid',{i * 7 % 100});" for i in range(1, 51))
        + "".join(f"INSERT INTO orders VALUES ({i},{i % 50 + 1},'order note {i}',{i * 13.5});" for i in range(1, 201)))


def db_keys() -> bytes:
    return _db(
        "CREATE TABLE pairs(a TEXT, b INT, label TEXT, PRIMARY KEY(a, b));"
        "CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID;"
        "CREATE TABLE loose(msg TEXT, n INT);"
        + "".join(f"INSERT INTO pairs VALUES ('k{i % 5}',{i},'label {i}');" for i in range(20))
        + "".join(f"INSERT INTO settings VALUES ('opt{i}','value {i}');" for i in range(10))
        + _rows("loose", 15, 5, "tn"))


def db_blobs_triggers() -> bytes:
    return _db(
        "CREATE TABLE files(id INTEGER PRIMARY KEY, name TEXT, data BLOB, ratio REAL);"
        "CREATE TABLE audit(msg TEXT);"
        "CREATE TRIGGER t_files AFTER UPDATE ON files BEGIN INSERT INTO audit VALUES ('changed ' || new.id); END;"
        + _rows("files", 25, 9, "itbr"))


def db_wal() -> bytes:
    return _db("CREATE TABLE notes(id INTEGER PRIMARY KEY, title TEXT, body TEXT);" + _rows("notes", 30, 4, "itt"), wal=True)


YAML_TEXT = b"""# deployment settings
service: web          # public name
replicas: 3
image:
  repository: example.invalid/web
  tag: "1.4.2"
env:
    - name: MODE
      value: production
    - name: WORKERS
      value: "4"
ports: [80, 443]
---
# second document
kind: config
data:
  feature_x: true
  limit: 100
"""

TOML_TEXT = b"""# project metadata
[project]
name = "corpus-app"     # never rename
version = "2.0.1"
dependencies = [
    "alpha>=1",
    "beta>=2",
]

[tool.lint]
line-length = 110
select = ["E", "F"]

[[servers]]
name = "one"
port = 8001

[[servers]]
name = "two"
port = 8002
"""

TEXT = {"cfg_app.yaml": lambda: YAML_TEXT, "cfg_project.toml": lambda: TOML_TEXT}

SQLITE = {"db_app.sqlite": db_app, "db_keys.db": db_keys, "db_blobs_triggers.sqlite3": db_blobs_triggers, "db_wal.db": db_wal}


# --------------------------------------------------------------------------- main

LO_TARGET = {".xlsx": "xlsx:Calc MS Excel 2007 XML", ".docx": "docx:MS Word 2007 XML",
             ".pptx": "pptx:Impress MS PowerPoint 2007 XML"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("outdir")
    ap.add_argument("--libreoffice", action="store_true", help="also add LibreOffice-written copies of the Office files")
    a = ap.parse_args(argv)
    out = Path(a.outdir)
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for group in (EXCEL, WORD, POWERPOINT, SQLITE, TEXT):
        for name, make in group.items():
            (out / name).write_bytes(make())
            written.append(name)
    if a.libreoffice:
        from binarygit.formats.excel.external import convert_with_libreoffice, find_soffice
        soffice = find_soffice()
        if not soffice:
            print("LibreOffice not found", file=sys.stderr)
            return 2
        for name in list(written):
            suffix = Path(name).suffix
            if suffix in LO_TARGET:
                data = convert_with_libreoffice((out / name).read_bytes(), soffice, suffix, target=LO_TARGET[suffix])
                (out / f"lo_{name}").write_bytes(data)
                written.append(f"lo_{name}")
                # and as an OpenDocument file
                odf = {".xlsx": "ods", ".docx": "odt", ".pptx": "odp"}[suffix]
                oname = f"{Path(name).stem}.{odf}"
                (out / oname).write_bytes(convert_with_libreoffice((out / name).read_bytes(), soffice, suffix, target=odf))
                written.append(oname)
    print(f"{len(written)} files in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
