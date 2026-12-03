"""Phase 13: finer merges - Excel drawings, charts and threaded comments
object by object; Parquet without a key column."""

from __future__ import annotations

import io
import re
import zipfile

import pytest

from binarygit.core.registry import find_plugin


def ok(s) -> bytes:
    assert not s.conflicts, [(c.category, c.ref, c.description) for c in s.conflicts]
    out = s.build_output()
    rep = s.validate(out)
    assert rep.ok, rep.errors
    return out


def part(data: bytes, name: str) -> str:
    return zipfile.ZipFile(io.BytesIO(data)).read(name).decode()


def names(data: bytes) -> list[str]:
    return zipfile.ZipFile(io.BytesIO(data)).namelist()


# ---------------------------------------------------------------- drawings and charts (openpyxl-built)

def _png(color: str) -> io.BytesIO:
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (20, 20), color).save(b, "PNG")
    b.seek(0)
    return b


def wb(*, chart2=False, image=False, title="Sales", anchor="E2", series=1) -> bytes:
    pytest.importorskip("PIL")
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, LineChart, Reference
    from openpyxl.drawing.image import Image as XImg
    w = Workbook()
    ws = w.active
    ws.title = "Data"
    for i in range(1, 7):
        ws.append([f"m{i}", i * 10, i * 7, i * 3])
    c = BarChart()
    c.title = title
    for k in range(series):
        c.add_data(Reference(ws, min_col=2 + k, min_row=1, max_row=6), titles_from_data=True)
    ws.add_chart(c, anchor)
    if chart2:
        ln = LineChart()
        ln.title = "Trend"
        ln.add_data(Reference(ws, min_col=3, min_row=1, max_row=6))
        ws.add_chart(ln, "E20")
    if image:
        ws.add_image(XImg(_png("red")), "M2")
    out = io.BytesIO()
    w.save(out)
    return out.getvalue()


def test_picture_added_on_one_side_and_chart_on_the_other():
    p = find_plugin("a.xlsx")
    s = p.merge(wb(), wb(image=True), wb(chart2=True), "a.xlsx")
    out = ok(s)
    d = part(out, "xl/drawings/drawing1.xml")
    ids = re.findall(r'cNvPr id="(\d+)" name="([^"]*)"', d)
    assert sorted(n for _, n in ids) == ["Chart 1", "Chart 2", "Image 2"]
    assert len({i for i, _ in ids}) == 3                              # theirs' colliding id renumbered
    rels = part(out, "xl/drawings/_rels/drawing1.xml.rels")
    assert "media/image1.png" in rels and "charts/chart2.xml" in rels and "charts/chart1.xml" in rels
    for rid in re.findall(r'r:(?:id|embed)="([^"]+)"', d):
        assert f'Id="{rid}"' in rels
    assert any("object by object" in n.description for n in s.notes)


def test_chart_moved_on_one_side_and_picture_added_on_the_other():
    p = find_plugin("a.xlsx")
    out = ok(p.merge(wb(), wb(anchor="H5"), wb(image=True), "a.xlsx"))
    d = part(out, "xl/drawings/drawing1.xml")
    assert "<col>7</col>" in d and "<row>4</row>" in d and "Image 2" in d


def test_same_shape_moved_differently_is_one_shape_conflict():
    p = find_plugin("a.xlsx")
    s = p.merge(wb(), wb(anchor="H5"), wb(anchor="J9"), "a.xlsx")
    assert [c.category for c in s.conflicts] == ["shape"]
    s.resolve(s.conflicts[0].id, "theirs")
    out = s.build_output()
    assert s.validate(out).ok
    assert "<col>9</col>" in part(out, "xl/drawings/drawing1.xml")


def test_chart_title_and_series_changed_on_different_sides():
    p = find_plugin("a.xlsx")
    s = p.merge(wb(series=1), wb(series=1, title="Revenue"), wb(series=2), "a.xlsx")
    out = ok(s)
    c = part(out, "xl/charts/chart1.xml")
    assert "Revenue" in c and len(re.findall(r"<(?:c:)?ser>", c)) == 2


# ---------------------------------------------------------------- threaded comments (raw parts)

TC_NS = "http://schemas.microsoft.com/office/spreadsheetml/2018/threadedcomments"


def _with_threaded(base: bytes, comments: list[tuple[str, str, str]], persons: list[tuple[str, str]]) -> bytes:
    """Add a threadedComments part (and persons) to sheet1 of an openpyxl workbook."""
    z = zipfile.ZipFile(io.BytesIO(base))
    parts = {n: z.read(n) for n in z.namelist()}
    tc = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<ThreadedComments xmlns="{TC_NS}">'
          + "".join(f'<threadedComment ref="{ref}" dT="2026-01-01T00:00:00.00" personId="{{P1}}" id="{{{gid}}}">'
                    f"<text>{text}</text></threadedComment>" for gid, ref, text in comments)
          + "</ThreadedComments>")
    pe = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<personList xmlns="{TC_NS}">'
          + "".join(f'<person displayName="{n}" id="{{{pid}}}" userId="{n}" providerId="None"/>' for pid, n in persons)
          + "</personList>")
    parts["xl/threadedComments/threadedComment1.xml"] = tc.encode()
    parts["xl/persons/person.xml"] = pe.encode()
    rel_t = "http://schemas.microsoft.com/office/2017/10/relationships/threadedComment"
    rel_p = "http://schemas.microsoft.com/office/2017/10/relationships/person"
    sr = "xl/worksheets/_rels/sheet1.xml.rels"
    srels = parts.get(sr, b'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"></Relationships>').decode()
    srels = srels.replace("</Relationships>", f'<Relationship Id="rIdTC" Type="{rel_t}" Target="../threadedComments/threadedComment1.xml"/></Relationships>')
    parts[sr] = srels.encode()
    wr = parts["xl/_rels/workbook.xml.rels"].decode().replace(
        "</Relationships>", f'<Relationship Id="rIdPE" Type="{rel_p}" Target="persons/person.xml"/></Relationships>')
    parts["xl/_rels/workbook.xml.rels"] = wr.encode()
    ct = parts["[Content_Types].xml"].decode().replace(
        "</Types>", '<Override PartName="/xl/threadedComments/threadedComment1.xml" '
                    'ContentType="application/vnd.ms-excel.threadedcomments+xml"/>'
                    '<Override PartName="/xl/persons/person.xml" ContentType="application/vnd.ms-excel.person+xml"/></Types>')
    parts["[Content_Types].xml"] = ct.encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zz:
        for n, d in parts.items():
            zz.writestr(n, d)
    return out.getvalue()


def _plain() -> bytes:
    from openpyxl import Workbook
    w = Workbook()
    w.active.append(["a", 1])
    out = io.BytesIO()
    w.save(out)
    return out.getvalue()


def test_threaded_comments_added_on_both_sides_and_edited():
    p = find_plugin("a.xlsx")
    plain = _plain()
    base = _with_threaded(plain, [("A-1", "A1", "first")], [("P1", "Ann")])
    ours = _with_threaded(plain, [("A-1", "A1", "first (edited)"), ("B-2", "B2", "ours")], [("P1", "Ann")])
    theirs = _with_threaded(plain, [("A-1", "A1", "first"), ("C-3", "C3", "theirs")], [("P1", "Ann"), ("P2", "Bob")])
    out = ok(p.merge(base, ours, theirs, "a.xlsx"))
    tc = part(out, "xl/threadedComments/threadedComment1.xml")
    assert "first (edited)" in tc and ">ours<" in tc and ">theirs<" in tc
    assert "Bob" in part(out, "xl/persons/person.xml")
    s = p.merge(base, _with_threaded(plain, [("A-1", "A1", "X")], [("P1", "Ann")]),
                _with_threaded(plain, [("A-1", "A1", "Y")], [("P1", "Ann")]), "a.xlsx")
    assert [(c.category, c.ours, c.theirs) for c in s.conflicts] == [("comment", "X", "Y")]


# ---------------------------------------------------------------- Parquet without a key column

def _pq(cols: dict) -> bytes:
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    b = io.BytesIO()
    pq.write_table(pa.table(cols), b, compression="snappy")
    return b.getvalue()


def _rows(data: bytes) -> list[tuple]:
    import pyarrow.parquet as pq
    return [tuple(r.values()) for r in pq.read_table(io.BytesIO(data)).to_pylist()]


BASE_PQ = {"city": ["Oslo", "Rome", "Lima", "Kyiv", "Pune"], "pop": [700, 2800, 9700, 2900, 3100],
           "country": ["NO", "IT", "PE", "UA", "IN"]}


def _edit(rows: list[tuple]) -> bytes:
    return _pq({"city": [r[0] for r in rows], "pop": [r[1] for r in rows], "country": [r[2] for r in rows]})


def test_parquet_without_key_edits_inserts_and_deletes_from_both_sides():
    p = find_plugin("x.parquet")
    base_rows = list(zip(*BASE_PQ.values(), strict=True))
    ours = list(base_rows)
    ours[1] = ("Rome", 2870, "IT")                         # ours edits Rome's population
    ours.insert(3, ("Cork", 210, "IE"))                    # and inserts a row after Lima
    theirs = list(base_rows)
    theirs[4] = ("Pune", 3100, "India")                    # theirs edits Pune's country
    del theirs[0]                                          # and deletes Oslo
    theirs.append(("Nuuk", 19, "GL"))
    s = p.merge(_edit(base_rows), _edit(ours), _edit(theirs), "x.parquet")
    out = ok(s)
    assert _rows(out) == [("Rome", 2870, "IT"), ("Lima", 9700, "PE"), ("Cork", 210, "IE"), ("Kyiv", 2900, "UA"),
                          ("Pune", 3100, "India"), ("Nuuk", 19, "GL")]
    assert any("matched by their content" in n.description for n in s.notes)


def test_parquet_without_key_same_cell_conflict_and_deleted_vs_changed():
    p = find_plugin("x.parquet")
    base_rows = list(zip(*BASE_PQ.values(), strict=True))
    ours, theirs = list(base_rows), list(base_rows)
    ours[2] = ("Lima", 9800, "PE")
    theirs[2] = ("Lima", 9900, "PE")
    s = p.merge(_edit(base_rows), _edit(ours), _edit(theirs), "x.parquet")
    assert [(c.category, c.ours, c.theirs) for c in s.conflicts] == [("cell_value", 9800, 9900)]
    ours, theirs = list(base_rows), list(base_rows)
    ours[3] = ("Kyiv", 3000, "UA")
    del theirs[3]
    s = p.merge(_edit(base_rows), _edit(ours), _edit(theirs), "x.parquet")
    assert [c.category for c in s.conflicts] == ["row"]
    s.resolve(s.conflicts[0].id, "ours")
    assert ("Kyiv", 3000, "UA") in _rows(s.build_output())
    assert [r[0] for r in _rows(s.build_output())] == ["Oslo", "Rome", "Lima", "Kyiv", "Pune"]
