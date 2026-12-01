import io
import zipfile

import pytest

from binarygit.core.errors import CorruptFileError, PasswordProtectedError, UnsafeArchiveError, UnsupportedFormatError
from binarygit.core.opc import CFB_MAGIC, Package
from binarygit.core.xmlutil import parse_xml, splice_children
from binarygit.formats.excel.parser import load_workbook

import factory


def test_parse_realistic_workbook():
    wb = load_workbook(factory.build(table=True, chart=True), "t")
    assert [s.name for s in wb.sheets] == ["Sales", "Summary", "Notes"]
    sales = wb.sheet("Sales")
    assert sales.cells[(1, 1)].value == "Region"
    assert sales.cells[(2, 2)].value == 100
    assert sales.cells[(2, 4)].formula == "B2+C2"
    assert sales.cells[(1, 1)].style_flat().get("font.b") == "1"
    assert sales.cells[(2, 2)].style_flat()["numFmt"] == "#,##0.00"
    assert "D2:D11" in sales.cond_formats
    assert "B2:C11" in sales.validations
    assert sales.tables and sales.tables[0].name == "SalesTable"
    assert wb.names[("salestotal", None)].value == "Sales!$D$12"
    assert wb.sheet("Summary").merged == {"A4:C4"}
    assert wb.sheet("Notes").rows[3]["hidden"] in ("1", "true")
    assert wb.features.get("charts") == 1


def test_shared_formulas_are_expanded():
    xlsx = factory.simple()

    def fn(parts):
        x = parts["xl/worksheets/sheet1.xml"].decode()
        x = x.replace('<c r="C1"><f>SUM(A1:A5)</f><v /></c>',
                      '<c r="C1"><f t="shared" ref="C1:C3" si="0">A1*2</f><v>2</v></c>')
        x = x.replace('<c r="B2" t="n"><v>20</v></c>',
                      '<c r="B2" t="n"><v>20</v></c><c r="C2"><f t="shared" si="0"/><v>4</v></c>')
        x = x.replace('<c r="B3" t="n"><v>30</v></c>',
                      '<c r="B3" t="n"><v>30</v></c><c r="C3"><f t="shared" si="0"/><v>6</v></c>')
        assert x.count('si="0"') == 3
        parts["xl/worksheets/sheet1.xml"] = x.encode()
    data = factory.rewrite(xlsx, fn)
    s = load_workbook(data).sheet("Sheet1")
    assert s.cells[(1, 3)].formula == "A1*2"
    assert s.cells[(2, 3)].formula == "A2*2"
    assert s.cells[(3, 3)].formula == "A3*2"
    assert s.cells[(3, 3)].value == 6


def test_corrupt_file():
    with pytest.raises(CorruptFileError):
        load_workbook(b"this is not a workbook", "x.xlsx")
    good = factory.simple()
    with pytest.raises(CorruptFileError):
        load_workbook(good[: len(good) // 2], "truncated.xlsx")


def test_password_protected_file_detected():
    blob = CFB_MAGIC + b"\x00" * 100 + "EncryptedPackage".encode("utf-16-le") + b"\x00" * 100
    with pytest.raises(PasswordProtectedError):
        load_workbook(blob, "secret.xlsx")


def test_legacy_cfb_is_not_open_xml():
    with pytest.raises(UnsupportedFormatError):
        Package.from_bytes(CFB_MAGIC + b"\x00" * 512, "old.xls")


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for k, v in entries.items():
            zf.writestr(k, v)
    return buf.getvalue()


@pytest.mark.parametrize("name", ["../evil.xml", "/abs.xml", "a/../../b.xml", "C:/win.xml"])
def test_path_traversal_rejected(name):
    data = _zip({"[Content_Types].xml": b"<Types/>", name: b"x"})
    with pytest.raises(UnsafeArchiveError):
        Package.from_bytes(data)


def test_zip_bomb_ratio_rejected():
    data = _zip({"[Content_Types].xml": b"<Types/>"})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", b"<Types/>")
        zf.writestr("bomb.xml", b"\x00" * (40 << 20))
    with pytest.raises(UnsafeArchiveError):
        Package.from_bytes(buf.getvalue())
    assert Package.from_bytes(data)


def test_xml_entities_rejected():
    with pytest.raises(UnsafeArchiveError):
        parse_xml(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>')


def test_relationship_targets_are_clamped_to_package_root():
    # RFC 3986: ".." above the root stays at the root (LibreOffice writes such targets)
    assert Package.resolve("", "../customXml/item1.xml") == "customXml/item1.xml"
    assert Package.resolve("xl/workbook.xml", "../../etc/passwd") == "etc/passwd"
    assert Package.resolve("xl/workbook.xml", "worksheets/sheet1.xml") == "xl/worksheets/sheet1.xml"
    with pytest.raises(UnsafeArchiveError):
        Package.resolve("xl/workbook.xml", "..")


def test_splice_preserves_unknown_content():
    doc = (b'<?xml version="1.0"?>\n<w xmlns="u" xmlns:mc="m" mc:Ignorable="x"><a/><b>1</b>'
           b'<mc:AlternateContent><z/></mc:AlternateContent><d/></w>')
    out = splice_children(doc, {"b": ["<b>2</b>"], "c": ["<c/>"], "d": []}, ["a", "b", "c", "d"])
    assert out == (b'<?xml version="1.0"?>\n<w xmlns="u" xmlns:mc="m" mc:Ignorable="x"><a/><b>2</b><c/>'
                   b'<mc:AlternateContent><z/></mc:AlternateContent></w>')
