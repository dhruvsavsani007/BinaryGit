import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """Keep settings / recent repos out of the real user profile."""
    monkeypatch.setenv("BINARYGIT_HOME", str(tmp_path / "bghome"))
    # the LibreOffice check is slow; dedicated tests in test_libreoffice.py enable it
    (tmp_path / "bghome").mkdir(exist_ok=True)
    (tmp_path / "bghome" / "settings.json").write_text('{"libreoffice_check": "off"}', encoding="utf-8")
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(k, raising=False)


class Repo:
    def __init__(self, path: Path):
        self.path = path

    def git(self, *args, check=True, env=None) -> subprocess.CompletedProcess:
        e = dict(os.environ)
        e.update({"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
                  "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid"})
        if env:
            e.update(env)
        res = subprocess.run(["git", *args], cwd=self.path, capture_output=True, text=True, env=e)
        if check and res.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed:\n{res.stdout}\n{res.stderr}")
        return res

    def write(self, name: str, data: bytes):
        p = self.path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def read(self, name: str) -> bytes:
        return (self.path / name).read_bytes()

    def commit(self, msg: str, *paths: str):
        self.git("add", *(paths or ["-A"]))
        self.git("commit", "-q", "-m", msg)

    def install_driver(self):
        from binarygit.git.install import install
        install("local", str(self.path))


@pytest.fixture
def repo(tmp_path) -> Repo:
    p = tmp_path / "repo"
    p.mkdir()
    r = Repo(p)
    r.git("init", "-q", "-b", "main")
    r.git("config", "user.name", "Test")
    r.git("config", "user.email", "test@example.invalid")
    r.git("config", "commit.gpgsign", "false")
    r.git("config", "core.autocrlf", "false")
    return r
