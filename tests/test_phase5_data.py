"""Phase 5 (#21): SQLite and Parquet diff; SQLite row-level merge."""

import io
import sqlite3

import pytest

from binarygit.core.registry import find_plugin

SCHEMA = ("CREATE TABLE users(id INTEGER PRIMARY KEY, name TEXT, email TEXT UNIQUE, age INT);"
          "CREATE TABLE log(msg TEXT);")
ROWS = "INSERT INTO users VALUES (1,'ann','a@x',30),(2,'bob','b@x',40),(3,'cy','c@x',50); INSERT INTO log VALUES ('start');"


def db(*stmts, wal=False):
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA + ROWS + "".join(stmts))
    d = c.serialize()
    c.close()
    if wal:
        d = d[:18] + b"\x02\x02" + d[20:]
    return d


def rows(data, sql):
    c = sqlite3.connect(":memory:")
    if data[18:20] == b"\x02\x02":
        data = data[:18] + b"\x01\x01" + data[20:]
    c.deserialize(data)
    try:
        return c.execute(sql).fetchall()
    finally:
        c.close()


S = find_plugin("app.sqlite")


def test_detection_by_content():
    assert find_plugin("app.db", db()).name == "sqlite"
    assert find_plugin("other.db", b"not sqlite at all").name == "opaque"


def test_sqlite_merges_rows_and_schema():
    base = db()
    ours = db("UPDATE users SET age=31 WHERE id=1; INSERT INTO users VALUES (4,'dee','d@x',20); INSERT INTO log VALUES ('ours');")
    theirs = db("UPDATE users SET name='Bob' WHERE id=2; UPDATE users SET email='a2@x' WHERE id=1; DELETE FROM users WHERE id=3;"
                "INSERT INTO log VALUES ('theirs'); CREATE INDEX ix_name ON users(name);")
    s = S.merge(base, ours, theirs, "app.sqlite")
    assert not s.conflicts
    out = s.build_output()
    rep = s.validate(out)
    assert rep.ok, rep.errors
    assert rows(out, "SELECT * FROM users ORDER BY id") == [(1, "ann", "a2@x", 31), (2, "Bob", "b@x", 40), (4, "dee", "d@x", 20)]
    assert rows(out, "SELECT msg FROM log ORDER BY rowid") == [("start",), ("ours",), ("theirs",)]
    assert ("ix_name",) in rows(out, "SELECT name FROM sqlite_master")


def test_sqlite_cell_conflict_and_constraint_violation():
    base = db()
    ours = db("UPDATE users SET age=31 WHERE id=1; INSERT INTO users VALUES (4,'dee','d@x',20);")
    theirs = db("UPDATE users SET age=99 WHERE id=1; INSERT INTO users VALUES (5,'eve','d@x',1);")
    s = S.merge(base, ours, theirs, "app.sqlite")
    cats = sorted(c.category for c in s.conflicts)
    assert cats == ["cell_value", "constraint"]
    cell = next(c for c in s.conflicts if c.category == "cell_value")
    assert (cell.base, cell.ours, cell.theirs) == (30, 31, 99)
    s.resolve(cell.id, "manual", "42")
    s.resolve_all("ours")
    out = s.build_output()
    assert s.validate(out).ok
    assert rows(out, "SELECT age FROM users WHERE id=1") == [(42,)]
    assert rows(out, "SELECT count(*) FROM users WHERE id=5") == [(0,)]


def test_sqlite_row_deleted_vs_modified():
    s = S.merge(db(), db("DELETE FROM users WHERE id=2;"), db("UPDATE users SET age=41 WHERE id=2;"), "a.sqlite")
    assert len(s.conflicts) == 1 and s.conflicts[0].ours == "(removed)"
    s.resolve(s.conflicts[0].id, "theirs")
    out = s.build_output()
    assert s.validate(out).ok
    assert rows(out, "SELECT age FROM users WHERE id=2") == [(41,)]


def test_sqlite_schema_change_vs_row_change_is_a_table_conflict():
    s = S.merge(db(), db("UPDATE users SET age=1 WHERE id=1;"),
                db("ALTER TABLE users ADD COLUMN city TEXT;"), "a.sqlite")
    assert [c.category for c in s.conflicts] == ["schema"]
    s.resolve(s.conflicts[0].id, "theirs")
    out = s.build_output()
    assert s.validate(out).ok
    assert "city" in [r[1] for r in rows(out, "PRAGMA table_info(users)")]


def test_sqlite_wal_mode_file_keeps_its_header():
    base = db(wal=True)
    s = S.merge(base, db("UPDATE users SET age=1 WHERE id=1;", wal=True), db("UPDATE users SET age=2 WHERE id=2;", wal=True), "a.db")
    out = s.build_output()
    assert out[18:20] == b"\x02\x02"
    assert s.validate(out).ok


def test_sqlite_triggers_do_not_fire_again_during_the_merge():
    trig = ("CREATE TABLE audit(msg TEXT);"
            "CREATE TRIGGER t_upd AFTER UPDATE ON users BEGIN INSERT INTO audit VALUES ('upd ' || new.id); END;")
    base = db(trig)
    ours = db(trig, "UPDATE users SET age=31 WHERE id=1;")
    theirs = db(trig, "UPDATE users SET age=41 WHERE id=2;")
    s = S.merge(base, ours, theirs, "a.sqlite")
    assert not s.conflicts
    out = s.build_output()
    rep = s.validate(out)
    assert rep.ok, rep.errors
    # one audit row from each branch - the trigger did not run a second time
    assert sorted(rows(out, "SELECT msg FROM audit")) == [("upd 1",), ("upd 2",)]
    assert rows(out, "SELECT name FROM sqlite_master WHERE type='trigger'") == [("t_upd",)]
    # and it still works afterwards
    c = sqlite3.connect(":memory:")
    c.deserialize(out)
    c.execute("UPDATE users SET age=1 WHERE id=3")
    assert c.execute("SELECT count(*) FROM audit").fetchone()[0] == 3


def test_sqlite_diff_and_textconv():
    new = db("UPDATE users SET name='Bob' WHERE id=2; DELETE FROM users WHERE id=3; INSERT INTO users VALUES (9,'z','z@x',1);")
    fd = S.diff(db(), new, "a.sqlite")
    descs = sorted(c.kind for c in fd.changes)
    assert descs == ["row_deleted", "row_inserted", "value_changed"]
    sheet = next(v for v in fd.view["sheets"] if v["name"] == "users")
    assert sheet["kind"] == "table" and sheet["new_cells"]["A1"]["v"] == "id"
    txt = S.textconv(new)
    assert "CREATE TABLE users" in txt and "Bob" in txt


def test_parquet_diff_by_key_column():
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")

    def pqb(tbl):
        b = io.BytesIO()
        pq.write_table(pa.table(tbl), b)
        return b.getvalue()
    a = pqb({"id": [1, 2, 3], "v": ["a", "b", "c"]})
    b = pqb({"id": [1, 3, 4], "v": ["a", "C", "d"], "w": [1, 2, 3]})
    p = find_plugin("x.parquet", a)
    assert p.name == "parquet"
    fd = p.diff(a, b, "x.parquet")
    kinds = sorted(c.kind for c in fd.changes)
    assert kinds == ["column_added", "row_deleted", "row_inserted", "value_changed"]
    assert "C" in p.textconv(b)
    s = p.merge(a, b, a, "x.parquet")
    assert not s.conflicts and s.build_output() == b
    s = p.merge(a, b, pqb({"id": [7], "v": ["q"]}), "x.parquet")
    # theirs deleted rows that ours filled in a new column: row conflicts (phase 11 merges row by row)
    assert s.conflicts and all(c.category == "row" for c in s.conflicts)


def test_sqlite_merge_through_git(repo):
    repo.install_driver()
    (repo.path / ".gitattributes").write_text("*.sqlite diff=binarygit merge=binarygit\n", encoding="utf-8")
    repo.write("app.sqlite", db())
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "feature")
    repo.write("app.sqlite", db("UPDATE users SET age=99 WHERE id=3;"))
    repo.commit("feature")
    repo.git("checkout", "-q", "main")
    repo.write("app.sqlite", db("UPDATE users SET name='Ann' WHERE id=1;"))
    repo.commit("main")
    res = repo.git("merge", "-q", "feature", "-m", "merge", check=False)
    assert res.returncode == 0, res.stdout + res.stderr
    out = repo.read("app.sqlite")
    assert rows(out, "SELECT name, age FROM users WHERE id IN (1,3) ORDER BY id") == [("Ann", 30), ("cy", 99)]
