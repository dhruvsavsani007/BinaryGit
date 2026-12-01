"""User settings persisted at ~/.binarygit/settings.json (override with the
BINARYGIT_HOME environment variable)."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

_lock = threading.Lock()


def home() -> Path:
    return Path(os.environ.get("BINARYGIT_HOME") or (Path.home() / ".binarygit"))


@dataclass
class Settings:
    git_path: str = "git"
    recent_repos: list[str] = field(default_factory=list)
    # diff behaviour
    ignore_formatting: bool = False
    ignore_calculated: bool = False       # hide "cached value changed" for unchanged formulas
    show_volatile: bool = False           # show lastModifiedBy / modified timestamps
    # merge preferences
    conflict_output: str = "ours"         # "ours" | "partial" (working file content on conflict)
    auto_stage_after_resolve: bool = False
    create_backups: bool = True
    # verify merged workbooks with LibreOffice: "auto" (when installed) | "required" | "off"
    libreoffice_check: str = "auto"
    libreoffice_path: str = ""            # empty = auto-detect
    # file selection
    ignore_patterns: list[str] = field(default_factory=lambda: ["~$*"])   # Excel lock files

    def merge_options(self) -> dict:
        return {"libreoffice": self.libreoffice_check, "libreoffice_path": self.libreoffice_path or None}

    def diff_options(self) -> dict:
        return {"ignore_formatting": self.ignore_formatting, "ignore_calculated": self.ignore_calculated,
                "show_volatile": self.show_volatile}

    def to_dict(self) -> dict:
        return asdict(self)


def load() -> Settings:
    p = home() / "settings.json"
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            known = {k: v for k, v in data.items() if k in Settings.__dataclass_fields__}
            return Settings(**known)
        except (ValueError, TypeError):
            pass
    return Settings()


def save(s: Settings) -> None:
    with _lock:
        d = home()
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / "settings.json.tmp"
        tmp.write_text(json.dumps(s.to_dict(), indent=2), encoding="utf-8")
        os.replace(tmp, d / "settings.json")


def update(changes: dict) -> Settings:
    s = load()
    for k, v in changes.items():
        if k in Settings.__dataclass_fields__ and k != "recent_repos":
            setattr(s, k, v)
    if s.conflict_output not in ("ours", "partial"):
        s.conflict_output = "ours"
    if s.libreoffice_check not in ("auto", "required", "off"):
        s.libreoffice_check = "auto"
    save(s)
    return s


def remember_repo(path: str) -> None:
    s = load()
    p = str(Path(path).resolve())
    s.recent_repos = [p] + [r for r in s.recent_repos if r != p]
    s.recent_repos = s.recent_repos[:15]
    save(s)
