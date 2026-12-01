"""CSV / TSV plugin: cell-aware diff and cell-level three-way merge."""

from __future__ import annotations

import csv
import io

from binarygit.core.errors import CorruptFileError
from binarygit.core.model import CHOICE_OURS, CHOICE_THEIRS, Conflict, FileDiff, MergeSession, ValidationReport
from binarygit.core.plugin import Capabilities, FormatPlugin
from binarygit.formats.grid import Grid, diff_grids, merge_grids


def _decode(data: bytes) -> tuple[str, str]:
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    raise CorruptFileError("Cannot decode CSV")


def parse_csv(data: bytes, path: str = "") -> tuple[Grid, dict]:
    if b"\x00" in data[:8192]:
        raise CorruptFileError(f"{path} does not look like a text CSV file")
    text, enc = _decode(data)
    delim = "\t" if path.lower().endswith(".tsv") else ","
    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
        delim = dialect.delimiter
    except csv.Error:
        pass
    newline = "\r\n" if "\r\n" in text[:8192] else "\n"
    grid: Grid = {}
    for r, row in enumerate(csv.reader(io.StringIO(text), delimiter=delim), start=1):
        for c, v in enumerate(row, start=1):
            if v != "":
                grid[(r, c)] = v
    return grid, {"delimiter": delim, "encoding": enc, "newline": newline,
                  "bom": data.startswith(b"\xef\xbb\xbf")}


def write_csv(grid: Grid, meta: dict) -> bytes:
    nr = max((r for r, _ in grid), default=0)
    nc = max((c for _, c in grid), default=0)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=meta.get("delimiter", ","), lineterminator=meta.get("newline", "\n"))
    for r in range(1, nr + 1):
        row = [grid.get((r, c), "") for c in range(1, nc + 1)]
        while row and row[-1] == "":
            row.pop()
        w.writerow(row)
    enc = meta.get("encoding", "utf-8")
    data = buf.getvalue().encode("utf-8" if enc == "utf-8-sig" else enc)
    return (b"\xef\xbb\xbf" + data) if meta.get("bom") else data


class CsvMergeSession(MergeSession):
    format = "csv"

    def __init__(self, base: bytes | None, ours: bytes, theirs: bytes, path: str):
        super().__init__(path)
        self.ours_bytes, self.theirs_bytes = ours, theirs
        b, _ = parse_csv(base or b"", path)
        o, self.meta = parse_csv(ours, path)
        t, _ = parse_csv(theirs, path)
        self.out: Grid = {}
        ok = merge_grids(b, o, t, "csv", self.conflicts, self.notes, self.out)
        if not ok:
            self.out = dict(o)
            c = Conflict(category="structure", description="Rows were inserted/deleted differently on both branches",
                         base=None, ours="ours' file", theirs="theirs' file", options=[CHOICE_OURS, CHOICE_THEIRS])
            c.apply = lambda ch, mv: setattr(self, "out", dict(t if ch == CHOICE_THEIRS else o))
            self.conflicts.append(c)

    def build_output(self, allow_unresolved: bool = False) -> bytes:
        if self.whole_file_choice == "ours":
            return self.ours_bytes
        if self.whole_file_choice == "theirs":
            return self.theirs_bytes
        if self.unresolved and not allow_unresolved:
            raise ValueError("unresolved conflicts")
        return write_csv(self.out, self.meta)

    def validate(self, data: bytes) -> ValidationReport:
        rep = ValidationReport(ok=True)
        try:
            g, _ = parse_csv(data, self.path)
            rep.checks.append("CSV re-parsed")
            if self.whole_file_choice is None and g != self.out:
                rep.ok = False
                rep.errors.append("Re-parsed CSV differs from the merge plan")
        except Exception as exc:  # noqa: BLE001
            rep.ok = False
            rep.errors.append(str(exc))
        return rep


class CsvPlugin(FormatPlugin):
    name = "csv"
    label = "CSV / TSV"
    extensions = (".csv", ".tsv")
    capabilities = Capabilities(diff=True, merge=True, textconv=True, visual="grid")
    priority = 50

    def diff(self, old, new, path="", old_label="old", new_label="new", options=None) -> FileDiff:
        fd = FileDiff(path=path, format="csv", old_label=old_label, new_label=new_label)
        og = parse_csv(old, path)[0] if old is not None else None
        ng = parse_csv(new, path)[0] if new is not None else None
        view = diff_grids(fd, "csv", og, ng)
        fd.identical = not fd.changes
        fd.view = {"kind": "grid", "sheets": [view], "features": {}}
        return fd

    def merge(self, base, ours, theirs, path="", options=None) -> MergeSession:
        return CsvMergeSession(base, ours, theirs, path)

    def textconv(self, data: bytes, path: str = "") -> str:
        return _decode(data)[0]
