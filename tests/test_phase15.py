"""Phase 15: Git LFS locking hints; Linux / macOS packages; VS Code extension."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from binarygit.git.repo import GitRepo
from binarygit.services import locks as locks_mod

ROOT = Path(__file__).resolve().parents[1]


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def lfs_repo(tmp_path, monkeypatch):
    """A repository whose ``git lfs ...`` calls are answered by a fake server."""
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.name", "Ann")
    git(r, "config", "user.email", "ann@example.invalid")
    (r / ".gitattributes").write_text("*.xlsx diff=binarygit merge=binarygit lockable\n*.docx diff=binarygit merge=binarygit\n")
    for n in ("budget.xlsx", "plan.xlsx", "report.xlsx", "memo.docx"):
        (r / n).write_bytes(b"PK v1")
    git(r, "add", ".")
    git(r, "commit", "-q", "-m", "init")
    for n in ("budget.xlsx", "plan.xlsx", "memo.docx"):
        (r / n).write_bytes(b"PK v2")
    server = {"locks": {"ours": [{"id": "1", "path": "plan.xlsx", "owner": {"name": "Ann"}, "locked_at": "2026-12-01"}],
                        "theirs": [{"id": "2", "path": "budget.xlsx", "owner": {"name": "Bob"}, "locked_at": "2026-12-02"}]},
              "calls": [], "offline": False}
    real_run = GitRepo.run

    def fake_run(self, *args, check=True, **kw):
        if args[:1] == ("lfs",):
            server["calls"].append(args)
            if args[1] == "version":
                return b"git-lfs/3.5.1 (fake)"
            if args[1] == "locks":
                if server["offline"] and "--cached" not in args:
                    from binarygit.core.errors import GitError
                    raise GitError("git lfs locks failed: connection refused", "connection refused", 2)
                if "--verify" in args:
                    return json.dumps(server["locks"]).encode()
                return json.dumps(server["locks"]["ours"] + server["locks"]["theirs"]).encode()
            if args[1] in ("lock", "unlock"):
                path = args[-1] if args[-1] != "--force" else args[-2]
                if args[1] == "lock":
                    server["locks"]["ours"].append({"id": "9", "path": path, "owner": {"name": "Ann"}})
                    return json.dumps({"id": "9", "path": path, "owner": {"name": "Ann"}}).encode()
                server["locks"]["ours"] = [x for x in server["locks"]["ours"] if x["path"] != path]
                return json.dumps({"unlocked": True}).encode()
        return real_run(self, *args, check=check, **kw)
    monkeypatch.setattr(GitRepo, "run", fake_run)
    monkeypatch.setattr(locks_mod, "_cache", {})
    return GitRepo(r), server


def test_lock_hints_for_changed_files(lfs_repo):
    repo, server = lfs_repo
    d = locks_mod.file_hints(repo, ["budget.xlsx", "plan.xlsx", "report.xlsx", "memo.docx"], {"memo.docx"})
    assert d["available"] and d["source"] == "server"
    f = d["files"]
    assert f["budget.xlsx"]["state"] == "locked_by_other" and f["budget.xlsx"]["owner"] == "Bob"
    assert f["plan.xlsx"]["state"] == "locked_by_you"
    assert f["report.xlsx"]["state"] == "lockable"                       # marked lockable, nobody holds it
    assert f["memo.docx"]["state"] == "suggest_lockable"                 # conflicted and not lockable
    assert [x["path"] for x in d["others"]] == ["budget.xlsx"]


def test_lock_cache_offline_fallback_and_lock_unlock(lfs_repo):
    repo, server = lfs_repo
    locks_mod.read_locks(repo)
    n = len(server["calls"])
    locks_mod.read_locks(repo)
    assert len(server["calls"]) == n                                      # second call answered from the cache
    server["offline"] = True
    st = locks_mod.read_locks(repo, refresh=True)
    assert st.source == "cached" and st.error is None
    server["offline"] = False
    locks_mod.set_lock(repo, "report.xlsx", True)
    assert locks_mod.file_hints(repo, ["report.xlsx"])["files"]["report.xlsx"]["state"] == "locked_by_you"
    locks_mod.set_lock(repo, "report.xlsx", False)
    assert locks_mod.file_hints(repo, ["report.xlsx"])["files"]["report.xlsx"]["state"] == "lockable"


def test_locks_without_git_lfs(tmp_path, monkeypatch):
    r = tmp_path / "plain"
    r.mkdir()
    git(r, "init", "-q")
    monkeypatch.setattr(locks_mod, "lfs_available", lambda repo: False)
    monkeypatch.setattr(locks_mod, "_cache", {})
    d = locks_mod.file_hints(GitRepo(r), ["a.xlsx"])
    assert not d["available"] and d["files"] == {}
    with pytest.raises(Exception, match="not installed"):
        locks_mod.set_lock(GitRepo(r), "a.xlsx", True)


def test_install_lockable_marks_new_and_existing_lines(tmp_path):
    from binarygit.git.install import write_attributes
    f = tmp_path / ".gitattributes"
    f.write_text("*.xlsx diff=binarygit merge=binarygit\n*.png binary\n")
    added = write_attributes(f, ["*.xlsx", "*.docx"], lockable=True)
    text = f.read_text()
    assert "*.xlsx diff=binarygit merge=binarygit lockable" in text
    assert "*.docx diff=binarygit merge=binarygit lockable" in text and "*.png binary\n" in text
    assert len(added) == 2
    assert write_attributes(f, ["*.xlsx", "*.docx"], lockable=True) == []    # idempotent


def test_locks_api_and_cli(lfs_repo, capsys):
    from fastapi.testclient import TestClient

    from binarygit.cli import main
    from binarygit.server.app import app
    repo, server = lfs_repo
    c = TestClient(app)
    d = c.get("/api/repo/locks", params={"repo": str(repo.root)}).json()
    assert d["files"]["budget.xlsx"]["state"] == "locked_by_other"
    r = c.post("/api/repo/lock", headers={"x-binarygit": "1"},
               json={"repo": str(repo.root), "path": "report.xlsx", "locked": True})
    assert r.status_code == 200
    bad = c.post("/api/repo/lock", headers={"x-binarygit": "1"},
                 json={"repo": str(repo.root), "path": "../outside.xlsx", "locked": True})
    assert bad.status_code >= 400
    assert main(["locks", "--repo", str(repo.root)]) == 1                     # a changed file is locked by Bob
    out = capsys.readouterr().out
    assert "budget.xlsx  locked by Bob" in out and "! budget.xlsx" in out


# ---------------------------------------------------------------- Linux / macOS packages

def _tools():
    import sys
    sys.path.insert(0, str(ROOT / "tools"))
    import build_deb
    import make_homebrew
    return build_deb, make_homebrew


def test_deb_package_layout(tmp_path):
    import io
    import tarfile
    pytest.importorskip("PIL")
    build_deb, _ = _tools()
    src = tmp_path / "binarygit"
    (src / "_internal").mkdir(parents=True)
    (src / "binarygit").write_bytes(b"\x7fELF")
    (src / "_internal" / "libpython3.12.so.1.0").write_bytes(b"x" * 5000)
    (src / "_internal" / "base_library.zip").write_bytes(b"PK")
    deb = build_deb.build(src, "1.2.3", "amd64", tmp_path / "out")
    assert deb.name == "binarygit_1.2.3_amd64.deb"
    m = build_deb.read_deb(deb)
    assert list(m) == ["debian-binary", "control.tar.gz", "data.tar.gz"] and m["debian-binary"] == b"2.0\n"
    ctl = tarfile.open(fileobj=io.BytesIO(m["control.tar.gz"]))
    control = ctl.extractfile("./control").read().decode()
    assert "Package: binarygit\nVersion: 1.2.3\nArchitecture: amd64\n" in control and "Depends: git" in control
    assert "opt/binarygit/binarygit" in ctl.extractfile("./md5sums").read().decode()
    data = {t.name: t for t in tarfile.open(fileobj=io.BytesIO(m["data.tar.gz"])).getmembers()}
    assert data["./opt/binarygit/binarygit"].mode == 0o755
    assert data["./opt/binarygit/_internal/base_library.zip"].mode == 0o644
    link = data["./usr/bin/binarygit"]
    assert link.issym() and link.linkname == "/opt/binarygit/binarygit"
    assert all(t.uid == 0 and t.uname == "root" for t in data.values())
    desktop = tarfile.open(fileobj=io.BytesIO(m["data.tar.gz"])).extractfile("./usr/share/applications/binarygit.desktop")
    assert "Exec=/usr/bin/binarygit gui" in desktop.read().decode()
    assert "./usr/share/icons/hicolor/256x256/apps/binarygit.png" in data


def test_homebrew_formula(tmp_path):
    import hashlib
    _, make_homebrew = _tools()
    arm = tmp_path / "binarygit-1.2.3-macos-arm64.zip"
    arm.write_bytes(b"arm build")
    f = make_homebrew.formula([arm], "https://example.invalid/v1.2.3/", "1.2.3", "https://example.invalid")
    assert 'url "https://example.invalid/v1.2.3/binarygit-1.2.3-macos-arm64.zip"' in f
    assert f'sha256 "{hashlib.sha256(b"arm build").hexdigest()}"' in f
    assert "depends_on arch: :arm64" in f and 'bin.install_symlink libexec/"binarygit"' in f
    intel = tmp_path / "binarygit-1.2.3-macos-x64.zip"
    intel.write_bytes(b"intel build")
    both = make_homebrew.formula([arm, intel], "https://example.invalid", "1.2.3", "https://example.invalid")
    assert "on_arm do" in both and "on_intel do" in both and "depends_on arch" not in both
    with pytest.raises(SystemExit):
        make_homebrew.formula([tmp_path / "binarygit-1.2.3-windows-x64.zip"], "u", "1.2.3", "h")


# ---------------------------------------------------------------- VS Code extension

def test_vscode_extension_manifest_matches_binarygit():
    import re

    from binarygit import __version__
    pkg = json.loads((ROOT / "vscode" / "package.json").read_text(encoding="utf-8"))
    assert pkg["version"] == __version__                                   # released together
    assert pkg["main"] == "./out/extension.js" and pkg["activationEvents"] == ["onStartupFinished"]
    # vsce writes a *file* named after --out when that folder is missing (fresh CI checkout): create it first
    assert "mkdirSync('../dist'" in pkg["scripts"]["package"] and pkg["scripts"]["package"].endswith("--out ../dist/")
    assert (ROOT / "vscode" / "LICENSE").exists()
    cmds = {c["command"] for c in pkg["contributes"]["commands"]}
    assert {"binarygit.openMerge", "binarygit.openDiff", "binarygit.showConflicts", "binarygit.openApp"} <= cmds
    links = (ROOT / "vscode" / "src" / "links.ts").read_text(encoding="utf-8")
    supported = re.findall(r'"\.(\w+)"', links.split("SUPPORTED = [", 1)[1].split("];", 1)[0])
    when = pkg["contributes"]["menus"]["explorer/context"][0]["when"]
    rx = re.compile(when.split("=~ /", 1)[1].rsplit("/i", 1)[0], re.I)
    assert all(rx.match("." + ext) for ext in supported), "explorer menu misses a supported extension"
    # every view the extension links to exists in the GUI
    store = (ROOT / "frontend" / "src" / "store.tsx").read_text(encoding="utf-8")
    for view in ("merge", "diff", "dashboard", "history"):
        assert f'"{view}"' in store
