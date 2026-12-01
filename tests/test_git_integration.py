"""End-to-end tests against real Git repositories (no mocked Git)."""

import json

import pytest

import factory
from binarygit.core.errors import ConfirmationRequiredError, GitError
from binarygit.git.repo import INDEX, WORKTREE, GitRepo
from binarygit.services import workspace
from binarygit.services.sessions import SessionManager


def setup_branches(repo, mo, mt, builder=factory.build, name="book.xlsx"):
    """main: base -> ours ; feature: base -> theirs."""
    repo.install_driver()
    repo.commit("attributes", ".gitattributes")
    repo.write(name, builder())
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "feature")
    repo.write(name, builder(mt))
    repo.commit("theirs change")
    repo.git("checkout", "-q", "main")
    repo.write(name, builder(mo))
    repo.commit("ours change")


def test_install_writes_config_and_attributes(repo):
    repo.install_driver()
    attrs = (repo.path / ".gitattributes").read_text()
    assert "*.xlsx diff=binarygit merge=binarygit" in attrs
    assert "*.xlsm diff=binarygit merge=binarygit" in attrs
    drv = repo.git("config", "--get", "merge.binarygit.driver").stdout
    assert "merge-driver %O %A %B %P" in drv
    # idempotent
    repo.install_driver()
    assert (repo.path / ".gitattributes").read_text().count("*.xlsx") == 1


def test_status_branches_and_history(repo):
    repo.write("book.xlsx", factory.build())
    repo.write("readme.txt", b"hi")
    repo.commit("c1")
    repo.git("mv", "book.xlsx", "renamed.xlsx")
    repo.commit("rename")
    repo.write("renamed.xlsx", factory.build(lambda wb: wb["Sales"].__setitem__("B2", 1)))
    g = GitRepo.discover(repo.path)
    assert g.current_branch() == "main"
    st = {s.path: s for s in g.status()}
    assert st["renamed.xlsx"].unstaged and not st["renamed.xlsx"].staged
    g.stage(["renamed.xlsx"])
    assert {s.path: s for s in g.status()}["renamed.xlsx"].staged
    g.unstage(["renamed.xlsx"])
    assert not {s.path: s for s in g.status()}["renamed.xlsx"].staged
    log = g.log("renamed.xlsx")
    assert [c.subject for c in log] == ["rename", "c1"]
    assert log[1].path == "book.xlsx"        # history follows the rename
    summary = workspace.repo_summary(g)
    assert summary["binary_changes"] == 1
    assert summary["recent_binary_commits"]


def test_diff_worktree_index_head_and_commits(repo):
    repo.write("book.xlsx", factory.build())
    repo.commit("c1")
    repo.write("book.xlsx", factory.build(lambda wb: wb["Sales"].__setitem__("B2", 1)))
    repo.commit("c2")
    repo.write("book.xlsx", factory.build(lambda wb: wb["Sales"].__setitem__("C2", 2)))
    g = GitRepo.discover(repo.path)
    fd = workspace.diff_file(g, "book.xlsx", "HEAD", WORKTREE)
    assert {c.ref for c in fd.changes if c.scope == "cell"} == {"B2", "C2"}
    fd = workspace.diff_file(g, "book.xlsx", "HEAD~1", "HEAD")
    assert {c.ref for c in fd.changes if c.scope == "cell"} == {"B2"}
    assert workspace.diff_file(g, "book.xlsx", "HEAD", INDEX).identical


def test_compare_branches(repo):
    repo.write("book.xlsx", factory.build())
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "other")
    repo.write("book.xlsx", factory.build(lambda wb: wb["Sales"].__setitem__("B2", 1)))
    repo.write("new.xlsx", factory.simple())
    repo.commit("other")
    g = GitRepo.discover(repo.path)
    files = {f["path"]: f for f in workspace.compare_revisions(g, "main", "other")}
    assert files["book.xlsx"]["status"] == "M" and files["new.xlsx"]["status"] == "A"
    assert files["book.xlsx"]["supported"]


def test_textconv_used_by_git_diff(repo):
    repo.install_driver()
    repo.write("book.xlsx", factory.build())
    repo.commit("c1")
    repo.write("book.xlsx", factory.build(lambda wb: wb["Sales"].__setitem__("B3", 4242)))
    out = repo.git("diff", "book.xlsx").stdout
    assert "+B3 = 4242" in out


def test_merge_driver_auto_merges_independent_changes(repo):
    setup_branches(repo, lambda wb: wb["Sales"].__setitem__("B3", 111),
                   lambda wb: wb["Sales"].__setitem__("C5", 222))
    res = repo.git("merge", "--no-edit", "feature", check=False)
    assert res.returncode == 0, res.stdout + res.stderr
    wb = factory.load(repo.read("book.xlsx"))
    assert wb["Sales"]["B3"].value == 111 and wb["Sales"]["C5"].value == 222
    assert repo.git("status", "--porcelain").stdout.strip() == ""
    assert "Merge branch 'feature'" in repo.git("log", "-1", "--format=%s").stdout


def test_merge_driver_reports_conflict_and_leaves_ours(repo):
    setup_branches(repo, lambda wb: wb["Sales"].__setitem__("B3", 111),
                   lambda wb: wb["Sales"].__setitem__("B3", 999))
    ours_bytes = repo.read("book.xlsx")
    res = repo.git("merge", "--no-edit", "feature", check=False)
    assert res.returncode != 0
    assert "conflict" in (res.stdout + res.stderr).lower()
    g = GitRepo.discover(repo.path)
    conflicts = g.conflicts()
    assert conflicts and conflicts[0]["path"] == "book.xlsx"
    assert set(conflicts[0]["stages"]) == {1, 2, 3}
    assert repo.read("book.xlsx") == ours_bytes          # working file untouched (ours)
    report = json.loads((repo.path / ".git/binarygit/conflicts/book.xlsx.json").read_text())
    assert report["conflict_count"] == 1 and report["conflicts"][0]["ref"] == "B3"


def test_resolution_flow_requires_confirmation_backs_up_and_stages(repo):
    setup_branches(repo, lambda wb: wb["Sales"].__setitem__("B3", 111),
                   lambda wb: (wb["Sales"].__setitem__("B3", 999), wb["Sales"].__setitem__("C9", 5)))
    repo.git("merge", "--no-edit", "feature", check=False)
    g = GitRepo.discover(repo.path)
    mgr = SessionManager()
    e = mgr.from_conflict(g, "book.xlsx")
    assert len(e.session.conflicts) == 1
    from binarygit.core.errors import MergeError
    with pytest.raises(MergeError):
        mgr.apply(e.id, confirm=True)                     # unresolved
    mgr.resolve(e.id, e.session.conflicts[0].id, "theirs")
    assert mgr.preview(e.id)["ok"]
    with pytest.raises(ConfirmationRequiredError):
        mgr.apply(e.id, confirm=False)
    assert g.conflicts()                                   # still conflicted
    res = mgr.apply(e.id, confirm=True, mark_resolved=True)
    assert res["staged"] and res["backup"]
    assert g.conflicts() == []
    wb = factory.load(repo.read("book.xlsx"))
    assert wb["Sales"]["B3"].value == 999 and wb["Sales"]["C9"].value == 5
    from pathlib import Path
    assert Path(res["backup"]).exists()
    repo.git("commit", "-q", "--no-edit")
    assert repo.git("status", "--porcelain").stdout.strip() == ""


def test_apply_without_staging_keeps_conflict_open(repo):
    setup_branches(repo, lambda wb: wb["Sales"].__setitem__("B3", 1), lambda wb: wb["Sales"].__setitem__("B3", 2))
    repo.git("merge", "--no-edit", "feature", check=False)
    g = GitRepo.discover(repo.path)
    mgr = SessionManager()
    e = mgr.from_conflict(g, "book.xlsx")
    mgr.resolve_all(e.id, "ours")
    mgr.apply(e.id, confirm=True, mark_resolved=False)
    assert g.conflicts()                                   # user has not confirmed resolution


def test_macro_workbook_merge_through_git(repo):
    def b(mod=None):
        return factory.add_vba(factory.build(mod))
    setup_branches(repo, lambda wb: wb["Sales"].__setitem__("B3", 1),
                   lambda wb: wb["Sales"].__setitem__("B4", 2), builder=b, name="tool.xlsm")
    res = repo.git("merge", "--no-edit", "feature", check=False)
    assert res.returncode == 0, res.stderr
    data = repo.read("tool.xlsm")
    assert factory.read_part(data, "xl/vbaProject.bin") == factory.VBA_PAYLOAD


def test_corrupt_workbook_merge_fails_safely(repo):
    repo.install_driver()
    repo.commit("attributes", ".gitattributes")
    repo.write("book.xlsx", factory.build())
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "feature")
    repo.write("book.xlsx", b"garbage that is not a zip")
    repo.commit("corrupt")
    repo.git("checkout", "-q", "main")
    good = factory.build(lambda wb: wb["Sales"].__setitem__("B3", 1))
    repo.write("book.xlsx", good)
    repo.commit("ours")
    res = repo.git("merge", "--no-edit", "feature", check=False)
    assert res.returncode != 0
    assert repo.read("book.xlsx") == good
    assert "cannot merge" in res.stderr.lower() or "corrupt" in res.stderr.lower()


def test_destructive_operations_need_confirmation(repo):
    original = factory.build()
    repo.write("book.xlsx", original)
    repo.commit("c1")
    repo.write("book.xlsx", factory.simple())
    g = GitRepo.discover(repo.path)
    with pytest.raises(ConfirmationRequiredError):
        g.restore(["book.xlsx"])
    with pytest.raises(ConfirmationRequiredError):
        g.checkout("main")
    g.restore(["book.xlsx"], confirm=True)
    assert repo.read("book.xlsx") == original


def test_path_traversal_refused(repo):
    repo.write("a.txt", b"x")
    repo.commit("c")
    g = GitRepo.discover(repo.path)
    for bad in ("../outside.xlsx", "/etc/passwd", ".git/config", "a/../../x"):
        with pytest.raises(GitError):
            g.read(WORKTREE, bad)


def test_merge_driver_partial_output_mode(tmp_path):
    from binarygit.git.driver import merge_driver
    base = tmp_path / "O"
    ours = tmp_path / "A"
    theirs = tmp_path / "B"
    base.write_bytes(factory.simple())
    ours.write_bytes(factory.simple(lambda wb: wb["Sheet1"].__setitem__("A1", 100)))
    theirs.write_bytes(factory.simple(lambda wb: (wb["Sheet1"].__setitem__("A1", 200),
                                                  wb["Sheet1"].__setitem__("B5", 555))))
    import io
    err = io.StringIO()
    rc = merge_driver(str(base), str(ours), str(theirs), "x.xlsx", conflict_output="partial", out=err)
    assert rc == 1                                     # still a conflict for git
    ws = factory.load(ours.read_bytes())["Sheet1"]
    assert ws["A1"].value == 100                       # conflict defaults to ours
    assert ws["B5"].value == 555                       # independent change applied
    assert "1 conflict" in err.getvalue()


def test_recent_binary_commits_report_renames(repo):
    repo.write("book.xlsx", factory.build())
    repo.commit("c1")
    repo.git("mv", "book.xlsx", "budget.xlsx")
    repo.commit("rename")
    g = GitRepo.discover(repo.path)
    recent = workspace.recent_binary_commits(g)
    assert recent[0]["subject"] == "rename"
    assert (recent[0]["path"], recent[0]["old_path"], recent[0]["status"]) == ("budget.xlsx", "book.xlsx", "R")
    assert (recent[1]["path"], recent[1]["old_path"]) == ("book.xlsx", None)
    # the diff the Dashboard opens for the rename commit is a rename, not an "added" file
    fd = workspace.diff_file(g, "budget.xlsx", f"{recent[0]['sha']}~1", recent[0]["sha"], old_path="book.xlsx")
    assert fd.identical
