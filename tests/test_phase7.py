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
