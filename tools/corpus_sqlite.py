"""Regression harness for the SQLite plugin on real databases.

    python tools/corpus_sqlite.py [--strict] DIR_OR_FILES...

For each database: read, textconv, diff against itself (must be identical),
then ours edits one row and theirs edits another and deletes a third; the
merge must be clean, pass integrity_check and contain both edits.
Databases are only read; edited copies live in memory.
"""

from __future__ import annotations

import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from binarygit.formats.sqlite_plugin import SqlitePlugin, connect, is_sqlite, q, read_db  # noqa: E402

P = SqlitePlugin()


def edit(data: bytes, sql: str, params=()) -> bytes:
    con = connect(data, readonly=False)
    try:
        con.execute(sql, params)
        con.commit()
        return con.serialize()
    finally:
        con.close()


def pick(db):
    """A table with >= 3 rows and a TEXT-ish column we can edit."""
    for t in db.tables.values():
        if len(t.rows) < 3:
            continue
        sql = db.objects[t.name][2].upper()
        if "WITHOUT ROWID" in sql:
            pass
        for i, c in enumerate(t.cols):
            if c in t.key_cols:
                continue
            vals = [t.rows[k][i] for k in t.order]
            if all(isinstance(v, str) for v in vals[:3]):
                return t, c
    return None, None


def check(path: Path) -> tuple[str, str]:
    data = path.read_bytes()
    if not is_sqlite(data):
        return "skip", "not SQLite"
    db = read_db(data)
    P.textconv(data)
    if not P.diff(data, data, path.name).identical:
        return "FAIL", "diff against itself is not identical"
    t, col = pick(db)
    if t is None:
        return "skip", f"{len(db.tables)} tables read; none suitable for an edit test"
    keys = t.order
    kc = t.key_cols or ["rowid"]
    where = " AND ".join(f"{q(c)} IS ?" for c in kc)
    try:
        ours = edit(data, f"UPDATE {q(t.name)} SET {q(col)} = {q(col)} || ' [OURS]' WHERE {where}", keys[0])
        theirs = edit(edit(data, f"UPDATE {q(t.name)} SET {q(col)} = {q(col)} || ' [THEIRS]' WHERE {where}", keys[1]),
                      f"DELETE FROM {q(t.name)} WHERE {where}", keys[2])
    except sqlite3.DatabaseError as exc:
        return "skip", f"cannot edit {t.name}: {exc}"
    s = P.merge(data, ours, theirs, path.name)
    if s.conflicts:
        return "FAIL", f"unexpected conflict: {s.conflicts[0].description}"
    out = s.build_output()
    rep = s.validate(out)
    if not rep.ok:
        return "FAIL", "; ".join(rep.errors[:3])
    m = read_db(out).tables[t.name]
    i = m.cols.index(col)
    if not str(m.rows[keys[0]][i]).endswith("[OURS]") or not str(m.rows[keys[1]][i]).endswith("[THEIRS]") or keys[2] in m.rows:
        return "FAIL", "merged rows do not contain both edits"
    return "ok", f"{len(db.tables)} tables, {sum(len(x.rows) for x in db.tables.values())} rows; merged edits in {t.name}.{col}"


def main():
    args = sys.argv[1:]
    strict = "--strict" in args  # a skipped database is a failure
    files: list[Path] = []
    for p in map(Path, [x for x in args if x != "--strict"]):
        files += sorted(x for x in p.iterdir() if x.suffix.lower() in (".sqlite", ".sqlite3", ".db", ".db3")) if p.is_dir() else [p]
    counts: dict[str, int] = {}
    for f in files:
        t0 = time.perf_counter()
        try:
            status, msg = check(f)
        except Exception as exc:  # noqa: BLE001
            status, msg = "FAIL", f"crash: {exc!r}"
        counts[status] = counts.get(status, 0) + 1
        print(f"{status:4} {f.name} ({time.perf_counter() - t0:.1f}s): {msg}", flush=True)
    print(counts)
    sys.exit(1 if counts.get("FAIL") or not files or (strict and counts.get("skip")) else 0)


if __name__ == "__main__":
    main()
