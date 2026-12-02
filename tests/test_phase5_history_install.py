"""Phase 5: cell history (#12) and installation (#22)."""

import subprocess
import sys

import openpyxl
import pytest
from fastapi.testclient import TestClient

import factory
from binarygit.cli import main
from binarygit.git import install as inst
from binarygit.git.repo import GitRepo
from binarygit.server.app import app
from binarygit.services import dialogs
from binarygit.services.cellhistory import cell_history


@pytest.fixture
def history_repo(repo):
    p = repo.path / "b.xlsx"

    def save(wb, msg):
        wb.save(p)
        repo.commit(msg)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    for i in range(1, 8):
        ws.cell(i, 1, f"r{i}")
        ws.cell(i, 2, i * 10)
    ws["C5"] = "=B5*2"
    save(wb, "create")
    wb = openpyxl.load_workbook(p)
    factory.excel_insert_rows(wb, "Data", 2, 2)          # C5 -> C7, formula shifts to =B7*2
    save(wb, "insert two rows")
    wb = openpyxl.load_workbook(p)
    wb["Data"]["C7"] = "=B7*3"
    save(wb, "change formula")
    wb = openpyxl.load_workbook(p)
    wb["Data"].title = "Numbers"
    save(wb, "rename sheet")
    wb = openpyxl.load_workbook(p)
    wb["Numbers"]["C7"] = 99
    wb.save(p)                                          # uncommitted change in the working tree
    return repo


def test_cell_history_follows_rows_renames_and_edits(history_repo):
    h = cell_history(GitRepo(history_repo.path), "b.xlsx", "Numbers", "C7")
    got = [(e["kind"], e["sheet"], e["ref"], e["formula"] or e["value"]) for e in h["entries"]]
    assert got == [
        ("changed", "Numbers", "C7", 99),                  # working tree
        ("moved", "Numbers", "C7", "=B7*3"),               # sheet renamed
        ("changed", "Data", "C7", "=B7*3"),                # formula edited
        ("moved", "Data", "C7", "=B7*2"),                  # rows inserted above: not a content change
        ("created", "Data", "C5", "=B5*2"),
    ]
    assert h["entries"][0]["commit"] is None and h["entries"][0]["before"]["formula"] == "=B7*3"
    assert h["entries"][1]["moved_from"] == "Data!C7"
    assert h["complete"]
    # starting from HEAD skips the working tree; a small limit reports an incomplete walk
    h2 = cell_history(GitRepo(history_repo.path), "b.xlsx", "Numbers", "C7", "HEAD", limit=2)
    assert [e["kind"] for e in h2["entries"]] == ["moved", "present"] and not h2["complete"]


def test_cell_history_api_and_cli(history_repo, capsys):
    c = TestClient(app)
    r = c.get("/api/history/cell", params={"repo": str(history_repo.path), "path": "b.xlsx", "sheet": "Numbers", "ref": "C7"})
    assert r.status_code == 200 and len(r.json()["entries"]) == 5
    assert c.get("/api/history/cell", params={"repo": str(history_repo.path), "path": "b.xlsx", "sheet": "Numbers",
                                               "ref": "nonsense"}).status_code == 400
    assert main(["cell-history", "b.xlsx", "Numbers!C7", "--repo", str(history_repo.path)]) == 0
    out = capsys.readouterr().out
    assert "rename sheet" in out and "(was at Data!C5)" in out
    assert main(["cell-history", "b.xlsx", "C7", "--repo", str(history_repo.path)]) == 2


def test_install_formats(repo):
    lines = inst.install("local", str(repo.path), formats=["sqlite", "json"])
    attrs = (repo.path / ".gitattributes").read_text(encoding="utf-8")
    assert "*.sqlite diff=binarygit merge=binarygit" in attrs
    assert "*.json merge=binarygit" in attrs and "*.json diff=" not in attrs
    assert any("*.db3" in x for x in lines)
    # default: the Office formats; running again adds nothing twice
    inst.install("local", str(repo.path))
    inst.install("local", str(repo.path))
    attrs = (repo.path / ".gitattributes").read_text(encoding="utf-8")
    assert attrs.count("*.docx diff=binarygit merge=binarygit") == 1 and "*.pptx" in attrs and "*.xlsx" in attrs
    with pytest.raises(ValueError):
        inst.patterns_for(["nope"])
    assert len(inst.patterns_for(["all"])) == sum(len(v) for v in inst.FORMAT_PATTERNS.values())


def test_standalone_build_uses_its_own_executable(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", "C:/Apps/BinaryGit/binarygit.exe")
    assert inst.default_command() == '"C:/Apps/BinaryGit/binarygit.exe"'
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout='{"path": null}\n', stderr="")
    monkeypatch.setattr(dialogs.subprocess, "run", fake_run)
    assert dialogs.pick_folder("Pick") is None
    assert seen["cmd"][:2] == ["C:/Apps/BinaryGit/binarygit.exe", "_pick-folder"]
