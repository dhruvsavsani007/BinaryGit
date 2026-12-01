"""Phase 4 (#18): workbooks stored with Git LFS, end to end."""

import shutil
import subprocess

import pytest

import factory
from binarygit.git import lfs
from binarygit.git.repo import GitRepo
from binarygit.services.sessions import SessionManager

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or subprocess.run(["git", "lfs", "version"], capture_output=True).returncode != 0,
    reason="git-lfs not installed")


def lfs_repo(repo):
    repo.git("lfs", "install", "--local")
    # what `git lfs track "*.xlsx"` writes, then BinaryGit's drivers on top
    (repo.path / ".gitattributes").write_text("*.xlsx filter=lfs diff=lfs merge=lfs -text\n")
    repo.install_driver()
    attrs = (repo.path / ".gitattributes").read_text()
    assert "filter=lfs" in attrs and "*.xlsx diff=binarygit merge=binarygit" in attrs
    repo.commit("attributes", ".gitattributes")
    return repo


def branches(repo, mo, mt):
    repo.write("b.xlsx", factory.build())
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "feature")
    repo.write("b.xlsx", factory.build(mt))
    repo.commit("feature")
    repo.git("checkout", "-q", "main")
    repo.write("b.xlsx", factory.build(mo))
    repo.commit("main")


def blob(repo, rev):
    return subprocess.run(["git", "cat-file", "blob", f"{rev}:b.xlsx"], cwd=repo.path, capture_output=True).stdout


def test_lfs_workbooks_merge_automatically(repo):
    lfs_repo(repo)
    branches(repo, lambda wb: wb["Sales"].__setitem__("B3", 111), lambda wb: wb["Sales"].__setitem__("C5", 222))
    assert lfs.is_pointer(blob(repo, "HEAD"))                   # really stored in LFS
    res = repo.git("merge", "--no-edit", "feature", check=False)
    assert res.returncode == 0, res.stdout + res.stderr
    assert lfs.is_pointer(blob(repo, "HEAD"))                   # the merge commit stores a pointer too
    ws = factory.load(repo.read("b.xlsx"))["Sales"]             # and the working file is the merged workbook
    assert (ws["B3"].value, ws["C5"].value) == (111, 222)
    assert repo.git("lfs", "fsck").returncode == 0
    assert repo.git("status", "--porcelain").stdout.strip() == ""


def test_lfs_conflict_resolved_through_session(repo):
    lfs_repo(repo)
    branches(repo, lambda wb: wb["Sales"].__setitem__("B3", 1), lambda wb: wb["Sales"].__setitem__("B3", 2))
    res = repo.git("merge", "--no-edit", "feature", check=False)
    assert res.returncode != 0
    g = GitRepo.discover(repo.path)
    m = SessionManager()
    e = m.from_conflict(g, "b.xlsx")                            # stages are read through LFS
    assert [c.ref for c in e.session.conflicts] == ["B3"]
    m.resolve_all(e.id, "theirs")
    m.apply(e.id, confirm=True, mark_resolved=True)
    g.continue_operation(confirm=True)
    assert lfs.is_pointer(blob(repo, "HEAD"))
    assert factory.load(repo.read("b.xlsx"))["Sales"]["B3"].value == 2


def test_git_diff_shows_cells_for_lfs_workbooks(repo):
    lfs_repo(repo)
    repo.write("b.xlsx", factory.build())
    repo.commit("c1")
    repo.write("b.xlsx", factory.build(lambda wb: wb["Sales"].__setitem__("B3", 4242)))
    repo.commit("c2")
    out = repo.git("diff", "HEAD~1", "HEAD", "--", "b.xlsx").stdout
    assert "+B3 = 4242" in out
