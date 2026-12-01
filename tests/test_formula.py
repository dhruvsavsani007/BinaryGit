from binarygit.formats.excel import formula as fx
from binarygit.formats.excel.align import AxisMap


def test_shift_relative_respects_absolute_refs():
    assert fx.shift_relative("A1+$B$1+B$2+$C3", 2, 1) == "B3+$B$1+C$2+$C5"


def test_shift_relative_ranges_and_sheets():
    assert fx.shift_relative("SUM(A1:A5)*'My Sheet'!B2", 1, 0) == "SUM(A2:A6)*'My Sheet'!B3"


def test_strings_functions_and_structured_refs_untouched():
    f = 'IF(A1="B2",LOG10(C3),Table1[Col A1])'
    assert fx.shift_relative(f, 1, 0) == 'IF(A2="B2",LOG10(C4),Table1[Col A1])'


def test_shift_out_of_range_gives_ref_error():
    assert fx.shift_relative("A1", -1, 0) == "#REF!"


def test_remap_rows_inserted():
    m = AxisMap(10, 11, fwd={i: (i if i < 3 else i + 1) for i in range(1, 11)}, inserted=[3])
    out = fx.remap_axes("SUM(A1:A10)+B5+Other!B5", "S", "S", m.map, None)
    assert out == "SUM(A1:A11)+B6+Other!B5"


def test_remap_other_sheet_reference():
    m = AxisMap(10, 11, fwd={i: (i if i < 3 else i + 1) for i in range(1, 11)}, inserted=[3])
    assert fx.remap_axes("Data!B5*2", "Summary", "Data", m.map, None) == "Data!B6*2"
    assert fx.remap_axes("B5*2", "Summary", "Data", m.map, None) == "B5*2"


def test_remap_deleted_cell_becomes_ref_error():
    m = AxisMap(5, 4, fwd={1: 1, 2: 2, 3: None, 4: 3, 5: 4}, deleted=[3])
    assert fx.remap_axes("A3+SUM(A1:A5)", "S", "S", m.map, None) == "#REF!+SUM(A1:A4)"


def test_rename_sheets_quotes_and_swaps():
    assert fx.rename_sheets("Old!A1+'Old'!B2", {"Old": "New Name"}) == "'New Name'!A1+'New Name'!B2"
    assert fx.rename_sheets("A!A1+B!A1", {"A": "B", "B": "A"}) == "B!A1+A!A1"


def test_referenced_sheets_and_strip():
    assert fx.referenced_sheets("Sheet1!A1+'Q 2'!B3") == {"Sheet1", "Q 2"}
    assert fx.strip_refs("SUM(A1:A5)") == fx.strip_refs("SUM(A2:A9)")


def test_whole_column_and_row_ranges():
    assert fx.shift_relative("SUM(A:A)+SUM(1:1)", 1, 1) == "SUM(B:B)+SUM(2:2)"
