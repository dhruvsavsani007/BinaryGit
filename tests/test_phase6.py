"""Phase 6: regressions found by the generated corpus (tools/make_corpus.py)."""

import io

from openpyxl import Workbook, load_workbook
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont

from binarygit.core.registry import find_plugin


def _book(n: int, m: int = 2) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws["A1"] = CellRichText([TextBlock(InlineFont(b=True), "bold"), " and ", TextBlock(InlineFont(i=True), "italic")])
    ws["B1"] = n
    ws["B2"] = m
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_inline_rich_text_survives_merge_into_shared_strings():
    """openpyxl writes rich text inline (<is>); the merge writes it to sharedStrings (<si>).
    Validation must treat both as the same content."""
    base = _book(1)
    ours = _book(2)
    theirs = _book(1, 3)
    p = find_plugin("a.xlsx", base)
    s = p.merge(base, ours, theirs, "a.xlsx", {"libreoffice": "off"})
    assert not s.conflicts
    out = s.build_output()
    rep = s.validate(out)
    assert rep.ok, rep.errors
    ws = load_workbook(io.BytesIO(out), rich_text=True).active
    assert str(ws["A1"].value) == "bold and italic" and isinstance(ws["A1"].value, CellRichText)
    assert (ws["B1"].value, ws["B2"].value) == (2, 3)
    # a cell that only moved from inline to shared storage is not a change
    refs = [c.ref for c in p.diff(ours, out, "a.xlsx").changes]
    assert not any(str(r).endswith("A1") for r in refs), refs


FAKE_SOFFICE = r'''
import subprocess, sys, time
from pathlib import Path
from urllib.parse import unquote, urlparse
args = sys.argv[1:]
url = next(a for a in args if a.startswith("-env:")).split("=", 1)[1]
path = unquote(urlparse(url).path)
profile = Path(path.lstrip("/") if sys.platform == "win32" else path)
out_dir = Path(args[args.index("--outdir") + 1])
src = Path(args[-1])
profile.mkdir(parents=True, exist_ok=True)
lock = profile / "lock.dat"
# like soffice.bin: a process that outlives the launcher and keeps a profile file open
subprocess.Popen([sys.executable, "-c", f"f = open({str(lock)!r}, 'w'); import time; time.sleep(4)"],
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(100):
    if lock.exists():
        break
    time.sleep(0.05)
time.sleep(0.3)
out_dir.mkdir(parents=True, exist_ok=True)
(out_dir / "merged.xlsx").write_bytes(src.read_bytes())
'''


def test_libreoffice_conversion_survives_a_lingering_soffice_process(tmp_path):
    """The intermittent LibreOffice failure: soffice.bin still holding its profile on Windows
    made the temporary-folder cleanup raise after a successful conversion."""
    import sys

    from binarygit.formats.excel.external import convert_with_libreoffice
    script = tmp_path / "fake_soffice.py"
    script.write_text(FAKE_SOFFICE, encoding="utf-8")
    if sys.platform == "win32":
        wrapper = tmp_path / "soffice.bat"
        wrapper.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        wrapper = tmp_path / "soffice"
        wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        wrapper.chmod(0o755)
    data = _book(1)
    assert convert_with_libreoffice(data, str(wrapper), ".xlsx", timeout=60) == data
