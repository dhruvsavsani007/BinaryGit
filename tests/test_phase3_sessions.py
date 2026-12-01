"""Phase 3: persisted decisions + undo (#9) and rebase/cherry-pick support (#15),
against real Git repositories."""

import json

import pytest

import factory
from binarygit.core.errors import ConfirmationRequiredError
from binarygit.git.repo import GitRepo
from binarygit.services.sessions import SessionManager


def two_conflicts(repo, op="merge"):
    """main and feature both edit B3 and C4 differently (two cell conflicts)."""
    repo.install_driver()
    repo.commit("attributes", ".gitattributes")
    repo.write("b.xlsx", factory.build())
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "feature")
    repo.write("b.xlsx", factory.build(lambda wb: (wb["Sales"].__setitem__("B3", 2), wb["Sales"].__setitem__("C4", 20))))
    repo.commit("feature edit")
    repo.git("checkout", "-q", "main")
    repo.write("b.xlsx", factory.build(lambda wb: (wb["Sales"].__setitem__("B3", 3), wb["Sales"].__setitem__("C4", 30))))
    repo.commit("main edit")
    if op == "merge":
        repo.git("merge", "--no-edit", "feature", check=False)
    elif op == "cherry-pick":
        repo.git("cherry-pick", "feature", check=False)
    elif op == "rebase":
        repo.git("checkout", "-q", "feature")
        repo.git("rebase", "main", check=False)
    return GitRepo.discover(repo.path)


def by_ref(entry, ref):
    return next(c for c in entry.session.conflicts if c.ref == ref)


def test_decisions_survive_restart(repo):
    g = two_conflicts(repo)
    m1 = SessionManager()
    e1 = m1.from_conflict(g, "b.xlsx")
    m1.resolve(e1.id, by_ref(e1, "B3").id, "manual", "=1+1")
    saved = list((g.git_dir / "binarygit" / "sessions").glob("*.json"))
    assert len(saved) == 1
    # "restart": a brand-new manager restores the decision from disk
    m2 = SessionManager()
    e2 = m2.from_conflict(g, "b.xlsx")
    assert e2.restored == 1
    c = by_ref(e2, "B3")
    assert (c.resolution, c.manual_value) == ("manual", "=1+1")
    assert not by_ref(e2, "C4").resolved
    assert e2.to_dict()["restored_decisions"] == 1


def test_stale_decisions_are_discarded(repo):
    g = two_conflicts(repo)
    m1 = SessionManager()
    e1 = m1.from_conflict(g, "b.xlsx")
    m1.resolve(e1.id, by_ref(e1, "B3").id, "ours")
    f = next((g.git_dir / "binarygit" / "sessions").glob("*.json"))
    data = json.loads(f.read_text())
    data["stages"]["3"] = "0" * 40                 # decisions made for a different conflict
    f.write_text(json.dumps(data))
    e2 = SessionManager().from_conflict(g, "b.xlsx")
    assert e2.restored == 0 and not e2.session.conflicts[0].resolved
    assert not f.exists()


def test_undo_and_unresolve(repo):
    g = two_conflicts(repo)
    m = SessionManager()
    e = m.from_conflict(g, "b.xlsx")
    m.resolve(e.id, by_ref(e, "B3").id, "theirs")
    assert m.resolve_category(e.id, "cell_value", "ours") == 1     # resolves C4 only (B3 already resolved)
    assert e.session.is_complete
    assert m.undo(e.id) == 1                                         # undoes the category action as a whole
    assert by_ref(e, "B3").resolution == "theirs" and not by_ref(e, "C4").resolved
    m.resolve_all(e.id, "theirs")                                    # resolves C4 (B3 already resolved)
    m.unresolve(e.id, by_ref(e, "B3").id)                            # removes B3's decision, not an action
    assert not by_ref(e, "B3").resolved and by_ref(e, "C4").resolution == "theirs"
    assert m.undo(e.id) == 1                                         # undoes resolve-all
    assert not any(c.resolved for c in e.session.conflicts)
    assert m.undo(e.id) == 0


def test_whole_file_choice_is_recorded_and_undoable(repo):
    g = two_conflicts(repo)
    m = SessionManager()
    e = m.from_conflict(g, "b.xlsx")
    m.use_whole_file(e.id, "theirs")
    assert e.session.is_complete
    assert SessionManager().from_conflict(g, "b.xlsx").session.whole_file_choice == "theirs"
    m.undo(e.id)
    assert e.session.whole_file_choice is None


@pytest.mark.parametrize("op", ["cherry-pick", "rebase"])
def test_cherry_pick_and_rebase_conflicts_resolve_and_continue(repo, op):
    g = two_conflicts(repo, op)
    assert g.merge_in_progress()["kind"] == op
    m = SessionManager()
    e = m.from_conflict(g, "b.xlsx")
    labels = e.to_dict()["labels"]
    assert labels["operation"] == op
    assert "feature edit" in labels["theirs"]                 # the commit being picked / replayed
    if op == "rebase":
        assert "upstream" in labels["ours"] and "note" in labels
    m.resolve_all(e.id, "theirs")
    m.apply(e.id, confirm=True, mark_resolved=True)
    with pytest.raises(ConfirmationRequiredError):
        g.continue_operation()
    g.continue_operation(confirm=True)
    assert g.merge_in_progress() is None
    assert repo.git("status", "--porcelain").stdout.strip() == ""
    ws = factory.load(repo.read("b.xlsx"))["Sales"]
    assert (ws["B3"].value, ws["C4"].value) == (2, 20)
    assert repo.git("log", "-1", "--format=%s").stdout.strip() == "feature edit"


def test_continue_merge_commits_and_abort_needs_confirmation(repo):
    g = two_conflicts(repo)
    with pytest.raises(ConfirmationRequiredError):
        g.abort_operation()
    m = SessionManager()
    e = m.from_conflict(g, "b.xlsx")
    m.resolve_all(e.id, "ours")
    m.apply(e.id, confirm=True, mark_resolved=True)
    g.continue_operation(confirm=True)
    assert "Merge branch 'feature'" in repo.git("log", "-1", "--format=%s").stdout
    assert len(repo.git("log", "-1", "--format=%P").stdout.split()) == 2


def test_abort_restores_pre_merge_state(repo):
    g = two_conflicts(repo)
    before = repo.git("rev-parse", "HEAD").stdout
    g.abort_operation(confirm=True)
    assert g.merge_in_progress() is None and g.conflicts() == []
    assert repo.git("rev-parse", "HEAD").stdout == before
