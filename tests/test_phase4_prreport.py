"""Phase 4 (#17): pull-request report."""

import factory
from binarygit.cli import main
from binarygit.git.repo import GitRepo
from binarygit.services.prreport import MARKER, pr_report


def test_pr_report_between_branches(repo, tmp_path):
    repo.write("book.xlsx", factory.build())
    repo.write("old.xlsx", factory.simple())
    repo.write("notes.txt", b"x")
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "feature")
    repo.write("book.xlsx", factory.build(lambda wb: (wb["Sales"].__setitem__("B3", 999),
                                                      wb["Sales"].__setitem__("D5", 1234),
                                                      wb["Summary"].__setattr__("title", "Overview"))))
    repo.git("mv", "old.xlsx", "renamed.xlsx")
    repo.write("new.xlsx", factory.simple(lambda wb: wb["Sheet1"].__setitem__("A1", "=#REF!")))
    repo.write("notes.txt", b"changed")
    repo.commit("feature work")
    text = pr_report(GitRepo.discover(repo.path), "main", "feature")
    assert text.startswith(MARKER)
    assert "| `book.xlsx` | modified |" in text
    assert "`old.xlsx → renamed.xlsx` | renamed |" in text
    assert "| `new.xlsx` | added |" in text
    assert "notes.txt" not in text                                  # only supported binary files
    assert "Sheet 'Summary' renamed to 'Overview'" in text
    assert "| Sales | `B3` | value changed | 110 | 999 |" in text
    assert "formula was replaced" not in text or "D5" in text
    assert "❌" in text and "#REF!" in text                           # lint finding for new.xlsx
    assert "⚠️" in text and "D5" in text                             # formula replaced by a value
    out = tmp_path / "r.md"
    assert main(["pr-report", "--repo", str(repo.path), "--base", "main", "--head", "feature", "-o", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == text


def test_pr_report_is_capped_and_lists_first_rows(repo):
    repo.write("big.xlsx", factory.simple())
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "f")

    def many(wb):
        for r in range(1, 200):
            wb["Sheet1"].cell(r, 5, r)
    repo.write("big.xlsx", factory.simple(many))
    repo.commit("many")
    text = pr_report(GitRepo.discover(repo.path), "main", "f", max_rows=10)
    assert "199 sheet/cell change(s) (first 10 shown)" in text
    assert text.count("| Sheet1 |") == 10


def test_pr_report_no_changes(repo):
    repo.write("a.txt", b"1")
    repo.commit("base")
    repo.git("checkout", "-q", "-b", "f")
    repo.write("a.txt", b"2")
    repo.commit("text only")
    assert "No workbook" in pr_report(GitRepo.discover(repo.path), "main", "f")
