"""Read-only support for legacy binary workbooks.

* .xls  (BIFF8)  via xlrd      - values only
* .xlsb (BIFF12) via pyxlsb    - values only

Both formats are binary record streams; rewriting them safely would require
a full BIFF writer, so these plugins **never merge**.  The merge driver
reports a conflict and leaves "ours" untouched for the user to resolve in
Excel (or convert to .xlsx).
"""

from __future__ import annotations

import io

from binarygit.core.errors import CorruptFileError, PasswordProtectedError, UnsupportedFormatError
from binarygit.core.model import FileDiff
from binarygit.core.opc import cfb_is_encrypted_ooxml, sniff
from binarygit.core.plugin import Capabilities, FormatPlugin
from binarygit.formats.grid import Grid, diff_grids


def _sheets_xls(data: bytes) -> dict[str, Grid]:
    try:
        import xlrd
    except ImportError as exc:
        raise UnsupportedFormatError("Reading .xls requires the optional 'xlrd' package "
                                     "(pip install binarygit[legacy])") from exc
    if sniff(data) == "cfb" and cfb_is_encrypted_ooxml(data):
        raise PasswordProtectedError("Workbook is password-protected")
    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        if "encrypt" in msg.lower() or "password" in msg.lower():
            raise PasswordProtectedError(f"Workbook is password-protected: {msg}") from exc
        raise CorruptFileError(f"Cannot read .xls workbook: {msg}") from exc
    out: dict[str, Grid] = {}
    for sh in book.sheets():
        g: Grid = {}
        for r in range(sh.nrows):
            for c in range(sh.ncols):
                v = sh.cell_value(r, c)
                if v not in ("", None):
                    g[(r + 1, c + 1)] = v
        out[sh.name] = g
    return out


def _sheets_xlsb(data: bytes) -> dict[str, Grid]:
    try:
        import pyxlsb
    except ImportError as exc:
        raise UnsupportedFormatError("Reading .xlsb requires the optional 'pyxlsb' package "
                                     "(pip install binarygit[legacy])") from exc
    from binarygit.core.opc import Package
    Package.from_bytes(data, "xlsb")   # safety checks on the archive first
    out: dict[str, Grid] = {}
    try:
        with pyxlsb.open_workbook(io.BytesIO(data)) as wb:
            for name in wb.sheets:
                g: Grid = {}
                with wb.get_sheet(name) as sh:
                    for row in sh.rows(sparse=True):
                        for cell in row:
                            if cell.v not in (None, ""):
                                g[(cell.r + 1, cell.c + 1)] = cell.v
                out[name] = g
    except Exception as exc:  # noqa: BLE001
        raise CorruptFileError(f"Cannot read .xlsb workbook: {exc}") from exc
    return out


class _LegacyBase(FormatPlugin):
    capabilities = Capabilities(diff=True, merge=False, textconv=True, visual="grid")
    priority = 60
    reader = staticmethod(_sheets_xls)

    def diff(self, old, new, path="", old_label="old", new_label="new", options=None) -> FileDiff:
        fd = FileDiff(path=path, format=self.name, old_label=old_label, new_label=new_label)
        a = self.reader(old) if old is not None else {}
        b = self.reader(new) if new is not None else {}
        views = []
        for name in list(a) + [n for n in b if n not in a]:
            views.append(diff_grids(fd, name, a.get(name), b.get(name)))
        fd.identical = not fd.changes
        fd.warnings.append(f"{self.label}: values only - formulas and formatting are not inspected; merging is not supported.")
        fd.view = {"kind": "grid", "sheets": views, "features": {}}
        return fd

    def merge(self, base, ours, theirs, path="", options=None):
        raise UnsupportedFormatError(f"{self.label} files cannot be merged safely. Convert to .xlsx, or resolve the "
                                     f"conflict by choosing one version.")

    def textconv(self, data: bytes, path: str = "") -> str:
        lines = []
        for name, g in self.reader(data).items():
            lines.append(f'[sheet "{name}"]')
            from binarygit.formats.excel.refs import ref
            for (r, c) in sorted(g):
                lines.append(f"{ref(r, c)} = {g[(r, c)]!r}")
        return "\n".join(lines) + "\n"


class XlsPlugin(_LegacyBase):
    name = "xls"
    label = "Excel 97-2003 (.xls)"
    extensions = (".xls", ".xlt")
    reader = staticmethod(_sheets_xls)


class XlsbPlugin(_LegacyBase):
    name = "xlsb"
    label = "Excel binary workbook (.xlsb)"
    extensions = (".xlsb",)
    reader = staticmethod(_sheets_xlsb)
