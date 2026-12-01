import pytest

from binarygit.core.errors import UnsupportedFormatError
from binarygit.core.registry import find_plugin, get_plugin
from binarygit.formats.csv_plugin import parse_csv

CSV_BASE = b"id,name,qty\r\n1,apple,10\r\n2,pear,20\r\n3,plum,30\r\n"


def test_plugin_selection():
    assert find_plugin("a.xlsx").name == "excel"
    assert find_plugin("a.XLSM").name == "excel"
    assert find_plugin("a.xls").name == "xls"
    assert find_plugin("a.xlsb").name == "xlsb"
    assert find_plugin("a.csv").name == "csv"
    assert find_plugin("a.pdf").name == "opaque"


def test_csv_diff_and_row_insert():
    p = get_plugin("csv")
    new = b"id,name,qty\r\n1,apple,10\r\n9,kiwi,5\r\n2,pear,25\r\n3,plum,30\r\n"
    fd = p.diff(CSV_BASE, new, "f.csv")
    kinds = [(c.kind, c.ref) for c in fd.changes]
    assert ("row_inserted", "3") in kinds
    assert ("value_changed", "C4") in kinds


def test_csv_merge_independent_and_conflict():
    p = get_plugin("csv")
    ours = CSV_BASE.replace(b"apple,10", b"apple,11")
    theirs = CSV_BASE.replace(b"plum,30", b"plum,33")
    s = p.merge(CSV_BASE, ours, theirs, "f.csv")
    assert not s.conflicts
    out = s.build_output()
    assert b"apple,11" in out and b"plum,33" in out and b"\r\n" in out
    assert s.validate(out).ok
    s2 = p.merge(CSV_BASE, ours, CSV_BASE.replace(b"apple,10", b"apple,12"), "f.csv")
    assert [c.category for c in s2.conflicts] == ["cell_value"]
    s2.resolve(s2.conflicts[0].id, "manual", "99")
    assert parse_csv(s2.build_output())[0][(2, 3)] == "99"


def test_opaque_merge_rules():
    p = get_plugin("opaque")
    s = p.merge(b"base", b"base", b"theirs", "x.bin")
    assert not s.conflicts and s.build_output() == b"theirs"
    s = p.merge(b"base", b"ours", b"theirs", "x.bin")
    assert s.conflicts and s.conflicts[0].category == "binary"
    s.resolve(s.conflicts[0].id, "ours")
    assert s.build_output() == b"ours"


def test_legacy_formats_refuse_to_merge():
    with pytest.raises(UnsupportedFormatError):
        get_plugin("xls").merge(b"", b"", b"", "a.xls")
    with pytest.raises(UnsupportedFormatError):
        get_plugin("xlsb").merge(b"", b"", b"", "a.xlsb")
