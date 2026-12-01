"""Phase 4 (#11): merge preview and merging from the branch view."""

import pytest
from fastapi.testclient import TestClient

import factory
from binarygit.core.errors import ConfirmationRequiredError, GitError
from binarygit.git.repo import GitRepo
from binarygit.server.app import app
from binarygit.services.mergepreview import merge_preview

H = {"X-BinaryGit": "1"}


def setup(repo, mo, mt):
    repo.install_driver()
    repo.commit("attrs", ".gitattributes")
    repo.write("a.xlsx", factory.build())
    repo.write("b.xlsx", factory.simple())
    repo.write("notes.txt", b"one\n")
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "feature")
    mt()
    repo.commit("feature")
    repo.git("checkout", "-q", "main")
    mo()
    repo.commit("main")
    return GitRepo.discover(repo.path)


def test_preview_predicts_clean_and_conflicting_files_without_changing_anything(repo):
    def mo():
        repo.write("a.xlsx", factory.build(lambda wb: wb["Sales"].__setitem__("B3", 1)))     # conflicts with theirs
        repo.write("b.xlsx", factory.simple(lambda wb: wb["Sheet1"].__setitem__("A1", 9)))  # merges cleanly

    def mt():
        repo.write("a.xlsx", factory.build(lambda wb: wb["Sales"].__setitem__("B3", 2)))
        repo.write("b.xlsx", factory.simple(lambda wb: wb["Sheet1"].__setitem__("B5", 8)))
        repo.write("notes.txt", b"two\n")
    g = setup(repo, mo, mt)
    head_before = repo.git("rev-parse", "HEAD").stdout
    p = merge_preview(g, "feature")
    files = {f["path"]: f for f in p["files"]}
    assert p["status"] == "conflicts" and p["conflicts"] == 1 and not p["fast_forward"]
    assert files["a.xlsx"]["conflicts"] == 1 and files["a.xlsx"]["categories"] == {"cell_value": 1}
    assert files["b.xlsx"]["result"] == "clean"
    assert files["notes.txt"]["changed_in"] == "theirs"
    assert repo.git("rev-parse", "HEAD").stdout == head_before and g.merge_in_progress() is None
    # the prediction matches what git + the driver really do
    res = g.merge_branch("feature", confirm=True)
    assert not res["ok"] and res["conflicts"] == ["a.xlsx"]
    assert factory.load(repo.read("b.xlsx"))["Sheet1"]["B5"].value == 8


def test_merge_requires_confirmation_and_clean_tree(repo):
    g = setup(repo, lambda: repo.write("notes.txt", b"main\n"), lambda: repo.write("b.xlsx", factory.simple(
        lambda wb: wb["Sheet1"].__setitem__("B5", 8))))
    with pytest.raises(ConfirmationRequiredError):
        g.merge_branch("feature")
    repo.write("notes.txt", b"uncommitted\n")
    with pytest.raises(GitError, match="local changes"):
        g.merge_branch("feature", confirm=True)
    repo.git("checkout", "--", "notes.txt")
    res = g.merge_branch("feature", confirm=True)
    assert res["ok"] and res["conflicts"] == []
    assert "Merge branch 'feature'" in repo.git("log", "-1", "--format=%s").stdout


def test_preview_up_to_date_and_fast_forward(repo):
    repo.write("a.xlsx", factory.simple())
    repo.commit("base")
    repo.git("branch", "old")
    repo.git("checkout", "-q", "-b", "ahead")
    repo.write("a.xlsx", factory.simple(lambda wb: wb["Sheet1"].__setitem__("A1", 5)))
    repo.commit("ahead")
    repo.git("checkout", "-q", "main")
    g = GitRepo.discover(repo.path)
    assert merge_preview(g, "old")["status"] == "up-to-date"
    p = merge_preview(g, "ahead")
    assert p["fast_forward"] and p["status"] == "clean" and p["files"][0]["changed_in"] == "theirs"


def test_api_preview_and_merge(repo):
    setup(repo, lambda: repo.write("notes.txt", b"main\n"),
          lambda: repo.write("a.xlsx", factory.build(lambda wb: wb["Sales"].__setitem__("C4", 7))))
    c = TestClient(app)
    r = str(repo.path)
    p = c.get("/api/repo/merge-preview", params={"repo": r, "branch": "feature"}).json()
    assert p["status"] == "clean"
    assert c.post("/api/repo/merge", json={"repo": r, "branch": "feature"}, headers=H).status_code == 409
    res = c.post("/api/repo/merge", json={"repo": r, "branch": "feature", "confirm": True}, headers=H).json()
    assert res["ok"] and res["summary"]["merge"] is None
