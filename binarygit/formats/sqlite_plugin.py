"""SQLite plugin: schema and row diff, readable textconv, row-level merge.

Databases are opened from memory (``deserialize``) in defensive, read-only
mode for diffing; nothing touches the file system.  Rows are matched by the
table's primary key (``rowid`` when there is none).

Merge: starting from ours, theirs' row inserts / updates / deletes are
replayed cell by cell; a cell both branches changed differently, a row both
branches inserted with different values, or a row deleted on one side and
changed on the other is a conflict.  Schema objects (tables, indexes, views,
triggers) are merged by name; a table whose definition changed on one branch
while its rows changed on the other becomes a table-level conflict.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any

from binarygit.core.errors import CorruptFileError, MergeError
from binarygit.core.model import (CAT_ADDED, CAT_DELETED, CAT_METADATA, CAT_STRUCTURE, CHOICE_BASE, CHOICE_MANUAL,
                                  CHOICE_OURS, CHOICE_THEIRS, Change, Conflict, FileDiff, MergeNote, MergeSession,
                                  ValidationReport)
from binarygit.core.plugin import Capabilities, FormatPlugin
from binarygit.formats.tablediff import diff_table, fmt_key, show

MAGIC = b"SQLite format 3\x00"
MAX_ROWS = 2_000_000
TEXTCONV_ROWS = 100_000


def is_sqlite(data: bytes | None) -> bool:
    return bool(data) and data[:16] == MAGIC


def connect(data: bytes, readonly: bool = True) -> sqlite3.Connection:
    if not is_sqlite(data):
        raise CorruptFileError("not an SQLite 3 database")
    if data[18:20] == b"\x02\x02":
        # WAL-mode file: an in-memory snapshot must use the rollback journal
        data = data[:18] + b"\x01\x01" + data[20:]
    con = sqlite3.connect(":memory:")
    try:
        if hasattr(con, "setconfig"):
            con.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
            con.setconfig(sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False)
        con.deserialize(data)
        con.execute("PRAGMA trusted_schema=OFF")
        if readonly:
            con.execute("PRAGMA query_only=ON")
        con.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlite3.DatabaseError as exc:
        con.close()
        raise CorruptFileError(f"cannot open SQLite database: {exc}") from exc
    return con


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


@dataclass
class Table:
    name: str
    sql: str
    cols: list[str]
    key_cols: list[str]           # [] -> rowid
    rows: dict[tuple, tuple] = field(default_factory=dict)
    order: list[tuple] = field(default_factory=list)

    @property
    def key_desc(self) -> str:
        return ",".join(self.key_cols) if self.key_cols else "rowid"


@dataclass
class Db:
    objects: dict[str, tuple[str, str, str]]          # name -> (type, tbl_name, sql)
    tables: dict[str, Table]
    user_version: int = 0


def read_db(data: bytes, with_rows: bool = True) -> Db:
    con = connect(data)
    try:
        objs = {}
        for typ, name, tbl, sql in con.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY rowid"):
            objs[name] = (typ, tbl, sql or "")
        tables: dict[str, Table] = {}
        total = 0
        for name, (typ, _tbl, sql) in objs.items():
            if typ != "table" or sql.upper().startswith("CREATE VIRTUAL"):
                continue
            info = con.execute(f"PRAGMA table_info({q(name)})").fetchall()
            cols = [r[1] for r in info]
            key = [r[1] for r in sorted((r for r in info if r[5]), key=lambda r: r[5])]
            t = Table(name, sql, cols, key)
            if with_rows:
                if key:
                    sel = f"SELECT {', '.join(q(c) for c in cols)} FROM {q(name)} ORDER BY {', '.join(q(c) for c in key)}"
                    kidx = [cols.index(c) for c in key]
                    for row in con.execute(sel):
                        k = tuple(row[i] for i in kidx)
                        t.rows[k] = tuple(row)
                        t.order.append(k)
                        total += 1
                        if total > MAX_ROWS:
                            raise CorruptFileError(f"database has more than {MAX_ROWS:,} rows; too large to compare")
                else:
                    try:
                        cur = con.execute(f"SELECT rowid, {', '.join(q(c) for c in cols)} FROM {q(name)} ORDER BY rowid")
                    except sqlite3.OperationalError:   # WITHOUT ROWID without a declared key (should not happen)
                        cur = con.execute(f"SELECT NULL, {', '.join(q(c) for c in cols)} FROM {q(name)}")
                    for row in cur:
                        k = (row[0],)
                        t.rows[k] = tuple(row[1:])
                        t.order.append(k)
                        total += 1
                        if total > MAX_ROWS:
                            raise CorruptFileError(f"database has more than {MAX_ROWS:,} rows; too large to compare")
            tables[name] = t
        uv = con.execute("PRAGMA user_version").fetchone()[0]
        return Db(objs, tables, uv)
    except sqlite3.DatabaseError as exc:
        raise CorruptFileError(f"cannot read SQLite database: {exc}") from exc
    finally:
        con.close()


# ---------------------------------------------------------------------------
# diff / textconv

def diff_db(fd: FileDiff, old: Db | None, new: Db | None) -> list[dict]:
    oo, no = (old.objects if old else {}), (new.objects if new else {})
    for name in list(no) + [n for n in oo if n not in no]:
        a, b = oo.get(name), no.get(name)
        if a == b or (a and b and a[0] == "table" and _norm_sql(a[2]) == _norm_sql(b[2])):
            continue
        typ = (b or a)[0]
        cat = CAT_STRUCTURE if typ == "table" else CAT_METADATA
        if a is None:
            fd.add(Change(f"{typ}_added", CAT_ADDED if typ != "table" else cat, "workbook", None, name, None, b[2], {}, f"{typ} {name} added"))
        elif b is None:
            fd.add(Change(f"{typ}_removed", CAT_DELETED if typ != "table" else cat, "workbook", None, name, a[2], None, {}, f"{typ} {name} removed"))
        else:
            fd.add(Change(f"{typ}_definition_changed", cat, "workbook", None, name, a[2], b[2], {}, f"{typ} {name}: definition changed"))
    if old and new and old.user_version != new.user_version:
        fd.add(Change("user_version", CAT_METADATA, "workbook", None, None, old.user_version, new.user_version, {},
                      f"PRAGMA user_version {old.user_version} \u2192 {new.user_version}"))
    views = []
    ot, nt = (old.tables if old else {}), (new.tables if new else {})
    for name in list(nt) + [n for n in ot if n not in nt]:
        a, b = ot.get(name), nt.get(name)
        views.append(diff_table(fd, name, a.cols if a else None, a.rows if a else None, b.cols if b else None,
                                b.rows if b else None, (b or a).key_desc, a.order if a else None, b.order if b else None))
    return views


def _norm_sql(s: str) -> str:
    return " ".join(s.split())


def textconv_db(data: bytes) -> str:
    db = read_db(data)
    out = [f"-- SQLite database, user_version={db.user_version}"]
    for name, (typ, _t, sql) in db.objects.items():
        out.append(f"-- {typ} {name}\n{sql};" if sql else f"-- {typ} {name}")
    for name, t in db.tables.items():
        out.append(f"\n-- rows of {name} ({len(t.rows)}), key: {t.key_desc}")
        out.append("\t".join(t.cols))
        for i, k in enumerate(t.order):
            if i >= TEXTCONV_ROWS:
                out.append(f"... {len(t.order) - TEXTCONV_ROWS} more rows")
                break
            out.append("\t".join("NULL" if v is None else str(show(v)).replace("\t", "\\t").replace("\n", "\\n")
                                 for v in t.rows[k]))
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# merge

@dataclass
class Op:
    kind: str            # insert | update | delete | replace_table | object
    table: str
    key: tuple = ()
    values: dict = field(default_factory=dict)       # column -> value
    extra: Any = None
    active: bool = True


class SqliteMergeSession(MergeSession):
    format = "sqlite"

    def __init__(self, base: bytes | None, ours: bytes, theirs: bytes, path: str):
        super().__init__(path)
        self.ours_bytes, self.theirs_bytes = ours, theirs
        self.taken: bytes | None = None
        self.ops: list[Op] = []
        if ours == theirs or theirs == base:
            self.taken = ours
            return
        if base is not None and ours == base:
            self.taken = theirs
            self.notes.append(MergeNote("theirs", "Took theirs' version (ours unchanged)"))
            return
        if not base:
            raise MergeError("SQLite databases without a common ancestor cannot be merged row by row")
        self.B, self.O, self.T = read_db(base), read_db(ours), read_db(theirs)
        self._plan_objects()
        for name in self.T.tables:
            if name in self.O.tables and name in self.B.tables and name not in self._table_replaced:
                self._plan_rows(name)
        # trial build: constraint violations become conflicts
        self._trial()

    # ---- schema -------------------------------------------------------------
    def _plan_objects(self) -> None:
        ob_b, ob_o, ob_t = self.B.objects, self.O.objects, self.T.objects
        self._table_replaced: set[str] = set()
        for name in list(ob_t) + [n for n in ob_b if n not in ob_t]:
            b, o, t = ob_b.get(name), ob_o.get(name), ob_t.get(name)
            if _same_obj(o, t) or _same_obj(t, b):
                continue
            typ = (t or b)[0]
            if _same_obj(o, b):
                # theirs changed / added / removed this object; ours left it alone
                if typ == "table" and name in self.O.tables and b is not None and t is not None \
                        and not _rows_equal(self.O.tables[name], self.B.tables[name]):
                    self._table_conflict(name, "definition changed on theirs, rows changed on ours", t)
                    continue
                op = Op("object", name, extra=(typ, (o or b), t))
                self.ops.append(op)
                if typ == "table":
                    self._table_replaced.add(name)
                self.notes.append(MergeNote("theirs", f"{typ} {name}: took theirs' definition" if t else f"{typ} {name}: removed (theirs)", name))
                continue
            if typ == "table" and t is not None and o is not None and b is not None and _same_obj(t, b):
                continue
            if typ == "table" and o is not None and t is not None and b is not None \
                    and _rows_equal(self.T.tables[name], self.B.tables[name]):
                continue    # ours changed the definition, theirs did not touch rows
            desc = (f"{typ} {name} changed differently on both branches" if o and t
                    else f"{typ} {name} removed on one branch, changed on the other")
            self._object_conflict(name, typ, desc, b, o, t)

    def _object_conflict(self, name, typ, desc, b, o, t):
        op = Op("object", name, extra=(typ, o, t), active=False)
        self.ops.append(op)
        if typ == "table":
            self._table_replaced.add(name)
        c = Conflict(category="schema", sheet=name, ref=None, description=desc, base=b[2] if b else None,
                     ours=o[2] if o else "(removed)", theirs=t[2] if t else "(removed)", options=[CHOICE_OURS, CHOICE_THEIRS])
        c.apply = lambda ch, _mv, op=op: setattr(op, "active", ch == CHOICE_THEIRS)
        self.conflicts.append(c)

    def _table_conflict(self, name, why, t):
        self._object_conflict(name, "table", f"Table {name}: {why}", self.B.objects.get(name), self.O.objects.get(name), t)

    # ---- rows ---------------------------------------------------------------
    def _plan_rows(self, name: str) -> None:
        tb, to, tt = self.B.tables[name], self.O.tables[name], self.T.tables[name]
        if not (tb.cols == to.cols == tt.cols):
            if _rows_equal(tt, tb):
                return
            self._table_conflict(name, "columns differ between the versions and rows changed on theirs", self.T.objects.get(name))
            return
        cols = to.cols
        rowid_only = not to.key_cols
        for k in tt.order + [k for k in tb.order if k not in tt.rows]:
            b, o, t = tb.rows.get(k), to.rows.get(k), tt.rows.get(k)
            if t == b or t == o:
                continue
            where = f"{name}[{to.key_desc}={fmt_key(k)}]"
            if o == b:
                if t is None:
                    self.ops.append(Op("delete", name, k))
                    self.notes.append(MergeNote("theirs", f"{where}: removed (theirs)", name, fmt_key(k)))
                elif b is None:
                    self.ops.append(Op("insert", name, k, dict(zip(cols, t, strict=False))))
                    self.notes.append(MergeNote("theirs", f"{where}: added (theirs)", name, fmt_key(k)))
                else:
                    self.ops.append(Op("update", name, k, {c: v for c, v, w in zip(cols, t, b, strict=False) if v != w or type(v) is not type(w)}))
                    self.notes.append(MergeNote("theirs", f"{where}: took theirs' change", name, fmt_key(k)))
                continue
            if b is None and o is not None and t is not None:
                if rowid_only:
                    # both appended a row and got the same rowid: keep both
                    self.ops.append(Op("insert", name, (), dict(zip(cols, t, strict=False))))
                    self.notes.append(MergeNote("both", f"{name}: row added on both branches with the same rowid; theirs' row got a new rowid", name))
                    continue
                self._row_conflict(name, k, cols, b, o, t, f"{where}: added on both branches with different values")
                continue
            if o is None or t is None:
                self._row_conflict(name, k, cols, b, o, t, f"{where}: removed on one branch, changed on the other")
                continue
            # both changed the row: column by column
            upd: dict[str, Any] = {}
            for i, c in enumerate(cols):
                bv, ov, tv = b[i], o[i], t[i]
                if _eq(tv, bv) or _eq(tv, ov):
                    continue
                if _eq(ov, bv):
                    upd[c] = tv
                    continue
                self._cell_conflict(name, k, c, bv, ov, tv, where)
            if upd:
                self.ops.append(Op("update", name, k, upd))
                self.notes.append(MergeNote("theirs", f"{where}: took theirs' change to {', '.join(upd)}", name, fmt_key(k)))

    def _row_conflict(self, name, k, cols, b, o, t, desc):
        def as_dict(r):
            return {c: show(v) for c, v in zip(cols, r, strict=False)} if r is not None else "(removed)"
        if t is None:
            op = Op("delete", name, k, active=False)
        elif o is None:
            op = Op("insert", name, k, dict(zip(cols, t, strict=False)), active=False)
        else:
            op = Op("replace_row", name, k, dict(zip(cols, t, strict=False)), active=False)
        base_op = None
        if b is not None:
            base_op = Op("replace_row" if o is not None else "insert", name, k, dict(zip(cols, b, strict=False)), active=False)
            self.ops.append(base_op)
        self.ops.append(op)
        opts = [CHOICE_OURS, CHOICE_THEIRS] + ([CHOICE_BASE] if b is not None else [])
        c = Conflict(category="row", sheet=name, ref=fmt_key(k), description=desc, base=as_dict(b), ours=as_dict(o),
                     theirs=as_dict(t), options=opts)

        def apply(ch, _mv, op=op, base_op=base_op):
            op.active = ch == CHOICE_THEIRS
            if base_op is not None:
                base_op.active = ch == CHOICE_BASE
        c.apply = apply
        self.conflicts.append(c)

    def _cell_conflict(self, name, k, col, bv, ov, tv, where):
        op = Op("update", name, k, {col: tv}, active=False)
        self.ops.append(op)
        c = Conflict(category="cell_value", sheet=name, ref=f"{fmt_key(k)}.{col}",
                     description=f"{where}.{col} changed differently on both branches",
                     base=show(bv), ours=show(ov), theirs=show(tv), options=[CHOICE_OURS, CHOICE_THEIRS, CHOICE_BASE, CHOICE_MANUAL])

        def apply(ch, mv, op=op):
            op.active = ch != CHOICE_OURS
            op.values = {col: {CHOICE_THEIRS: tv, CHOICE_BASE: bv}.get(ch, _parse_manual(mv, ov))}
        c.apply = apply
        self.conflicts.append(c)

    # ---- output -------------------------------------------------------------
    def _ordered(self) -> tuple[list[Op], list[Op]]:
        """(schema + row operations, trigger operations).  Triggers go last so
        they never fire while theirs' row changes are replayed - their effects
        are already part of theirs' rows."""
        main = [o for o in self.ops if o.active and o.kind == "object" and o.extra[0] != "trigger"]
        main += [o for o in self.ops if o.active and o.kind != "object"]
        return main, [o for o in self.ops if o.active and o.kind == "object" and o.extra[0] == "trigger"]

    @staticmethod
    def _drop_triggers(con: sqlite3.Connection) -> dict[str, str]:
        trig = dict(con.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'").fetchall())
        for name in trig:
            con.execute(f"DROP TRIGGER {q(name)}")
        return trig

    def _apply(self, con: sqlite3.Connection) -> None:
        main, triggers = self._ordered()
        saved = self._drop_triggers(con)
        for op in main:
            self._apply_one(con, op)
        replaced = {o.table for o in triggers}
        existing = {r[0] for r in con.execute("SELECT name FROM sqlite_master")}
        for name, sql in saved.items():
            if name in replaced or name in existing or not sql:
                continue
            try:
                con.execute(sql)
            except sqlite3.OperationalError as exc:      # its table was removed by the merge
                msg = f"trigger {name} was not kept: {exc}"
                if msg not in self.warnings:
                    self.warnings.append(msg)
        for op in triggers:
            self._apply_one(con, op)

    def _apply_one(self, con: sqlite3.Connection, op: Op) -> None:
        if op.kind == "object":
            typ, old, new = op.extra
            name = op.table
            if old is not None:
                con.execute(f"DROP {typ.upper()} IF EXISTS {q(name)}")
            if new is not None and new[2]:
                con.execute(new[2])
                if typ == "table":
                    t = self.T.tables[name]
                    if t.rows:
                        con.executemany(f"INSERT INTO {q(name)} ({', '.join(q(c) for c in t.cols)}) "
                                        f"VALUES ({', '.join('?' * len(t.cols))})", [t.rows[k] for k in t.order])
                    # recreate theirs' indexes / triggers on that table
                    for oname, (otyp, tbl, sql) in self.T.objects.items():
                        if tbl == name and otyp in ("index", "trigger") and sql and oname != name:
                            con.execute(f"DROP {otyp.upper()} IF EXISTS {q(oname)}")
                            con.execute(sql)
            return
        t = self.O.tables[op.table]
        kc = t.key_cols or ["rowid"]
        where = " AND ".join(f"{q(c)} IS ?" for c in kc)
        if op.kind == "delete":
            con.execute(f"DELETE FROM {q(op.table)} WHERE {where}", op.key)
        elif op.kind == "insert":
            cols = list(op.values)
            vals = list(op.values.values())
            if not t.key_cols and op.key:
                cols, vals = ["rowid"] + cols, list(op.key) + vals
            con.execute(f"INSERT INTO {q(op.table)} ({', '.join(q(c) for c in cols)}) "
                        f"VALUES ({', '.join('?' * len(cols))})", vals)
        elif op.values:
            sets = ", ".join(f"{q(c)} = ?" for c in op.values)
            con.execute(f"UPDATE {q(op.table)} SET {sets} WHERE {where}", list(op.values.values()) + list(op.key))
    def _build(self) -> bytes:
        con = connect(self.ours_bytes, readonly=False)
        try:
            con.execute("PRAGMA foreign_keys=OFF")
            con.execute("BEGIN")
            self._apply(con)
            con.execute("COMMIT")
            data = con.serialize()
        except sqlite3.DatabaseError as exc:
            raise MergeError(f"applying the merge failed: {exc}") from exc
        finally:
            con.close()
        # keep ours' journal-mode bytes (an in-memory copy reports rollback-journal mode)
        if len(data) > 20 and len(self.ours_bytes) > 20:
            data = data[:18] + self.ours_bytes[18:20] + data[20:]
        return data

    def _trial(self) -> None:
        """Replay theirs' changes on ours once; operations that violate a
        constraint (e.g. a UNIQUE column both branches filled) become conflicts."""
        con = connect(self.ours_bytes, readonly=False)
        failed: list[tuple[Op, str]] = []
        try:
            con.execute("PRAGMA foreign_keys=OFF")
            con.execute("BEGIN")
            self._drop_triggers(con)
            main, triggers = self._ordered()
            for op in main + triggers:
                con.execute("SAVEPOINT op")
                try:
                    self._apply_one(con, op)
                    con.execute("RELEASE op")
                except sqlite3.DatabaseError as exc:
                    con.execute("ROLLBACK TO op")
                    con.execute("RELEASE op")
                    failed.append((op, str(exc)))
            con.execute("ROLLBACK")
        finally:
            con.close()
        for op, err in failed:
            op.active = False
            what = f"{op.table}[{fmt_key(op.key)}]" if op.key else op.table
            c = Conflict(category="constraint", sheet=op.table, ref=fmt_key(op.key) if op.key else None,
                         description=f"Theirs' change to {what} cannot be applied: {err}",
                         ours="keep ours (skip theirs' change)", theirs={k: show(v) for k, v in op.values.items()} or op.kind,
                         options=[CHOICE_OURS])
            c.apply = lambda ch, mv: None
            self.conflicts.append(c)
    def build_output(self, allow_unresolved: bool = False) -> bytes:
        if self.whole_file_choice == CHOICE_OURS:
            return self.ours_bytes
        if self.whole_file_choice == CHOICE_THEIRS:
            return self.theirs_bytes
        if self.taken is not None:
            return self.taken
        if self.unresolved and not allow_unresolved:
            raise ValueError("unresolved conflicts")
        return self._build()

    def expected(self) -> dict[str, dict[tuple, tuple]]:
        """Planned rows per table (Python model of _apply) for validation."""
        out = {n: dict(t.rows) for n, t in self.O.tables.items()}
        for op in self.ops:
            if not op.active:
                continue
            if op.kind == "object":
                typ, _old, new = op.extra
                if typ == "table":
                    out.pop(op.table, None)
                    if new is not None:
                        out[op.table] = dict(self.T.tables[op.table].rows)
                continue
            t = self.O.tables[op.table]
            rows = out[op.table]
            if op.kind == "delete":
                rows.pop(op.key, None)
            elif op.kind == "insert":
                if op.key:
                    rows[op.key] = tuple(op.values.get(c) for c in t.cols)
                else:
                    rows[("new", id(op))] = tuple(op.values.get(c) for c in t.cols)
            else:
                cur = list(rows[op.key])
                for c, v in op.values.items():
                    cur[t.cols.index(c)] = v
                rows[op.key] = tuple(cur)
        return out

    def validate(self, data: bytes) -> ValidationReport:
        rep = ValidationReport(ok=True)
        try:
            con = connect(data)
            res = con.execute("PRAGMA integrity_check").fetchall()
            fk = con.execute("PRAGMA foreign_key_check").fetchall()
            con.close()
            if res != [("ok",)]:
                rep.errors.append("integrity_check: " + "; ".join(r[0] for r in res[:5]))
            else:
                rep.checks.append("SQLite integrity_check: ok")
            if fk:
                rep.warnings.append(f"{len(fk)} row(s) violate foreign keys (e.g. table {fk[0][0]})")
            if self.whole_file_choice is None and self.taken is None:
                got = read_db(data)
                exp = self.expected()
                for name, rows in exp.items():
                    t = got.tables.get(name)
                    if t is None:
                        rep.errors.append(f"table {name} is missing")
                        continue
                    have = sorted(t.rows.values(), key=_sort_key)
                    want = sorted(rows.values(), key=_sort_key)
                    if have != want:
                        rep.errors.append(f"table {name}: rows differ from the merge plan")
                if not rep.errors:
                    rep.checks.append("All tables match the merge plan")
        except Exception as exc:  # noqa: BLE001
            rep.errors.append(str(exc))
        rep.ok = not rep.errors
        return rep


def _sort_key(row: tuple):
    return tuple((type(v).__name__, str(v)) for v in row)


def _same_obj(a, b) -> bool:
    if a is None or b is None:
        return a is b
    return a[0] == b[0] and _norm_sql(a[2]) == _norm_sql(b[2])


def _rows_equal(a, b) -> bool:
    return a.cols == b.cols and a.rows == b.rows


def _eq(a, b) -> bool:
    return a == b and type(a) is type(b) or (a is None and b is None)


def _parse_manual(mv: str | None, like: Any) -> Any:
    if mv is None:
        return None
    if mv.upper() == "NULL":
        return None
    if isinstance(like, int) and not isinstance(like, bool):
        try:
            return int(mv)
        except ValueError:
            pass
    if isinstance(like, (int, float)):
        try:
            return float(mv)
        except ValueError:
            pass
    return mv


class SqlitePlugin(FormatPlugin):
    name = "sqlite"
    label = "SQLite database"
    extensions = (".sqlite", ".sqlite3", ".db", ".db3", ".gpkg", ".mbtiles")
    capabilities = Capabilities(diff=True, merge=True, textconv=True, visual="grid")
    priority = 45

    def detect(self, data, path):
        if data is not None:
            return is_sqlite(data)
        return path.lower().endswith(self.extensions)

    def diff(self, old, new, path="", old_label="old", new_label="new", options=None) -> FileDiff:
        fd = FileDiff(path=path, format="sqlite", old_label=old_label, new_label=new_label)
        a = read_db(old) if old is not None else None
        b = read_db(new) if new is not None else None
        sheets = diff_db(fd, a, b)
        fd.identical = not fd.changes
        fd.view = {"kind": "grid", "sheets": sheets, "features": {}}
        return fd

    def merge(self, base, ours, theirs, path="", options=None) -> MergeSession:
        return SqliteMergeSession(base, ours, theirs, path)

    def textconv(self, data: bytes, path: str = "") -> str:
        return textconv_db(data)
