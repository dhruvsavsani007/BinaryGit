"""Phase 12: LibreOffice catches up - word-level paragraph merge for .odt /
.odp, row and column alignment for .ods."""

from __future__ import annotations

import io
import zipfile

from binarygit.core.registry import find_plugin
from tests.test_phase11 import NS, PARAS, odt

ODS_MT = "application/vnd.oasis.opendocument.spreadsheet"


def ok(s) -> bytes:
    assert not s.conflicts, [(c.ref, c.description) for c in s.conflicts]
    out = s.build_output()
    rep = s.validate(out)
    assert rep.ok, rep.errors
    return out


def content(data: bytes) -> str:
    return zipfile.ZipFile(io.BytesIO(data)).read("content.xml").decode()


# ---------------------------------------------------------------- word-level paragraphs

def test_odt_two_edits_in_one_paragraph_merge_word_by_word():
    p = find_plugin("a.odt")
    base = odt(PARAS)
    ours = odt(["First paragraph about the new plan."] + PARAS[1:], bold_name="T5")
    theirs = odt(["First paragraph about the plan, revised."] + PARAS[1:], rsid="00777")
    s = p.merge(base, ours, theirs, "a.odt")
    out = ok(s)
    assert "First paragraph about the new plan, revised." in p.textconv(out, "a.odt")
    assert any("combined both branches" in n.description for n in s.notes)


def test_odt_bold_on_one_side_and_text_edit_on_the_other():
    p = find_plugin("a.odt")
    base = odt(PARAS)
    ours = odt([PARAS[0], "Second *bold paragraph* here.", PARAS[2]])          # bold extended
    theirs = odt([PARAS[0], "Second *bold* paragraph here now.", PARAS[2]], bold_name="T8")
    out = ok(p.merge(base, ours, theirs, "a.odt"))
    xml = content(out)
    assert ">bold paragraph</text:span> here now.</text:p>" in xml


def test_odt_overlapping_word_edits_still_conflict():
    p = find_plugin("a.odt")
    base = odt(PARAS)
    s = p.merge(base, odt(["First paragraph about the big plan."] + PARAS[1:]),
                odt(["First paragraph about the small plan."] + PARAS[1:]), "a.odt")
    assert len(s.conflicts) == 1 and s.conflicts[0].category == "paragraph"


def test_odt_session_only_spans_are_ignored():
    """LibreOffice wraps typed text in a span whose style only records the
    editing session (rsid); that span must not block a word-level merge."""
    from binarygit.formats.odf import write_odf
    from tests.test_phase11 import ODT_MT

    def doc(body: str) -> bytes:
        c = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {NS} office:version="1.3">'
             '<office:automatic-styles><style:style style:name="T1" style:family="text">'
             '<style:text-properties officeooo:rsid="0012ab"/></style:style></office:automatic-styles>'
             f'<office:body><office:text>{body}</office:text></office:body></office:document-content>').encode()
        st = f'<?xml version="1.0" encoding="UTF-8"?><office:document-styles {NS}><office:styles/></office:document-styles>'
        return write_odf(ODT_MT, {"content.xml": c, "styles.xml": st.encode()}, ["content.xml", "styles.xml"])
    base = doc('<text:p text:style-name="Standard">one two three four</text:p>')
    ours = doc('<text:p text:style-name="Standard">one <text:span text:style-name="T1">TWO</text:span> three four</text:p>')
    theirs = doc('<text:p text:style-name="Standard">one two three <text:span text:style-name="T1">FOUR</text:span></text:p>')
    p = find_plugin("a.odt")
    out = ok(p.merge(base, ours, theirs, "a.odt"))
    assert "one TWO three FOUR" in p.textconv(out, "a.odt")


# ---------------------------------------------------------------- .ods grids

def _cell(v) -> str:
    if v is None:
        return "<table:table-cell/>"
    if isinstance(v, str) and v.startswith("of:="):
        return (f'<table:table-cell table:formula="{v}" office:value-type="float" office:value="0">'
                "<text:p>0</text:p></table:table-cell>")
    if isinstance(v, (int, float)):
        return f'<table:table-cell office:value-type="float" office:value="{v}"><text:p>{v}</text:p></table:table-cell>'
    return f'<table:table-cell office:value-type="string"><text:p>{v}</text:p></table:table-cell>'


def _row(cells: list) -> str:
    out, i = [], 0
    while i < len(cells):                       # compress like LibreOffice
        j = i
        while j + 1 < len(cells) and cells[j + 1] == cells[i]:
            j += 1
        c = _cell(cells[i])
        if j > i:
            c = c.replace("<table:table-cell", f'<table:table-cell table:number-columns-repeated="{j - i + 1}"', 1)
        out.append(c)
        i = j + 1
    pad = 1024 - len(cells)
    return ("<table:table-row>" + "".join(out)
            + f'<table:table-cell table:number-columns-repeated="{pad}"/></table:table-row>')


def ods(sheets: dict[str, list[list]]) -> bytes:
    from binarygit.formats.odf import write_odf
    body = ""
    for name, rows in sheets.items():
        body += (f'<table:table table:name="{name}"><table:table-column table:number-columns-repeated="1024"/>'
                 + "".join(_row(r) for r in rows)
                 + f'<table:table-row table:number-rows-repeated="{1048576 - len(rows)}">'
                   '<table:table-cell table:number-columns-repeated="1024"/></table:table-row></table:table>')
    c = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {NS} office:version="1.3">'
         f'<office:automatic-styles/><office:body><office:spreadsheet>{body}</office:spreadsheet></office:body>'
         '</office:document-content>').encode()
    st = f'<?xml version="1.0" encoding="UTF-8"?><office:document-styles {NS}><office:styles/></office:document-styles>'
    return write_odf(ODS_MT, {"content.xml": c, "styles.xml": st.encode()}, ["content.xml", "styles.xml"])


def grid(data: bytes, sheet: str = "Data") -> dict:
    from binarygit.formats.odf import OdfPackage, sheet_grids
    return sheet_grids(OdfPackage(data))[sheet]


BASE = [["id", "name", "qty"], [1, "apple", 10], [2, "pear", 20], [3, "plum", 30], [4, "fig", 40],
        ["total", None, "of:=SUM([.C2:.C5])"]]


def test_ods_row_inserted_on_one_side_moves_the_other_sides_edit():
    p = find_plugin("a.ods")
    base = ods({"Data": BASE})
    ours_rows = BASE[:2] + [[9, "kiwi", 90]] + BASE[2:5] + [["total", None, "of:=SUM([.C2:.C6])"]]
    theirs_rows = [r[:] for r in BASE]
    theirs_rows[4][2] = 44                                       # fig qty, row 5
    out = ok(p.merge(base, ods({"Data": ours_rows}), ods({"Data": theirs_rows}), "a.ods"))
    g = grid(out)
    assert g[(3, 2)] == "kiwi" and g[(6, 2)] == "fig" and g[(6, 3)] == 44
    assert g[(7, 3)] == "of:=SUM([.C2:.C6])"


def test_ods_formula_added_by_theirs_follows_rows_and_columns_ours_inserted():
    p = find_plugin("a.ods")
    base = ods({"Data": BASE})
    ours_rows = [r[:1] + [None] + r[1:] for r in BASE]            # column B inserted
    ours_rows[0][1] = "new"
    ours_rows.insert(1, ["x", "y", "z", "w"])                    # and a row above the data
    ours_rows[-1][3] = "of:=SUM([.D3:.D6])"
    theirs_rows = [r[:] for r in BASE] + [["max", None, "of:=MAX([.C2:.C5])"]]
    s = p.merge(base, ods({"Data": ours_rows}), ods({"Data": theirs_rows}), "a.ods")
    g = grid(ok(s))
    assert g[(8, 1)] == "max" and g[(8, 4)] == "of:=MAX([.D3:.D6])"
    assert g[(7, 4)] == "of:=SUM([.D3:.D6])"
    assert any("moved the other branch" in n.description for n in s.notes)


def test_ods_rows_inserted_on_both_sides_and_repeated_cells():
    p = find_plugin("a.ods")
    rows = [["k", "a", "a", "a", "a"]] + [[i, "v", "v", "v", "v"] for i in range(1, 9)]
    base = ods({"Data": rows})
    ours = [r[:] for r in rows]
    ours.insert(2, ["o1", "o", "o", "o", "o"])
    ours[0][2] = "A2"                                             # edit inside a repeated run
    theirs = [r[:] for r in rows]
    theirs.insert(7, ["t1", "t", "t", "t", "t"])
    theirs[0][4] = "A4"
    g = grid(ok(p.merge(base, ods({"Data": ours}), ods({"Data": theirs}), "a.ods")))
    col1 = [g.get((r, 1)) for r in range(1, 12)]
    assert col1 == ["k", 1, "o1", 2, 3, 4, 5, 6, "t1", 7, 8]
    assert [g[(1, c)] for c in range(2, 6)] == ["a", "A2", "a", "A4"]


def test_ods_same_cell_conflict_after_alignment_and_manual_value():
    p = find_plugin("a.ods")
    base = ods({"Data": BASE})
    ours_rows = [["header row"]] + [r[:] for r in BASE]
    ours_rows[3][1] = "PEAR"
    ours_rows[-1][2] = "of:=SUM([.C3:.C6])"
    theirs_rows = [r[:] for r in BASE]
    theirs_rows[2][1] = "Pear!"
    s = p.merge(base, ods({"Data": ours_rows}), ods({"Data": theirs_rows}), "a.ods")
    assert [(c.ref, c.ours, c.theirs) for c in s.conflicts] == [("B4", "PEAR", "Pear!")]
    s.resolve(s.conflicts[0].id, "manual", "Pear (both)")
    out = s.build_output()
    assert s.validate(out).ok
    assert grid(out)[(4, 2)] == "Pear (both)"


def test_ods_other_sheets_formula_follows_rows_moved_in_a_sheet_only_ours_changed():
    p = find_plugin("a.ods")
    base = ods({"Data": BASE, "Report": [["fig"], ["of:=[$Data.C5]"]]})
    ours_rows = [["header row"]] + [r[:] for r in BASE]
    ours_rows[-1][2] = "of:=SUM([.C3:.C6])"
    ours = ods({"Data": ours_rows, "Report": [["fig"], ["of:=[$Data.C6]"]]})
    theirs = ods({"Data": BASE, "Report": [["fig", "pear"], ["of:=[$Data.C5]", "of:=[$Data.C3]"]]})
    g = grid(ok(p.merge(base, ours, theirs, "a.ods")), "Report")
    assert g[(2, 1)] == "of:=[$Data.C6]" and g[(2, 2)] == "of:=[$Data.C4]"


def test_ods_translate_references():
    from binarygit.formats.excel.align import AxisMap
    from binarygit.formats.odsgrid import translate
    rows = AxisMap(10, 11, fwd={i: i + (i >= 3) for i in range(1, 11)}, inserted=[3])
    cols = AxisMap.identity(5)
    maps = {"Data": (rows, cols), "Other Sheet": (AxisMap.identity(9), AxisMap.identity(9))}
    f = "of:=SUM([.A1:.B5])+[.$C$7]+['Other Sheet'.A5]+[$Data.A9]&\"[.A9]\""
    assert translate(f, "Data", maps) == "of:=SUM([.A1:.B6])+[.$C$8]+['Other Sheet'.A5]+[$Data.A10]&\"[.A9]\""
    gone = AxisMap(10, 9, fwd={i: (None if i == 4 else i - (i > 4)) for i in range(1, 11)}, deleted=[4])
    assert translate("of:=[.A4]", "Data", {"Data": (gone, cols)}) is None
    assert translate("of:=SUM([.A4:.A6])", "Data", {"Data": (gone, cols)}) == "of:=SUM([.A4:.A5])"


def test_ods_row_deleted_on_one_side_and_edited_on_the_other_conflicts():
    p = find_plugin("a.ods")
    base = ods({"Data": BASE})
    ours_rows = [r[:] for r in BASE]
    del ours_rows[2]                                              # pear deleted
    ours_rows[-1][2] = "of:=SUM([.C2:.C4])"
    theirs_rows = [r[:] for r in BASE]
    theirs_rows[2][2] = 25                                        # pear's qty changed
    s = p.merge(base, ods({"Data": ours_rows}), ods({"Data": theirs_rows}), "a.ods")
    assert s.conflicts


def test_odf_auto_updating_date_fields_are_save_noise():
    """LibreOffice refills a footer's current-date/time field on every save
    (newer versions show the time too): not a change, not a conflict.  A fixed
    date field is content."""
    from binarygit.formats.odf import write_odf
    from tests.test_phase11 import ODT_MT

    def doc(field: str, body: str = "Hello") -> bytes:
        styles = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-styles {NS}><office:styles/>'
                  '<office:master-styles><style:master-page style:name="Default"><style:footer>'
                  f'<text:p>Printed {field}</text:p></style:footer></style:master-page></office:master-styles>'
                  '</office:document-styles>')
        content = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {NS}><office:body><office:text>'
                   f'<text:p>{body}</text:p></office:text></office:body></office:document-content>')
        return write_odf(ODT_MT, {"content.xml": content.encode(), "styles.xml": styles.encode()},
                         ["content.xml", "styles.xml"])

    def date(value: str, shown: str, fixed: bool = False) -> str:
        return (f'<text:date style:data-style-name="D1" text:date-value="{value}"'
                + (' text:fixed="true"' if fixed else "") + f">{shown}</text:date>")
    p = find_plugin("a.odt")
    a = doc(date("2026-12-02T10:00:01", "02/12/2026 10:00:01"))
    b = doc(date("2026-12-04T10:42:13", "04/12/2026 10:42:13"))           # what a re-save does
    assert p.diff(a, b, "a.odt").identical
    out = ok(p.merge(a, doc(date("2026-12-04T10:42:13", "04/12/2026 10:42:13"), "Hello there"),
                     doc(date("2026-12-04T10:42:19", "04/12/2026 10:42:19")), "a.odt"))
    assert "Hello there" in p.textconv(out, "a.odt")
    fixed_a = doc(date("2026-12-02", "02/12/2026", fixed=True))
    fixed_b = doc(date("2026-12-04", "04/12/2026", fixed=True))
    assert not p.diff(fixed_a, fixed_b, "a.odt").identical               # typed by someone: a change


def test_odf_unused_automatic_styles_and_manifest_order_are_save_noise():
    """Newer LibreOffice writes leftover automatic styles nothing uses on some
    saves and not on others, and orders the manifest differently: neither is
    a change.  A change to a style that is used still is."""
    from binarygit.formats.odf import OdfPackage, doc_key, used_auto_styles
    p = find_plugin("a.odt")
    base = odt(PARAS)

    def with_parts(data: bytes, edit) -> bytes:
        from binarygit.formats.odf import write_odf
        z = zipfile.ZipFile(io.BytesIO(data))
        parts = {n: z.read(n) for n in z.namelist() if n != "mimetype"}
        edit(parts)
        return write_odf(z.read("mimetype").decode(), parts, list(parts))

    def add_unused(parts):
        parts["content.xml"] = parts["content.xml"].replace(
            b"</office:automatic-styles>",
            b'<style:style style:name="T99" style:family="text"><style:text-properties fo:color="#ff0000"/>'
            b"</style:style></office:automatic-styles>")

    def reorder_manifest(parts):
        m = parts["META-INF/manifest.xml"].decode()
        a = '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
        b = '<manifest:file-entry manifest:full-path="styles.xml" manifest:media-type="text/xml"/>'
        parts["META-INF/manifest.xml"] = m.replace(a + b, b + a).encode()
    noisy = with_parts(base, lambda parts: (add_unused(parts), reorder_manifest(parts)))
    assert p.diff(base, noisy, "a.odt").identical
    a, b = OdfPackage(base), OdfPackage(noisy)
    assert doc_key(a.doc("META-INF/manifest.xml").root) == doc_key(b.doc("META-INF/manifest.xml").root)
    assert len(used_auto_styles(b.doc("content.xml").root)) == 1          # only the bold style is used
    # the bold style (used by paragraph 2) made red: a real formatting change
    recoloured = with_parts(base, lambda parts: parts.__setitem__("content.xml", parts["content.xml"].replace(
        b'fo:font-weight="bold"', b'fo:font-weight="bold" fo:color="#ff0000"')))
    assert not p.diff(base, recoloured, "a.odt").identical


def test_libreoffice_24_round_trip_flips_are_save_noise():
    """LibreOffice 24.2 flips two things on every save of an unchanged file:
    the anchor of vertical (top-to-bottom) text swaps its axes - (center, top)
    <-> (right, middle) - and a default style's plain left-to-right writing
    mode is written on every second save only.  Neither is a change; a real
    anchor move, the same swap on horizontal text and another writing mode are."""
    from binarygit.formats.odf import OdfPackage, doc_key, vertical_anchors, write_odf
    from tests.test_phase11 import ODT_MT

    def doc(h: str, v: str, mode: str = "tb-rl", default_wm: str | None = "lr-tb") -> bytes:
        wm = f' style:writing-mode="{default_wm}"' if default_wm else ""
        styles = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-styles {NS} '
                  'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"><office:styles>'
                  f'<style:default-style style:family="graphic"><style:paragraph-properties{wm}/></style:default-style>'
                  '</office:styles><office:automatic-styles>'
                  '<style:style style:name="Mpr1" style:family="presentation">'
                  f'<style:graphic-properties draw:textarea-horizontal-align="{h}" draw:textarea-vertical-align="{v}"/>'
                  f'<style:paragraph-properties style:writing-mode="{mode}"/></style:style></office:automatic-styles>'
                  '<office:master-styles><style:master-page style:name="M"><draw:frame presentation:style-name="Mpr1" '
                  'xmlns:presentation="urn:oasis:names:tc:opendocument:xmlns:presentation:1.0"/></style:master-page>'
                  '</office:master-styles></office:document-styles>')
        content = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {NS}><office:body><office:text>'
                   '<text:p>Hello</text:p></office:text></office:body></office:document-content>')
        return write_odf(ODT_MT, {"content.xml": content.encode(), "styles.xml": styles.encode()},
                         ["content.xml", "styles.xml"])

    def key(data: bytes) -> str:
        return doc_key(OdfPackage(data).doc("styles.xml").root)
    p = find_plugin("a.odt")
    assert key(doc("center", "top")) == key(doc("right", "middle"))                 # one vertical anchor
    assert p.diff(doc("center", "top"), doc("right", "middle"), "a.odt").identical
    assert key(doc("right", "top")) == key(doc("right", "top", default_wm=None))    # default lr-tb == none
    assert key(doc("center", "top")) != key(doc("left", "bottom"))                  # really moved
    assert key(doc("center", "top", "lr-tb")) != key(doc("right", "middle", "lr-tb"))  # horizontal text
    assert key(doc("right", "top", default_wm="rl-tb")) != key(doc("right", "top", default_wm=None))
    assert vertical_anchors(OdfPackage(doc("right", "middle")).doc("styles.xml").root) == 0   # already normalised on read
