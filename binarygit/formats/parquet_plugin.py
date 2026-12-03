"""Apache Parquet plugin: schema and row diff (requires the optional
``pyarrow`` package: ``pip install binarygit[parquet]``).

Rows are matched by a key column when the file has one (``id``, ``key``,
``uuid`` or ``*_id`` with unique values in every version), otherwise by
content alignment.

Merge: rows are merged three-way cell by cell (rows added, removed or
changed on either side; the same cell changed differently is a conflict) and
a schema change made on one side (column added, removed, retyped) is applied
to the other side's rows.  Rows are identified by the key column, or -
without one - by aligning every version with base by content (an edited row
still matches its base row; rows inserted on both sides keep their places).
The file is written again with ours' compression codec, row-group size and
schema metadata.  When both sides changed the schema differently, the merge
asks which version to keep.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from typing import Any

from binarygit.core.errors import CorruptFileError
from binarygit.core.merge3 import align, merge_seq
from binarygit.core.model import (CAT_METADATA, CAT_MODIFIED, CAT_STRUCTURE, CHOICE_BASE, CHOICE_OURS, CHOICE_THEIRS,
                                  Change, Conflict, FileDiff, MergeNote, MergeSession, ValidationReport)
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

# --------------------------------------------------------------------------- merge

@dataclass(frozen=True)
class RowId:
    """A row of a table without a key column: the base row it matches (or the
    side and position where it was added)."""
    base: int | None
    side: str = "b"
    pos: int = 0
    label: str = field(default="", compare=False, hash=False)


def _content_keys(b: list[dict], o: list[dict], t: list[dict]):
    """Row ids for three versions of a keyless table: every row of ours /
    theirs aligned with base by content (an edited row still matches its base
    row).  Returns ((rows, order) per side, merged order)."""
    def tup(r: dict) -> tuple:
        return tuple(_hashable(v) for v in r.values())
    hb = [tup(r) for r in b]

    def sim(x, y):
        n = max(len(x), len(y)) or 1
        return sum(1 for p, q in zip(x, y, strict=False) if p == q) / n

    def side(rows: list[dict], name: str):
        hs = [tup(r) for r in rows]
        pairs = dict((j, i) for i, j in align(hb, hs, key=lambda r: r,
                                               sim=sim if len(hb) * len(hs) < 4_000_000 else None))
        ids = [RowId(pairs[j], label=f"#{j + 1} ({name})") if j in pairs else RowId(None, name, j, f"#{j + 1} ({name})")
               for j in range(len(rows))]
        return dict(zip(ids, rows, strict=True)), ids
    base = [RowId(i, label=f"#{i + 1} (base)") for i in range(len(b))]
    (ro, oo), (rt, to) = side(o, "ours"), side(t, "theirs")
    slots = merge_seq(base, oo, to, key=lambda x: x, eq=lambda x, y: x == y,
                      merge_item=lambda bb, oo_, tt, _i, _s: oo_,
                      on_gap_conflict=lambda g: g.slot.items.extend(x for x in g.theirs if x.base is None),
                      combine_inserts=lambda og, tg: True)
    order = [x for s in slots for x in s.items]
    return (dict(zip(base, b, strict=True)), base), (ro, oo), (rt, to), order


class _NoRowMerge(Exception):
    pass


class ParquetMergeSession(MergeSession):
    """Row- and cell-level three-way merge of keyed Parquet tables."""
    format = "parquet"

    def __init__(self, ours: bytes, theirs: bytes, path: str, key: str | None, tables: dict, ours_file):
        super().__init__(path)
        import pyarrow as pa
        self.ours_bytes, self.theirs_bytes = ours, theirs
        self.key = key
        self.ours_file = ours_file
        b, o, t = tables["b"], tables["o"], tables["t"]
        sb, so, st = b.schema.remove_metadata(), o.schema.remove_metadata(), t.schema.remove_metadata()
        if so.equals(st) or st.equals(sb):
            schema = o.schema
        elif so.equals(sb):
            schema = pa.schema(list(t.schema), metadata=o.schema.metadata)
            self.notes.append(MergeNote("theirs", "Columns and types from theirs"))
        else:
            raise _NoRowMerge("both branches changed the columns differently")
        self.schema = schema
        self.cols = schema.names

        if key is None:
            (rb, _), (ro, oo), (rt, to), self.order = _content_keys(b.to_pylist(), o.to_pylist(), t.to_pylist())
            self.key = "row"
            self.notes.append(MergeNote("both", "No key column: rows were matched by their content"))
        else:
            def rows(tab) -> tuple[dict, list]:
                out, order = {}, []
                for r in tab.to_pylist():
                    k = _hashable(r[key])
                    out[k] = r
                    order.append(k)
                return out, order
            (rb, _), (ro, oo), (rt, to) = rows(b), rows(o), rows(t)
            self.order = list(oo) + [k for k in to if k not in ro]
        self.rows: dict = {}
        for k in self.order + [k for k in rb if k not in self.order]:
            self._merge_row(k, rb.get(k), ro.get(k), rt.get(k))

    def _merge_row(self, k, b, o, t) -> None:
        ks = k.label if isinstance(k, RowId) else show(k[0] if isinstance(k, tuple) and len(k) == 1 else k)
        if o is None and t is None:
            return                                    # deleted on both sides
        if b is None and (o is None or t is None):
            self.rows[k] = dict(o or t)               # added on one side
            if o is None:
                self.notes.append(MergeNote("theirs", f"row {self.key}={ks} added", None, str(ks)))
            return
        if o is None or t is None:                    # deleted on one side
            kept = o if t is None else t
            changed = any(_hashable(kept.get(c)) != _hashable(b.get(c)) for c in set(kept) | set(b))
            if not changed:
                if o is not None:
                    self.notes.append(MergeNote("theirs", f"row {self.key}={ks} deleted", None, str(ks)))
                return
            self.rows[k] = dict(kept)
            c = Conflict(category="row", sheet="data", ref=f"{self.key}={ks}",
                         description=f"Row {self.key}={ks} was deleted on one branch and changed on the other",
                         base=_row_show(b), ours=_row_show(o) or "(deleted)", theirs=_row_show(t) or "(deleted)",
                         options=[CHOICE_OURS, CHOICE_THEIRS])

            def apply(ch, _mv, k=k, o=o, t=t):
                v = o if ch == CHOICE_OURS else t
                if v is None:
                    self.rows.pop(k, None)
                else:
                    self.rows[k] = dict(v)
            c.apply = apply
            self.conflicts.append(c)
            return
        merged: dict = {}
        for col in self.cols:
            if col not in o:                           # a column only theirs' schema has
                merged[col] = t.get(col)
                continue
            if col not in t:                           # a column theirs' schema does not have: ours' value
                merged[col] = o.get(col)
                continue
            bv = b.get(col) if b is not None else None
            ov, tv = o.get(col), t.get(col)
            hb, ho, ht = _hashable(bv), _hashable(ov), _hashable(tv)
            if ho == ht or (b is not None and ht == hb):
                merged[col] = ov
            elif b is not None and ho == hb:
                merged[col] = tv
                self.notes.append(MergeNote("theirs", f"row {self.key}={ks}, {col}: {show(bv)} -> {show(tv)}", None, str(ks)))
            else:
                merged[col] = ov
                c = Conflict(category="cell_value", sheet="data", ref=f"{self.key}={ks}, {col}",
                             description=f"Row {self.key}={ks}, column {col} changed differently on both branches",
                             base=show(bv) if b is not None else None, ours=show(ov), theirs=show(tv),
                             options=[CHOICE_OURS, CHOICE_THEIRS] + ([CHOICE_BASE] if b is not None else []))
                c.apply = (lambda ch, _mv, row=merged, col=col, ov=ov, tv=tv, bv=bv:
                           row.__setitem__(col, {CHOICE_OURS: ov, CHOICE_THEIRS: tv, CHOICE_BASE: bv}[ch]))
                self.conflicts.append(c)
        self.rows[k] = merged

    def table(self):
        import pyarrow as pa
        seen = set(self.order)
        order = [k for k in self.order if k in self.rows]
        for k in self.rows:                       # kept by a conflict: next to the base row before it
            if k not in seen:
                prev = [x for x in order if isinstance(x, RowId) and isinstance(k, RowId) and x.base is not None
                        and k.base is not None and x.base < k.base]
                order.insert(order.index(prev[-1]) + 1 if prev else (0 if isinstance(k, RowId) else len(order)), k)
        data = [{c: self.rows[k].get(c) for c in self.cols} for k in order]
        return pa.Table.from_pylist(data, schema=self.schema)

    def build_output(self, allow_unresolved: bool = False) -> bytes:
        import pyarrow.parquet as pq
        if self.whole_file_choice == CHOICE_OURS:
            return self.ours_bytes
        if self.whole_file_choice == CHOICE_THEIRS:
            return self.theirs_bytes
        if self.unresolved and not allow_unresolved:
            raise ValueError("unresolved conflicts")
        md = self.ours_file.metadata
        codec = md.row_group(0).column(0).compression.lower() if md.num_row_groups and md.num_columns else "snappy"
        rg = md.row_group(0).num_rows if md.num_row_groups else 0
        buf = io.BytesIO()
        pq.write_table(self.table(), buf, compression="none" if codec == "uncompressed" else codec,
                       row_group_size=rg or None)
        return buf.getvalue()

    def validate(self, data: bytes) -> ValidationReport:
        import pyarrow.parquet as pq
        rep = ValidationReport(ok=True)
        try:
            got = pq.read_table(io.BytesIO(data))
            rep.checks.append(f"Parquet file reads ({got.num_rows} rows)")
            if self.whole_file_choice is None:
                if not got.schema.remove_metadata().equals(self.schema.remove_metadata()):
                    rep.errors.append("schema differs from the merge plan")
                elif not got.equals(self.table()):
                    rep.errors.append("rows differ from the merge plan")
                else:
                    rep.checks.append("Schema and every row match the merge plan")
        except Exception as exc:  # noqa: BLE001
            rep.errors.append(f"merged file cannot be read: {exc}")
        rep.ok = not rep.errors
        return rep


def _row_show(r: dict | None) -> str | None:
    if r is None:
        return None
    s = ", ".join(f"{k}={show(v)}" for k, v in r.items())
    return s if len(s) < 400 else s[:400] + " ..."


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
        if not s.conflicts:
            return s                       # one side unchanged
        why = "choose the version to keep"
        if base is not None and have_pyarrow():
            import pyarrow.parquet as pq
            try:
                files = {k: pq.ParquetFile(io.BytesIO(v)) for k, v in (("b", base), ("o", ours), ("t", theirs))}
                if any(f.metadata.num_rows > MAX_ROWS for f in files.values()):
                    raise _NoRowMerge(f"more than {MAX_ROWS:,} rows")
                tables = {k: f.read() for k, f in files.items()}
                dicts = {k: {"cols": t.column_names, "rows": [tuple(r.values()) for r in t.to_pylist()]}
                         for k, t in tables.items()}
                key = key_column(dicts["b"], dicts["o"])
                if key is not None and key_column(dicts["b"], dicts["t"]) != key:
                    key = None
                # without a key column the rows are matched by their content
                return ParquetMergeSession(ours, theirs, path, key, tables, files["o"])
            except _NoRowMerge as exc:
                why = f"{exc}; choose the version to keep"
            except Exception as exc:  # noqa: BLE001 - unreadable: whole-file choice
                why = f"it cannot be merged row by row ({exc}); choose the version to keep"
        s.conflicts[0].description = f"Parquet file changed on both branches: {why}"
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
