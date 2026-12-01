"""Excel (Open XML) format plugin."""

from __future__ import annotations

from binarygit.core.model import FileDiff, MergeSession
from binarygit.core.plugin import Capabilities, FormatPlugin
from binarygit.formats.excel.diff import diff_workbooks
from binarygit.formats.excel.merge import ExcelMergeSession
from binarygit.formats.excel.parser import load_workbook
from binarygit.formats.excel.textconv import workbook_to_text

EXCEL_EXTS = (".xlsx", ".xlsm", ".xltx", ".xltm")


class ExcelPlugin(FormatPlugin):
    name = "excel"
    label = "Excel workbook (Open XML)"
    extensions = EXCEL_EXTS
    capabilities = Capabilities(diff=True, merge=True, textconv=True, visual="grid")
    priority = 100

    def detect(self, data: bytes | None, path: str) -> bool:
        # route by extension: a corrupt .xlsx must produce an explicit
        # "corrupt file" error rather than silently falling back to opaque mode
        return path.lower().endswith(EXCEL_EXTS)

    def diff(self, old, new, path="", old_label="old", new_label="new", options=None) -> FileDiff:
        options = options or {}
        if old is None or new is None:
            # file added / deleted: diff against an empty workbook view
            wb = load_workbook(new if new is not None else old, new_label if new is not None else old_label)
            empty = ExcelMergeSession._empty_like(wb)
            a, b = (empty, wb) if old is None else (wb, empty)
            return diff_workbooks(a, b, path, options, old_label, new_label)
        a = load_workbook(old, old_label)
        b = load_workbook(new, new_label)
        return diff_workbooks(a, b, path, options, old_label, new_label)

    def merge(self, base, ours, theirs, path="", options=None) -> MergeSession:
        opts = dict(options or {})
        opts["ours_bytes"] = ours
        opts["theirs_bytes"] = theirs
        b = load_workbook(base, "base") if base else None
        o = load_workbook(ours, "ours")
        t = load_workbook(theirs, "theirs")
        return ExcelMergeSession(b, o, t, path, opts)

    def textconv(self, data: bytes, path: str = "") -> str:
        return workbook_to_text(load_workbook(data, path or "workbook"))
