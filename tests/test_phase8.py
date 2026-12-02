"""Phase 8 (#9): git mergetool / difftool integration."""

import json
import os
import threading
import time
import urllib.request

import factory
from binarygit.core.registry import find_plugin
from binarygit.git.install import install


def edit(cell, value):
    def m(wb):
        wb["Sales"][cell] = value
    return m


def conflicted_repo(repo, ours_mod, theirs_mod, driver: bool = False):
    """A merge stopped on Sales.xlsx (no merge driver: Git cannot merge the binary)."""
    install("local", str(repo.path), attributes=False)          # tools only, no merge=binarygit
    if driver:
        (repo.path / ".gitattributes").write_text("*.xlsx merge=binarygit\n", encoding="utf-8")
    repo.write("book.xlsx", factory.build())
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "feature")
    repo.write("book.xlsx", factory.build(theirs_mod))
    repo.commit("theirs")
    repo.git("checkout", "-q", "main")
    repo.write("book.xlsx", factory.build(ours_mod))
    repo.commit("ours")
    res = repo.git("merge", "-q", "feature", "-m", "m", check=False)
    assert res.returncode != 0
    assert "book.xlsx" in repo.git("diff", "--name-only", "--diff-filter=U").stdout


def cell(data: bytes, ref: str):
    from binarygit.formats.excel.parser import load_workbook
    from binarygit.formats.excel.refs import parse_ref
    c = load_workbook(data, "x").sheet("Sales").cells.get(parse_ref(ref))
    return c.value if c else None


def test_git_mergetool_merges_a_clean_binary_merge_and_git_marks_it_resolved(repo):
    conflicted_repo(repo, edit("B2", 1), edit("B3", 2))
    res = repo.git("mergetool", "--tool=binarygit", "--no-prompt", "book.xlsx", check=False)
    assert res.returncode == 0, res.stdout + res.stderr
    assert repo.git("diff", "--name-only", "--diff-filter=U").stdout.strip() == ""      # resolved and staged
    data = repo.read("book.xlsx")
    assert (cell(data, "B2"), cell(data, "B3")) == (1, 2)


def test_mergetool_cli_asks_in_the_terminal(repo, monkeypatch):
    from binarygit.services.mergetool import mergetool
    conflicted_repo(repo, edit("B2", 1), edit("B2", 2), driver=True)
    monkeypatch.chdir(repo.path)
    answers = iter(["theirs"])
    lines = []
    tmp = repo.path / ".git" / "tmp_local.xlsx"
    tmp.write_bytes(repo.read("book.xlsx"))
    rc = mergetool(None, str(tmp), str(tmp), "book.xlsx", cli=True, out=lines.append, ask=lambda _q: next(answers))
    assert rc == 0, lines
    assert cell(repo.read("book.xlsx"), "B2") == 2
    # git still has to be told (git mergetool does that on exit code 0)
    assert "book.xlsx" in repo.git("diff", "--name-only", "--diff-filter=U").stdout


def test_mergetool_cli_stops_without_writing(repo, monkeypatch):
    from binarygit.services.mergetool import mergetool
    conflicted_repo(repo, edit("B2", 1), edit("B2", 2), driver=True)
    monkeypatch.chdir(repo.path)
    before = repo.read("book.xlsx")
    tmp = repo.path / ".git" / "tmp_local.xlsx"
    tmp.write_bytes(before)
    rc = mergetool(None, str(tmp), str(tmp), "book.xlsx", cli=True, out=lambda _s: None, ask=lambda _q: "q")
    assert rc == 1 and repo.read("book.xlsx") == before


def _api(url, path, body=None):
    req = urllib.request.Request(url + path.lstrip("/"), method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"content-type": "application/json", "x-binarygit": "1"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def test_mergetool_gui_waits_until_the_resolution_is_written(repo, monkeypatch):
    from binarygit.services.mergetool import mergetool
    conflicted_repo(repo, edit("B2", 1), edit("B2", 2), driver=True)
    monkeypatch.chdir(repo.path)
    tmp = repo.path / ".git" / "tmp_local.xlsx"
    tmp.write_bytes(repo.read("book.xlsx"))
    lines: list[str] = []
    result: dict = {}
    stop = threading.Event()
    t = threading.Thread(daemon=True, target=lambda: result.setdefault("rc", mergetool(
        None, str(tmp), str(tmp), "book.xlsx", open_browser=False, out=lines.append, wait=lambda: not stop.is_set())))
    t.start()
    try:
        _gui_round(repo, lines, t, result)
    finally:
        stop.set()


def _gui_round(repo, lines, t, result):
    import re
    for _ in range(100):
        if any("http://" in x for x in lines):
            break
        time.sleep(0.1)
    page = re.search(r"http://\S+", " ".join(lines)).group(0)
    url = page.split("#")[0]
    assert "#/merge?path=book.xlsx" in page
    # what the browser does: open the conflict, choose, write
    files = _api(url, "/api/conflicts?repo=" + urllib.request.quote(str(repo.path)))["files"]
    sid = next(f for f in files if f["path"] == "book.xlsx")["session_id"]
    _api(url, f"/api/merge/sessions/{sid}/resolve-all", {"choice": "ours"})
    time.sleep(0.5)
    assert t.is_alive()                                       # still waiting: nothing written yet
    _api(url, f"/api/merge/sessions/{sid}/apply", {"confirm": True})
    t.join(30)
    assert result.get("rc") == 0, lines
    assert cell(repo.read("book.xlsx"), "B2") == 1


def test_git_difftool_prints_or_serves_a_structured_diff(repo, monkeypatch):
    from binarygit.server import app as app_mod
    from binarygit.services.mergetool import difftool
    old, new = factory.build(), factory.build(edit("B2", 999))
    a, b = repo.path / "a.xlsx", repo.path / "b.xlsx"
    a.write_bytes(old)
    b.write_bytes(new)
    lines: list[str] = []
    assert difftool(str(a), str(b), "book.xlsx", cli=True, out=lines.append) == 0
    assert "B2" in "\n".join(lines)
    # GUI: the page fetches the prepared comparison by token
    lines.clear()
    fetched = {}

    def browser():
        for _ in range(100):
            if lines:
                break
            time.sleep(0.05)
        page = lines[0].split(" - ")[-1]
        url, token = page.split("#/diff?preset=")
        fetched.update(_api(url, f"/api/diff/preset/{token}"))
    th = threading.Thread(target=browser)
    th.start()
    assert difftool(str(a), str(b), "book.xlsx", open_browser=False, out=lines.append,
                    wait=lambda: th.is_alive() or not fetched) == 0
    th.join(10)
    assert fetched["name"] == "book.xlsx" and any(c["ref"] == "B2" for c in fetched["diff"]["changes"])
    assert app_mod.PRESET_FETCHED


def test_git_difftool_command_through_git(repo):
    install("local", str(repo.path), attributes=False)
    repo.write("book.xlsx", factory.build())
    repo.commit("one")
    repo.write("book.xlsx", factory.build(edit("C3", 4242)))
    env = {"PATH": os.environ["PATH"]}
    cmd = repo.git("config", "--get", "difftool.binarygit.cmd").stdout.strip()
    repo.git("config", "difftool.binarygit.cmd", cmd + " --cli")
    res = repo.git("difftool", "--tool=binarygit", "--no-prompt", "book.xlsx", env=env, check=False)
    assert res.returncode == 0, res.stderr
    assert "C3" in res.stdout and "4242" in res.stdout


def test_install_registers_and_uninstall_removes_the_tools(repo):
    from binarygit.git.install import status, uninstall
    install("local", str(repo.path), attributes=False)
    st = status(str(repo.path))
    assert "mergetool" in st["mergetool"] and '"$MERGED"' in st["mergetool"]
    assert repo.git("config", "--get", "mergetool.binarygit.trustExitCode").stdout.strip() == "true"
    uninstall("local", str(repo.path))
    assert repo.git("config", "--get", "mergetool.binarygit.cmd", check=False).returncode != 0
    assert find_plugin("x.xlsx").name == "excel"


# ---------------------------------------------------------------- #11 checks for every format

def _zip_edit(data: bytes, part: str, fn) -> bytes:
    import io
    import zipfile
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n in src.namelist():
            x = src.read(n)
            z.writestr(n, fn(x) if n == part else x)
    return out.getvalue()


def _docx(review=False) -> bytes:
    import io

    import docx
    d = docx.Document()
    p = d.add_paragraph("Hello world")
    if review:
        d.add_comment(p.runs, text="check", author="R")
    b = io.BytesIO()
    d.save(b)
    data = b.getvalue()
    if review:
        data = _zip_edit(data, "word/document.xml", lambda x: x.replace(
            b"</w:body>", b'<w:p><w:ins w:id="9" w:author="A" w:date="2026-01-01T00:00:00Z"><w:r><w:t>new</w:t></w:r></w:ins>'
                          b'<w:hyperlink w:anchor="Missing"><w:r><w:t>see</w:t></w:r></w:hyperlink></w:p></w:body>'))
    return data


def _rules(findings):
    return sorted((f.rule, f.severity) for f in findings)


def test_lint_word_review_leftovers_and_broken_links():
    from binarygit.services.lint import lint_data
    assert lint_data(_docx(), "a.docx") == []
    got = _rules(lint_data(_docx(review=True), "a.docx"))
    assert got == [("broken-link", "error"), ("review-comments", "warning"), ("tracked-changes", "warning")]


def test_lint_word_part_missing_from_the_package():
    from binarygit.services.lint import lint_data
    data = _zip_edit(_docx(), "word/_rels/document.xml.rels", lambda x: x.replace(
        b"</Relationships>", b'<Relationship Id="rId99" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                             b'relationships/image" Target="media/gone.png"/></Relationships>'))
    f = lint_data(data, "a.docx")
    assert [x.rule for x in f] == ["broken-link"] and "media/gone.png" in f[0].message


def test_lint_sqlite_foreign_keys_and_unsaved_wal(tmp_path):
    import sqlite3

    from binarygit.services.lint import lint_data, lint_files
    c = sqlite3.connect(":memory:")
    c.executescript("CREATE TABLE p(id INTEGER PRIMARY KEY); CREATE TABLE ch(id INTEGER PRIMARY KEY, pid REFERENCES p(id));"
                    "INSERT INTO p VALUES (1); INSERT INTO ch VALUES (1, 1), (2, 7);")
    data = c.serialize()
    c.close()
    assert _rules(lint_data(data, "a.sqlite")) == [("foreign-key", "error")]
    db = tmp_path / "app.db"
    db.write_bytes(data)
    (tmp_path / "app.db-wal").write_bytes(b"x" * 100)
    rules = [f.rule for f in lint_files([str(db)], root=tmp_path)]
    assert "wal-not-checkpointed" in rules


def test_lint_text_formats():
    from binarygit.services.lint import lint_data
    assert _rules(lint_data(b'{"a": 1, "a": 2}', "x.json")) == [("duplicate-key", "warning")]
    assert _rules(lint_data(b'{"a": 1,}', "x.json")) == []                   # JSONC-style trailing comma tolerated
    assert _rules(lint_data(b'{\n // note\n "a": 1\n}', "tsconfig.json")) == []
    assert _rules(lint_data(b'{"a": [1, 2}', "x.json")) == [("invalid", "error")]
    assert _rules(lint_data(b'{\n<<<<<<< HEAD\n"a": 1\n=======\n"a": 2\n>>>>>>> b\n}', "x.json")) == [
        ("conflict-marker", "error")]
    assert _rules(lint_data(b"<a><b></a>", "x.xml")) == [("invalid", "error")]
    assert _rules(lint_data(b"<a><b/></a>", "x.xml")) == []
    assert _rules(lint_data(b"h1,h2\n1,2\n3\n", "x.csv")) == [("ragged-rows", "warning")]


def test_lint_staged_checks_text_formats_only_when_opted_in(repo):
    from binarygit.git.repo import GitRepo
    from binarygit.services.lint import lint_staged
    repo.write("a.json", b'{"a": [1}')
    repo.write("a.docx", _docx(review=True))
    repo.git("add", "-A")
    r = GitRepo.discover(repo.path)
    assert {f.path for f in lint_staged(r)} == {"a.docx"}
    (repo.path / ".gitattributes").write_text("*.json merge=binarygit\n", encoding="utf-8")
    assert {f.path for f in lint_staged(r)} == {"a.docx", "a.json"}


# ---------------------------------------------------------------- #10 PR report for every format

def test_pr_report_covers_documents_databases_and_opted_in_data(repo):
    import sqlite3

    from binarygit.git.repo import GitRepo
    from binarygit.services.prreport import pr_report

    def db(extra=""):
        c = sqlite3.connect(":memory:")
        c.executescript("CREATE TABLE t(id INTEGER PRIMARY KEY, name TEXT); INSERT INTO t VALUES (1,'a'),(2,'b');" + extra)
        d = c.serialize()
        c.close()
        return d
    (repo.path / ".gitattributes").write_text("config.json diff=binarygit merge=binarygit\n", encoding="utf-8")
    repo.write("doc.docx", _docx())
    repo.write("app.sqlite", db())
    repo.write("config.json", b'{"a": 1}\n')
    repo.write("package.json", b'{"name": "x"}\n')
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "f")
    repo.write("doc.docx", _docx(review=True))
    repo.write("app.sqlite", db("UPDATE t SET name='B' WHERE id=2;"))
    repo.write("config.json", b'{"a": 2}\n')
    repo.write("package.json", b'{"name": "y"}\n')
    repo.commit("f")
    text = pr_report(GitRepo.discover(repo.path), "main", "f")
    assert "| `doc.docx` | modified |" in text and "| `app.sqlite` | modified |" in text
    assert "| `config.json` | modified |" in text and "package.json" not in text
    assert "| Table | Row | Change | Old | New |" in text                       # database labels
    assert "tracked change(s)" in text and "review comment(s)" in text           # Word checks in the report
