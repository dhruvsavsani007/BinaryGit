"""Configure Git to use BinaryGit as diff textconv and merge driver."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_PATTERNS = ["*.xlsx", "*.xlsm", "*.xltx", "*.xltm", "*.xls", "*.xlsb"]
DRIVER = "binarygit"


def default_command() -> str:
    """Command line used by git to invoke us.  Uses the current interpreter so
    the driver works inside virtualenvs; forward slashes keep Git's sh happy
    on Windows."""
    exe = Path(sys.executable).as_posix()
    return f'"{exe}" -m binarygit'


def _git(args: list[str], cwd: str | None, git: str = "git") -> subprocess.CompletedProcess:
    return subprocess.run([git, *args], cwd=cwd, capture_output=True, text=True)


def install(scope: str = "local", repo: str | None = None, command: str | None = None,
            attributes: bool = True, patterns: list[str] | None = None, git: str = "git") -> list[str]:
    if scope not in ("local", "global"):
        raise ValueError("scope must be 'local' or 'global'")
    cmd = command or default_command()
    flag = ["--global"] if scope == "global" else ["--local"]
    actions = []
    settings = [
        (f"diff.{DRIVER}.textconv", f"{cmd} textconv"),
        (f"diff.{DRIVER}.cachetextconv", "true"),
        (f"merge.{DRIVER}.name", "Binary Git Merge"),
        (f"merge.{DRIVER}.driver", f"{cmd} merge-driver %O %A %B %P"),
    ]
    for key, value in settings:
        r = _git(["config", *flag, key, value], repo, git)
        if r.returncode != 0:
            raise RuntimeError(f"git config {key} failed: {r.stderr.strip()}")
        actions.append(f"git config {flag[0]} {key} {value!r}")
    if attributes:
        if scope == "global":
            r = _git(["config", "--global", "core.attributesFile"], repo, git)
            attr_file = Path(r.stdout.strip()).expanduser() if r.stdout.strip() else Path.home() / ".gitattributes"
            if not r.stdout.strip():
                _git(["config", "--global", "core.attributesFile", attr_file.as_posix()], repo, git)
                actions.append(f"git config --global core.attributesFile {attr_file.as_posix()}")
        else:
            root = _git(["rev-parse", "--show-toplevel"], repo, git).stdout.strip()
            if not root:
                raise RuntimeError("Not inside a Git repository")
            attr_file = Path(root) / ".gitattributes"
        actions += write_attributes(attr_file, patterns or DEFAULT_PATTERNS)
    return actions


def write_attributes(attr_file: Path, patterns: list[str]) -> list[str]:
    existing = attr_file.read_text(encoding="utf-8") if attr_file.exists() else ""
    lines = existing.splitlines()
    added = []
    for p in patterns:
        line = f"{p} diff={DRIVER} merge={DRIVER}"
        if not any(ln.split()[:1] == [p] and f"merge={DRIVER}" in ln for ln in lines if ln.strip()):
            lines.append(line)
            added.append(line)
    if added:
        text = "\n".join(lines).rstrip("\n") + "\n"
        attr_file.write_text(text, encoding="utf-8")
    return [f"{attr_file}: + {a}" for a in added]


def uninstall(scope: str = "local", repo: str | None = None, git: str = "git") -> list[str]:
    flag = ["--global"] if scope == "global" else ["--local"]
    actions = []
    for section in (f"diff.{DRIVER}", f"merge.{DRIVER}"):
        r = _git(["config", *flag, "--remove-section", section], repo, git)
        if r.returncode == 0:
            actions.append(f"removed [{section.replace('.', ' ', 1)}] from {scope} config")
    return actions


def status(repo: str | None = None, git: str = "git") -> dict:
    def get(key):
        r = _git(["config", "--get", key], repo, git)
        return r.stdout.strip() or None
    return {
        "git": shutil.which(git) or git,
        "textconv": get(f"diff.{DRIVER}.textconv"),
        "merge_driver": get(f"merge.{DRIVER}.driver"),
        "configured": bool(get(f"merge.{DRIVER}.driver")),
    }
