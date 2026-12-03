"""Configure Git to use BinaryGit as diff textconv and merge driver."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_PATTERNS = ["*.xlsx", "*.xlsm", "*.xltx", "*.xltm", "*.xls", "*.xlsb"]
DRIVER = "binarygit"

# --formats groups.  Text formats (json, yaml, toml, xml) only get the merge driver: Git's
# own line diff stays, BinaryGit replaces the line-based merge.
FORMAT_PATTERNS: dict[str, list[str]] = {
    "excel": DEFAULT_PATTERNS,
    "word": ["*.docx", "*.docm", "*.dotx", "*.dotm"],
    "powerpoint": ["*.pptx", "*.pptm", "*.potx", "*.ppsx"],
    "odf": ["*.odt", "*.ods", "*.odp", "*.ott", "*.ots", "*.otp"],
    "sqlite": ["*.sqlite", "*.sqlite3", "*.db3"],
    "parquet": ["*.parquet"],
    "csv": ["*.csv", "*.tsv"],
    "image": ["*.png", "*.jpg", "*.jpeg", "*.gif", "*.bmp", "*.webp", "*.tif", "*.tiff"],
    "json": ["*.json"],
    "yaml": ["*.yaml", "*.yml"],
    "toml": ["*.toml"],
    "xml": ["*.csproj", "*.vbproj", "*.fsproj", "*.props", "*.targets", "*.resx", "*.xaml"],
}
MERGE_ONLY = {"csv", "json", "yaml", "toml", "xml"}
DEFAULT_FORMATS = ["excel", "word", "powerpoint"]


def patterns_for(formats: list[str]) -> list[str]:
    """``.gitattributes`` lines ("pattern attrs") for format groups; 'all' selects every group."""
    names = list(FORMAT_PATTERNS) if "all" in formats else formats
    out = []
    for f in names:
        if f not in FORMAT_PATTERNS:
            raise ValueError(f"unknown format {f!r} (choose from {', '.join(FORMAT_PATTERNS)}, all)")
        attrs = f"merge={DRIVER}" if f in MERGE_ONLY else f"diff={DRIVER} merge={DRIVER}"
        out += [f"{p} {attrs}" for p in FORMAT_PATTERNS[f]]
    return out


def default_command() -> str:
    """Command line used by git to invoke us.  Uses the current interpreter so
    the driver works inside virtualenvs; forward slashes keep Git's sh happy
    on Windows."""
    exe = Path(sys.executable).as_posix()
    if getattr(sys, "frozen", False):        # standalone build: the executable is the CLI
        return f'"{exe}"'
    return f'"{exe}" -m binarygit'


def _git(args: list[str], cwd: str | None, git: str = "git") -> subprocess.CompletedProcess:
    return subprocess.run([git, *args], cwd=cwd, capture_output=True, text=True)


def install(scope: str = "local", repo: str | None = None, command: str | None = None,
            attributes: bool = True, patterns: list[str] | None = None, git: str = "git",
            formats: list[str] | None = None, lockable: bool = False) -> list[str]:
    """Configure the drivers.  ``patterns`` (explicit globs, diff + merge) win over
    ``formats`` (groups from FORMAT_PATTERNS; default: the Office formats).
    ``lockable``: also mark the files lockable for Git LFS file locking."""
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
        # git mergetool / difftool --tool=binarygit (GUI in the browser; --cli for the terminal)
        (f"mergetool.{DRIVER}.cmd", f'{cmd} mergetool "$BASE" "$LOCAL" "$REMOTE" "$MERGED"'),
        (f"mergetool.{DRIVER}.trustExitCode", "true"),
        (f"difftool.{DRIVER}.cmd", f'{cmd} difftool "$LOCAL" "$REMOTE" "$MERGED"'),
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
        actions += write_attributes(attr_file, patterns or patterns_for(formats or DEFAULT_FORMATS), lockable)
    return actions


def write_attributes(attr_file: Path, patterns: list[str], lockable: bool = False) -> list[str]:
    """Add one line per pattern (unless BinaryGit already has one); with
    ``lockable`` the lines - new and existing - also get the LFS ``lockable``
    attribute (files become read-only until locked with ``git lfs lock``)."""
    existing = attr_file.read_text(encoding="utf-8") if attr_file.exists() else ""
    lines = existing.splitlines()
    added = []
    for entry in patterns:
        # an entry is a bare glob (diff + merge) or a full "glob attrs" line
        p, _, attrs = entry.partition(" ")
        line = f"{p} {attrs}" if attrs else f"{p} diff={DRIVER} merge={DRIVER}"
        if lockable:
            line += " lockable"
        mine = [i for i, ln in enumerate(lines) if ln.split()[:1] == [p] and f"merge={DRIVER}" in ln]
        if not mine:
            lines.append(line)
            added.append(line)
        elif lockable:
            for i in mine:
                if "lockable" not in lines[i].split():
                    lines[i] = lines[i].rstrip() + " lockable"
                    added.append(lines[i])
    if added:
        text = "\n".join(lines).rstrip("\n") + "\n"
        attr_file.write_text(text, encoding="utf-8")
    return [f"{attr_file}: + {a}" for a in added]


def uninstall(scope: str = "local", repo: str | None = None, git: str = "git") -> list[str]:
    flag = ["--global"] if scope == "global" else ["--local"]
    actions = []
    for section in (f"diff.{DRIVER}", f"merge.{DRIVER}", f"mergetool.{DRIVER}", f"difftool.{DRIVER}"):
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
        "mergetool": get(f"mergetool.{DRIVER}.cmd"),
        "configured": bool(get(f"merge.{DRIVER}.driver")),
    }
