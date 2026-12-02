"""Apache Parquet plugin: schema and row diff (requires the optional
``pyarrow`` package: ``pip install binarygit[parquet]``).

Rows are matched by a key column when the file has one (``id``, ``key``,
``uuid`` or ``*_id`` with unique values in both versions), otherwise by
content alignment.  Parquet files are not merged cell by cell - rewriting
them would change encodings, compression and row groups - so a merge takes
one side when the other is unchanged and otherwise asks which version to keep.
"""

from __future__ import annotations

import io
from typing import Any

from binarygit.core.errors import CorruptFileError
from binarygit.core.merge3 import align
from binarygit.core.model import CAT_METADATA, CAT_MODIFIED, CAT_STRUCTURE, Change, FileDiff, MergeSession
from binarygit.core.plugin import Capabilities, FormatPlugin
from binarygit.formats.opaque import OpaqueMergeSession
from binarygit.formats.tablediff import diff_table, show

MAGIC = b"PAR1"
MAX_ROWS = 500_000
TEXTCONV_ROWS = 50_000
KEY_NAMES = ("id", "key", "uuid", "pk")


def have_pyarrow() -> bool:
    try:
        import pyarrow.parquet  # noqa: F401
        return True
    except ImportError:
        return False


def read_parquet(data: bytes) -> dict:
    import pyarrow.parquet as pq
    if data[:4] != MAGIC or data[-4:] != MAGIC:
        raise CorruptFileError("not a Parquet file")
    try:
        f = pq.ParquetFile(io.BytesIO(data))
        md = f.metadata
        if md.num_rows > MAX_ROWS:
            raise CorruptFileError(f"Parquet file has {md.num_rows:,} rows; more than {MAX_ROWS:,} cannot be compared row by row")
        table = f.read()
    except CorruptFileError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise CorruptFileError(f"cannot read Parquet file: {exc}") from exc
    cols = table.column_names
    columns = [table.column(c).to_pylist() for c in cols]
    rows = list(zip(*columns, strict=False)) if columns else []
    schema = {f.name: str(f.type) for f in table.schema}
    meta = {"rows": md.num_rows, "row_groups": md.num_row_groups, "created_by": md.created_by,
            "compression": sorted({md.row_group(i).column(j).compression for i in range(md.num_row_groups)
                                   for j in range(md.num_columns)}) if md.num_row_groups else []}
    return {"cols": cols, "rows": rows, "schema": schema, "meta": meta}


def _hashable(v: Any) -> Any:
    if isinstance(v, list):
        return tuple(_hashable(x) for x in v)
    if isinstance(v, dict):
        return tuple(sorted((k, _hashable(x)) for k, x in v.items()))
    return v


def key_column(a: dict, b: dict) -> str | None:
    common = [c for c in a["cols"] if c in b["cols"]]
    cands = [c for c in common if c.lower() in KEY_NAMES] + [c for c in common if c.lower().endswith("_id") and c.lower() not in KEY_NAMES]
    for c in cands:
        ok = True
        for t in (a, b):
            i = t["cols"].index(c)
            vals = [r[i] for r in t["rows"]]
            if any(v is None for v in vals) or len(set(map(_hashable, vals))) != len(vals):
                ok = False
                break
        if ok:
            return c
    return None


def keyed(t: dict, col: str) -> tuple[dict, list]:
    i = t["cols"].index(col)
    rows, order = {}, []
    for r in t["rows"]:
        k = (_hashable(r[i]),)
        rows[k] = tuple(_hashable(v) for v in r)
        order.append(k)
    return rows, order


def positional(a: dict, b: dict) -> tuple[dict, list, dict, list]:
    """No key column: align rows by content; paired rows share their new position as key."""
    ra = [tuple(_hashable(v) for v in r) for r in a["rows"]]
    rb = [tuple(_hashable(v) for v in r) for r in b["rows"]]

    def sim(x, y):
        n = max(len(x), len(y)) or 1
        return sum(1 for p, q in zip(x, y, strict=False) if p == q) / n
    pairs = align(ra, rb, key=lambda r: r, sim=sim if len(ra) * len(rb) < 4_000_000 else None)
    new_of = dict(pairs)
    nrows = {(j + 1,): r for j, r in enumerate(rb)}
    norder = list(nrows)
    orows, oorder = {}, []
    for i, r in enumerate(ra):
        k = (new_of[i] + 1,) if i in new_of else ("removed", i + 1)
        orows[k] = r
        oorder.append(k)
    return orows, oorder, nrows, norder

class ParquetPlugin(FormatPlugin):
    name = "parquet"
    label = "Apache Parquet"
    extensions = (".parquet", ".pq")
    capabilities = Capabilities(diff=True, merge=True, textconv=True, visual="grid")
    priority = 45

    def detect(self, data, path):
        if data is not None:
            return data[:4] == MAGIC
        return path.lower().endswith(self.extensions)

    def diff(self, old, new, path="", old_label="old", new_label="new", options=None) -> FileDiff:
        fd = FileDiff(path=path, format="parquet", old_label=old_label, new_label=new_label)
        if not have_pyarrow():
            from binarygit.formats.opaque import OpaquePlugin
            fd = OpaquePlugin().diff(old, new, path, old_label, new_label)
            fd.format = "parquet"
            fd.warnings.append("Install pyarrow to compare Parquet files row by row (pip install binarygit[parquet])")
            return fd
        a = read_parquet(old) if old is not None else None
        b = read_parquet(new) if new is not None else None
        if a and b:
            for c in a["cols"]:
                if c in b["schema"] and a["schema"][c] != b["schema"][c]:
                    fd.add(Change("column_type_changed", CAT_STRUCTURE, "column", "data", c, a["schema"][c], b["schema"][c], {},
                                  f"column {c}: type {a['schema'][c]} → {b['schema'][c]}"))
            for k in ("row_groups", "compression", "created_by"):
                if a["meta"][k] != b["meta"][k]:
                    fd.add(Change("file_metadata", CAT_METADATA, "file", None, k, show(a["meta"][k]), show(b["meta"][k]), {},
                                  f"{k}: {a['meta'][k]} → {b['meta'][k]}"))
        key = key_column(a, b) if a and b else None
        if a and b and key:
            orows, oorder = keyed(a, key)
            nrows, norder = keyed(b, key)
            desc = key
        elif a and b:
            orows, oorder, nrows, norder = positional(a, b)
            desc = "row"
        else:
            t = a or b
            rows = {(i + 1,): tuple(_hashable(v) for v in r) for i, r in enumerate(t["rows"])}
            orows, nrows = (rows, None) if a else (None, rows)
            oorder = norder = list(rows)
            desc = "row"
        sheet = diff_table(fd, "data", a["cols"] if a else None, orows, b["cols"] if b else None, nrows, desc,
                           oorder if a else None, norder if b else None)
        for ch in fd.changes:
            if ch.kind == "value_changed":
                ch.category = CAT_MODIFIED
        fd.identical = not fd.changes
        fd.view = {"kind": "grid", "sheets": [sheet], "features": {}}
        return fd

    def merge(self, base, ours, theirs, path="", options=None) -> MergeSession:
        s = OpaqueMergeSession(base, ours, theirs, path)
        s.format = "parquet"
        if s.conflicts:
            s.conflicts[0].description = "Parquet file changed on both branches; choose the version to keep"
        return s

    def textconv(self, data: bytes, path: str = "") -> str:
        if not have_pyarrow():
            return f"parquet file: {len(data)} bytes (install pyarrow for a readable diff)\n"
        t = read_parquet(data)
        out = [f"-- parquet: {t['meta']['rows']} rows, {t['meta']['row_groups']} row group(s)"]
        out += [f"-- {c}: {typ}" for c, typ in t["schema"].items()]
        out.append("\t".join(t["cols"]))
        for i, r in enumerate(t["rows"]):
            if i >= TEXTCONV_ROWS:
                out.append(f"... {len(t['rows']) - TEXTCONV_ROWS} more rows")
                break
            out.append("\t".join("null" if v is None else str(show(v)) for v in r))
        return "\n".join(out) + "\n"
