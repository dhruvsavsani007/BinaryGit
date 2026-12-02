"""Phase 7 (#1): charts, images and comments move with rows inserted on the other branch."""

import io
import re
import zipfile

from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.comments import Comment
from openpyxl.drawing.image import Image as XLImage

from binarygit.core.registry import find_plugin
from binarygit.formats.excel.align import AxisMap
from binarygit.formats.excel.anchors import move_comments, move_drawing, move_vml

BASE_ROWS = [(f"item{i}", i * 10) for i in range(1, 13)]


def _png() -> bytes:
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (20, 20), (200, 0, 0)).save(b, "PNG")
    return b.getvalue()


def book(rows=BASE_ROWS, *, chart_at=None, image_at=None, comments=(), sheet="Data", edit=None) -> bytes:
    """A workbook as Excel would save it: objects already sit where that
    version's own rows put them.  ``chart_at`` = anchor cell; the chart plots
    every data row."""
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(["Item", "Value"])
    for r in rows:
        ws.append(list(r))
    if edit:
        ws[edit[0]] = edit[1]
    if chart_at:
        ch = BarChart()
        ch.add_data(Reference(ws, min_col=2, min_row=1, max_row=len(rows) + 1), titles_from_data=True)
        ch.set_categories(Reference(ws, min_col=1, min_row=2, max_row=len(rows) + 1))
        ws.add_chart(ch, chart_at)
    if image_at:
        ws.add_image(XLImage(io.BytesIO(_png())), image_at)
    for ref, text in comments:
        ws[ref].comment = Comment(text, "t")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def inserted(at: int, n: int = 2, rows=BASE_ROWS):
    """Rows list with ``n`` new rows inserted before data row ``at`` (1-based within data)."""
    new = [(f"new{at}_{k}", 999 + k) for k in range(n)]
    return rows[:at - 1] + new + rows[at - 1:]


def parts(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: z.read(n) for n in z.namelist()}


def anchors_of(data: bytes) -> list[tuple[int, int]]:
    """(row, col) 0-based 'from' anchors of every drawing object."""
    out = []
    for n, x in parts(data).items():
        if "/drawings/drawing" in n and n.endswith(".xml"):
            for m in re.finditer(rb"<(?:\w+:)?from><(?:\w+:)?col>(\d+)</(?:\w+:)?col>.*?<(?:\w+:)?row>(\d+)</", x, re.S):
                out.append((int(m.group(2)), int(m.group(1))))
    return sorted(out)


def chart_formulas(data: bytes) -> list[str]:
    return sorted(m.decode().replace("'", "") for n, x in parts(data).items() if "/charts/chart" in n
                  for m in re.findall(rb"<(?:c:)?f>([^<]*)</(?:c:)?f>", x))


def merge(base, ours, theirs):
    p = find_plugin("a.xlsx", base)
    s = p.merge(base, ours, theirs, "a.xlsx", {"libreoffice": "off"})
    return s


def ok_output(s):
    assert not s.conflicts, [c.description for c in s.conflicts]
    out = s.build_output()
    rep = s.validate(out)
    assert rep.ok, rep.errors
    return out


def test_chart_and_image_added_by_ours_move_with_rows_theirs_inserted():
    base = book()
    ours = book(chart_at="D9", image_at="H9")                 # data rows end at 13
    theirs = book(inserted(3))                                # 2 rows inserted above row 4
    out = ok_output(merge(base, ours, theirs))
    # D9 -> D11, H9 -> H11 (0-based row 8 -> 10)
    assert anchors_of(out) == [(10, 3), (10, 7)]
    assert chart_formulas(out) == ["Data!$A$2:$A$15", "Data!$B$2:$B$15", "Data!B1"]
    ws = load_workbook(io.BytesIO(out)).active
    assert ws["A4"].value == "new3_0" and ws.max_row == 15


def test_existing_chart_moves_when_both_branches_insert_rows():
    base = book(chart_at="D16")
    ours = book(inserted(2, 1), chart_at="D17")              # Excel moved the chart down 1 row
    theirs = book(inserted(10, 2), chart_at="D18")           # ...and 2 rows here
    out = ok_output(merge(base, ours, theirs))
    assert anchors_of(out) == [(18, 3)]                       # D19: moved by both insertions
    assert chart_formulas(out) == ["Data!$A$2:$A$16", "Data!$B$2:$B$16", "Data!B1"]


def test_comment_added_by_ours_follows_its_cell():
    base = book()
    ours = book(comments=[("B8", "check this")])
    theirs = book(inserted(2, 3))
    out = ok_output(merge(base, ours, theirs))
    ws = load_workbook(io.BytesIO(out)).active
    assert ws["B11"].comment is not None and ws["B11"].comment.text == "check this"
    assert ws["B8"].comment is None
    vml = next(x for n, x in parts(out).items() if n.endswith(".vml"))
    assert re.search(rb"<(?:\w+:)?Row>10</(?:\w+:)?Row>", vml)


def test_notes_added_on_both_branches_are_merged_note_by_note():
    """Both branches add the first notes of a sheet (both write comment1.xml):
    previously theirs' note was silently lost."""
    base = book()
    ours = book(comments=[("B8", "ours")])
    theirs = book(inserted(2, 1), comments=[("B3", "theirs")])
    out = ok_output(merge(base, ours, theirs))
    ws = load_workbook(io.BytesIO(out)).active
    notes = {c.coordinate: c.comment.text for row in ws.iter_rows() for c in row if c.comment}
    assert notes == {"B9": "ours", "B3": "theirs"}           # ours' note moved with theirs' new row
    names = [n for n in parts(out) if "comment" in n.lower() or n.endswith(".vml")]
    assert sorted(names) == ["xl/comments/comment1.xml", "xl/drawings/commentsDrawing1.vml"], names
    vml = parts(out)["xl/drawings/commentsDrawing1.vml"]
    assert len(re.findall(rb'ObjectType="Note"', vml)) == 2


def test_same_note_changed_on_both_branches_is_a_conflict():
    base = book(comments=[("B4", "base")])
    ours = book(comments=[("B4", "ours"), ("B6", "new")])
    theirs = book(comments=[("B4", "theirs")])
    s = merge(base, ours, theirs)
    assert [(c.category, c.ref) for c in s.conflicts] == [("comment", "B4")]
    c = s.conflicts[0]
    assert "ours" in c.ours and "theirs" in c.theirs
    s.resolve(c.id, "theirs")
    out = s.build_output()
    assert s.validate(out).ok
    ws = load_workbook(io.BytesIO(out)).active
    assert ws["B4"].comment.text == "theirs" and ws["B6"].comment.text == "new"


def test_chart_added_by_ours_follows_a_sheet_renamed_by_theirs():
    base = book()
    ours = book(chart_at="D3")
    theirs = book(sheet="Numbers")
    out = ok_output(merge(base, ours, theirs))
    assert load_workbook(io.BytesIO(out)).sheetnames == ["Numbers"]
    assert all(f.startswith("Numbers!") for f in chart_formulas(out)), chart_formulas(out)


def test_unchanged_objects_keep_their_bytes_without_structure_changes():
    base = book(chart_at="D3", comments=[("B2", "x")])
    ours = book(chart_at="D3", comments=[("B2", "x")], edit=("B5", 1))
    theirs = book(chart_at="D3", comments=[("B2", "x")], edit=("B6", 2))
    out = ok_output(merge(base, ours, theirs))
    po, pm = parts(ours), parts(out)
    for n in po:
        if "/drawings/" in n or "/charts/" in n or "comments" in n:
            assert pm[n] == po[n], n


# ---------------------------------------------------------------- unit level

def _rows_map(inserted_before: int, n: int, total: int = 20) -> tuple[AxisMap, AxisMap]:
    fwd = {i: (i if i < inserted_before else i + n) for i in range(1, total + 1)}
    return (AxisMap(total, total + n, fwd=fwd, inserted=list(range(inserted_before, inserted_before + n))),
            AxisMap.identity(5))


def _anchor(edit_as: str | None, fr: int, to: int) -> bytes:
    ea = f' editAs="{edit_as}"' if edit_as else ""
    return (f'<xdr:wsDr xmlns:xdr="x"><xdr:twoCellAnchor{ea}><xdr:from><xdr:col>1</xdr:col><xdr:colOff>5</xdr:colOff>'
            f'<xdr:row>{fr}</xdr:row><xdr:rowOff>7</xdr:rowOff></xdr:from><xdr:to><xdr:col>3</xdr:col><xdr:colOff>0</xdr:colOff>'
            f'<xdr:row>{to}</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:to></xdr:twoCellAnchor></xdr:wsDr>').encode()


def _rows(x: bytes) -> list[int]:
    return [int(v) for v in re.findall(rb"<xdr:row>(\d+)</xdr:row>", x)]


def test_move_drawing_follows_edit_as():
    maps = _rows_map(6, 2)                                    # 2 rows inserted before row 6
    # twoCell spanning the insertion grows; oneCell keeps its size; absolute stays
    assert _rows(move_drawing(_anchor(None, 3, 8), maps)) == [3, 10]
    assert _rows(move_drawing(_anchor("oneCell", 3, 8), maps)) == [3, 8]
    assert _rows(move_drawing(_anchor("oneCell", 7, 9), maps)) == [9, 11]
    assert move_drawing(_anchor("absolute", 7, 9), maps) == _anchor("absolute", 7, 9)
    # offsets inside the cell are kept
    assert b"<xdr:rowOff>7</xdr:rowOff>" in move_drawing(_anchor(None, 7, 9), maps)


def test_move_drawing_when_the_anchor_row_is_deleted():
    fwd = {i: (i if i < 4 else None if i == 4 else i - 1) for i in range(1, 21)}
    maps = (AxisMap(20, 19, fwd=fwd, deleted=[4]), AxisMap.identity(5))
    x = move_drawing(_anchor(None, 3, 8), maps)              # 0-based row 3 = row 4, deleted
    assert _rows(x) == [3, 7] and b"<xdr:rowOff>0</xdr:rowOff>" in x


def test_comments_and_vml_on_deleted_cells_are_removed():
    fwd = {i: (i if i < 4 else None if i == 4 else i - 1) for i in range(1, 21)}
    maps = (AxisMap(20, 19, fwd=fwd, deleted=[4]), AxisMap.identity(5))
    cm = (b'<comments><commentList><comment ref="B4" authorId="0"><text><t>a</t></text></comment>'
          b'<comment ref="B6" authorId="0"><text><t>b</t></text></comment></commentList></comments>')
    assert move_comments(cm, maps) == (b'<comments><commentList><comment ref="B5" authorId="0"><text><t>b</t></text>'
                                       b'</comment></commentList></comments>')
    vml = (b'<xml><v:shape id="a"><x:ClientData ObjectType="Note"><x:Anchor>2, 15, 3, 2, 4, 15, 6, 4</x:Anchor>'
           b'<x:Row>3</x:Row><x:Column>1</x:Column></x:ClientData></v:shape>'
           b'<v:shape id="b"><x:ClientData ObjectType="Note"><x:Anchor>2, 15, 5, 2, 4, 15, 8, 4</x:Anchor>'
           b'<x:Row>5</x:Row><x:Column>1</x:Column></x:ClientData></v:shape></xml>')
    got = move_vml(vml, maps)
    assert b'id="a"' not in got and b"<x:Row>4</x:Row>" in got and b"2, 15, 4, 2, 4, 15, 7, 4" in got


# ---------------------------------------------------------------- #2 word-level paragraph merge

SENT = "The quick brown fox jumps over the lazy dog."


def docx_of(*paras, edit=None) -> bytes:
    """``paras``: list of paragraphs, each a list of (text, bold) runs."""
    import docx
    d = docx.Document()
    for runs in paras:
        p = d.add_paragraph()
        for text, bold in runs:
            p.add_run(text).bold = bold or None
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


def docx_paras(data: bytes) -> list[list[tuple[str, bool]]]:
    import docx
    out = []
    for p in docx.Document(io.BytesIO(data)).paragraphs:
        runs = [(r.text, bool(r.bold)) for r in p.runs if r.text]
        # adjacent runs with the same formatting read as one
        merged: list[tuple[str, bool]] = []
        for t, bold in runs:
            if merged and merged[-1][1] == bold:
                merged[-1] = (merged[-1][0] + t, bold)
            else:
                merged.append((t, bold))
        out.append(merged)
    return out


def merge_docx(b, o, t):
    p = find_plugin("a.docx", b)
    return p.merge(b, o, t, "a.docx", {"libreoffice": "off"})


def test_word_edits_to_different_words_of_one_paragraph_merge():
    base = docx_of([(SENT, False)], [("Second paragraph.", False)])
    ours = docx_of([("The quick red fox jumps over the lazy dog.", False)], [("Second paragraph.", False)])
    theirs = docx_of([("The quick brown fox jumps over the sleepy dog!", False)], [("Second paragraph.", False)])
    s = merge_docx(base, ours, theirs)
    out = ok_output(s)
    assert docx_paras(out)[0] == [("The quick red fox jumps over the sleepy dog!", False)]
    assert any("combined both branches" in n.description for n in s.notes)


def test_word_formatting_on_one_branch_and_text_on_the_other():
    base = docx_of([(SENT, False)])
    ours = docx_of([("The ", False), ("quick", True), (" brown fox jumps over the lazy dog.", False)])
    # theirs' text is split into runs differently (as Word does after edits): irrelevant
    theirs = docx_of([("The quick brown fox ", False), ("leaps over the lazy dog.", False)])
    out = ok_output(merge_docx(base, ours, theirs))
    assert docx_paras(out)[0] == [("The ", False), ("quick", True), (" brown fox leaps over the lazy dog.", False)]


def test_word_overlapping_edits_still_conflict():
    base = docx_of([(SENT, False)])
    ours = docx_of([("The quick red fox jumps over the lazy dog.", False)])
    theirs = docx_of([("The quick green fox jumps over the lazy dog.", False)])
    s = merge_docx(base, ours, theirs)
    assert len(s.conflicts) == 1 and s.conflicts[0].category == "paragraph"
    assert "manual" in s.conflicts[0].options


def test_word_paragraph_properties_changed_on_both_branches_conflict():
    import docx
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    def aligned(text, how):
        d = docx.Document()
        p = d.add_paragraph(text)
        p.alignment = how
        b = io.BytesIO()
        d.save(b)
        return b.getvalue()
    base = docx_of([(SENT, False)])
    ours = aligned("The quick red fox jumps over the lazy dog.", WD_ALIGN_PARAGRAPH.CENTER)
    theirs = aligned("The quick brown fox jumps over the sleepy dog.", WD_ALIGN_PARAGRAPH.RIGHT)
    assert len(merge_docx(base, ours, theirs).conflicts) == 1


def test_powerpoint_edits_to_different_words_of_one_paragraph_merge():
    import pptx

    def deck(text):
        p = pptx.Presentation()
        s = p.slides.add_slide(p.slide_layouts[1])
        s.shapes.title.text = "Title"
        s.placeholders[1].text_frame.text = text
        b = io.BytesIO()
        p.save(b)
        return b.getvalue()
    base, ours = deck(SENT), deck("The quick red fox jumps over the lazy dog.")
    theirs = deck("The quick brown fox jumps over the sleepy dog.")
    p = find_plugin("a.pptx", base)
    out = ok_output(p.merge(base, ours, theirs, "a.pptx", {"libreoffice": "off"}))
    body = pptx.Presentation(io.BytesIO(out)).slides[0].placeholders[1].text_frame.text
    assert body == "The quick red fox jumps over the sleepy dog."


def test_word_text_box_inside_a_paragraph_is_merged_recursively():
    from binarygit.core.xmltree import parse as xparse
    from binarygit.formats.ooxml.word import WordProfile

    def para(inner: str) -> object:
        return xparse((f'<w:p w14:paraId="1"><w:r><w:t xml:space="preserve">Before </w:t></w:r><w:r><w:drawing><wps:txbx>'
                       f'<w:txbxContent><w:p w14:paraId="2"><w:r><w:t>{inner}</w:t></w:r></w:p></w:txbxContent>'
                       f'</wps:txbx></w:drawing></w:r></w:p>').encode()).root
    b, o, t = para("one two three"), para("zero two three"), para("one two four")
    m = WordProfile().merge_atomic(b, o, t)
    assert m is not None
    assert "".join(m.itertext()) == "Before zero two four"
    assert WordProfile().merge_atomic(b, para("one TWO three"), para("one 2 three")) is None


# ---------------------------------------------------------------- #3 PowerPoint ids in animations / connectors

TIMING = ('<p:timing><p:tnLst><p:par><p:cTn id="1" dur="indefinite" restart="never" nodeType="tmRoot"><p:childTnLst>'
          '<p:seq concurrent="1" nextAc="seek"><p:cTn id="2" dur="indefinite" nodeType="mainSeq"><p:childTnLst><p:par>'
          '<p:cTn id="3" fill="hold"><p:stCondLst><p:cond delay="indefinite"/></p:stCondLst><p:childTnLst><p:par>'
          '<p:cTn id="4" fill="hold"><p:stCondLst><p:cond delay="0"/></p:stCondLst><p:childTnLst><p:par>'
          '<p:cTn id="5" presetID="1" presetClass="entr" presetSubtype="0" fill="hold" grpId="0" nodeType="clickEffect">'
          '<p:stCondLst><p:cond delay="0"/></p:stCondLst><p:childTnLst><p:set><p:cBhvr><p:cTn id="6" dur="1" fill="hold">'
          '<p:stCondLst><p:cond delay="0"/></p:stCondLst></p:cTn><p:tgtEl><p:spTgt spid="{spid}"/></p:tgtEl>'
          '<p:attrNameLst><p:attrName>style.visibility</p:attrName></p:attrNameLst></p:cBhvr><p:to>'
          '<p:strVal val="visible"/></p:to></p:set></p:childTnLst></p:cTn></p:par></p:childTnLst></p:cTn></p:par>'
          '</p:childTnLst></p:cTn></p:par></p:childTnLst></p:cTn><p:prevCondLst><p:cond evt="onPrev" delay="0"><p:tgtEl>'
          '<p:sldTgt/></p:tgtEl></p:cond></p:prevCondLst><p:nextCondLst><p:cond evt="onNext" delay="0"><p:tgtEl>'
          '<p:sldTgt/></p:tgtEl></p:cond></p:nextCondLst></p:seq></p:childTnLst></p:cTn></p:par></p:tnLst>'
          '<p:bldLst><p:bldP spid="{spid}" grpId="0"/></p:bldLst></p:timing>')


def _deck(add=None, animate=False, connect=False) -> bytes:
    import pptx
    from pptx.enum.shapes import MSO_CONNECTOR
    from pptx.util import Inches
    p = pptx.Presentation()
    s = p.slides.add_slide(p.slide_layouts[5])
    s.shapes.title.text = "Title"
    if add:
        box = s.shapes.add_textbox(Inches(1), Inches(3), Inches(3), Inches(1))
        box.text_frame.text = add
        if connect:
            c = s.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(0), Inches(0), Inches(1), Inches(1))
            c.begin_connect(box, 0)
            c.end_connect(s.shapes.title, 2)
    b = io.BytesIO()
    p.save(b)
    data = b.getvalue()
    if animate:
        ps = parts(data)
        sid = re.search(rb'<p:cNvPr id="(\d+)" name="TextBox', ps["ppt/slides/slide1.xml"]).group(1).decode()
        ps["ppt/slides/slide1.xml"] = ps["ppt/slides/slide1.xml"].replace(b"</p:sld>", TIMING.format(spid=sid).encode()
                                                                          + b"</p:sld>")
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for n, x in ps.items():
                z.writestr(n, x)
        data = out.getvalue()
    return data


def _shape_ids(slide: bytes) -> dict[str, str]:
    return {m.group(2).decode(): m.group(1).decode() for m in re.finditer(rb'<p:cNvPr id="(\d+)" name="([^"]*)"', slide)}


def test_theirs_animation_and_connector_follow_a_renumbered_shape():
    base = _deck()
    ours = _deck(add="ours box")
    theirs = _deck(add="theirs box", animate=True, connect=True)
    p = find_plugin("a.pptx", base)
    s = p.merge(base, ours, theirs, "a.pptx", {"libreoffice": "off"})
    out = ok_output(s)
    slide = parts(out)["ppt/slides/slide1.xml"]
    texts = re.findall(rb'<p:cNvPr id="(\d+)" name="TextBox \d+"/>.*?<a:t>([^<]*)</a:t>', slide, re.S)
    ids = {t.decode(): i.decode() for i, t in texts}
    assert set(ids) == {"ours box", "theirs box"} and ids["ours box"] != ids["theirs box"]
    new = ids["theirs box"]
    assert re.findall(rb'<p:spTgt spid="(\d+)"/>', slide) == [new.encode()]
    assert re.findall(rb'<p:bldP spid="(\d+)"', slide) == [new.encode()]
    assert re.search(rb'<a:stCxn id="(\d+)"', slide).group(1).decode() == new
    title = _shape_ids(slide)["Title 1"]
    assert re.search(rb'<a:endCxn id="(\d+)"', slide).group(1).decode() == title
    assert len(set(_shape_ids(slide).values())) == len(_shape_ids(slide))      # ids unique


def test_ours_shapes_keep_their_ids_when_theirs_collides():
    base = _deck()
    ours = _deck(add="ours box", animate=True)
    theirs = _deck(add="theirs box")
    s = find_plugin("a.pptx", base).merge(base, ours, theirs, "a.pptx", {"libreoffice": "off"})
    slide = parts(ok_output(s))["ppt/slides/slide1.xml"]
    ours_id = re.search(rb'<p:cNvPr id="(\d+)" name="TextBox \d+"/>(?:(?!<p:cNvPr).)*?ours box', slide, re.S).group(1)
    assert re.findall(rb'<p:spTgt spid="(\d+)"/>', slide) == [ours_id]


# ---------------------------------------------------------------- #4 tables changed on both branches

def _table_xml(data: bytes) -> bytes:
    return next(x for n, x in parts(data).items() if n.startswith("xl/tables/"))


def _xl_merge(mo, mt):
    import factory
    return find_plugin("b.xlsx").merge(factory.build(table=True), factory.build(mo, table=True),
                                       factory.build(mt, table=True), "b.xlsx", {"libreoffice": "off"})


def _extend_rows(wb):
    import factory
    factory.excel_insert_rows(wb, "Sales", 12)          # a new last row inside the table
    ws = wb["Sales"]
    ws["A12"], ws["B12"], ws["C12"], ws["D12"] = "Lakes", 1, 2, "=B12+C12"
    ws.tables["SalesTable"].ref = "A1:D12"


def _add_column(wb):
    ws = wb["Sales"]
    ws["E1"] = "Margin"
    for r in range(2, 12):
        ws[f"E{r}"] = r
    ws.tables["SalesTable"].ref = "A1:E11"


def test_table_extended_on_one_branch_and_widened_on_the_other():
    s = _xl_merge(_extend_rows, _add_column)
    out = ok_output(s)
    x = _table_xml(out)
    assert b'ref="A1:E12"' in x
    assert re.findall(rb'<tableColumn [^>]*name="([^"]*)"', x) == [b"Region", b"Q1", b"Q2", b"Total", b"Margin"]
    assert b'tableColumns count="5"' in x
    t = load_workbook(io.BytesIO(out))["Sales"].tables["SalesTable"]
    assert t.ref == "A1:E12"


def test_table_style_on_one_branch_rows_on_the_other():
    def style(wb):
        wb["Sales"].tables["SalesTable"].tableStyleInfo.name = "TableStyleLight1"
    x = _table_xml(ok_output(_xl_merge(style, _extend_rows)))
    assert b'ref="A1:D12"' in x and b'name="TableStyleLight1"' in x


def test_table_columns_added_at_the_same_place_on_both_branches_conflict():
    def other(wb):
        ws = wb["Sales"]
        ws["E1"] = "Cost"
        for r in range(2, 12):
            ws[f"E{r}"] = -r
        ws.tables["SalesTable"].ref = "A1:E11"
    s = _xl_merge(_add_column, other)
    assert s.conflicts
