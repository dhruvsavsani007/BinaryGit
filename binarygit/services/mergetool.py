"""``git mergetool`` / ``git difftool`` integration.

``binarygit install`` registers both tools, so in any repository::

    git mergetool --tool=binarygit [file.xlsx]
    git difftool  --tool=binarygit [rev] -- file.docx

mergetool merges the file three-way.  A clean result is written at once;
otherwise the conflicts open in the BinaryGit GUI (or, with ``--cli``, are
asked in the terminal) and the command waits until the resolution has been
written.  Exit code 0 tells Git the file is resolved (``trustExitCode``);
anything else leaves the conflict in place.  Editors that run Git for you
(VS Code's terminal, GitHub Desktop's "Open in command line") use the same
commands.
"""

from __future__ import annotations

import sys
import time
import webbrowser
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from binarygit.core.errors import BinaryGitError
from binarygit.core.model import MergeSession
from binarygit.core.registry import find_plugin

Out = Callable[[str], None]


def ask_conflicts(s: MergeSession, out: Out, ask: Callable[[str], str] = input) -> None:
    """Resolve the open conflicts of a session one by one in the terminal."""
    for c in s.conflicts:
        if c.resolved:
            continue
        loc = f"{c.sheet or ''}{'!' + c.ref if c.ref else ''}"
        out(f"\n[{c.category}] {loc}\n  {c.description}\n  base:   {c.base!r}\n  ours:   {c.ours!r}\n  theirs: {c.theirs!r}")
        while True:
            ans = ask(f"  choose {'/'.join(c.options)} (or 'q' to stop): ").strip()
            if ans == "q":
                return
            if ans in c.options:
                manual = ask("  value: ") if ans == "manual" else None
                s.resolve(c.id, ans, manual)
                break


def _rel(repo, merged: str) -> str:
    p = Path(merged)
    if not p.is_absolute():
        p = Path.cwd() / p
    return p.resolve().relative_to(repo.root.resolve()).as_posix()


def mergetool(base: str | None, local: str, remote: str, merged: str, *, cli: bool = False,
              open_browser: bool = True, out: Out = print, ask: Callable[[str], str] = input,
              wait: Callable[[], bool] | None = None) -> int:
    from binarygit.services.sessions import manager
    from binarygit.services.workspace import open_repo
    try:
        repo = open_repo(".")
        rel = _rel(repo, merged)
    except (BinaryGitError, ValueError) as exc:
        out(f"binarygit mergetool: must run inside the repository of {merged}: {exc}")
        return 2
    ours = Path(local).read_bytes()
    plugin = find_plugin(rel, ours)
    if not plugin.capabilities.merge:
        out(f"binarygit mergetool: {plugin.label} files cannot be merged; use git checkout --ours/--theirs {rel}")
        return 1
    try:
        e = manager.from_conflict(repo, rel, reuse=True)
    except BinaryGitError as exc:
        out(f"binarygit mergetool: {exc}")
        return 1
    s = e.session
    if s.is_complete:
        res = manager.apply(e.id, confirm=True)
        out(f"{rel}: merged automatically ({len(s.notes)} change(s) combined), validated and written"
            + (f"; backup {res['backup']}" if res.get("backup") else ""))
        return 0
    out(f"{rel}: {len(s.unresolved)} conflict(s) need a decision")
    if cli:
        ask_conflicts(s, out, ask)
        if not s.is_complete:
            out(f"{len(s.unresolved)} conflict(s) unresolved; nothing written")
            return 1
        try:
            manager.apply(e.id, confirm=True)
        except BinaryGitError as exc:
            out(f"not written: {exc}")
            return 1
        out(f"{rel}: resolved, validated and written")
        return 0
    from binarygit.server.app import start_background
    url, server = start_background(str(repo.root))
    page = f"{url}#/merge?path={quote(rel)}"
    out(f"Resolve the conflicts in your browser: {page}\n"
        f"Click 'Write merged file' when done (Ctrl+C here to give up and keep the conflict).")
    if open_browser:
        webbrowser.open(page)
    key = (str(repo.root), rel)
    start = len(manager.applied_log)
    try:
        while key not in manager.applied_log[start:]:
            if wait is not None and not wait():
                return 1
            time.sleep(0.3)
    except KeyboardInterrupt:
        out("\ncancelled: the conflict is left as it was")
        return 1
    finally:
        server.should_exit = True
    out(f"{rel}: resolved in the GUI, validated and written")
    return 0


def difftool(local: str, remote: str, path: str | None = None, *, cli: bool = False, open_browser: bool = True,
             out: Out = print, wait: Callable[[], bool] | None = None) -> int:
    name = path or Path(remote).name
    old, new = Path(local).read_bytes(), Path(remote).read_bytes()
    plugin = find_plugin(name, new or old)
    fd = plugin.diff(old, new, name, "before", "after")
    if cli:
        summ = fd.summary()
        out(f"{name}: {summ['total']} change(s) "
            + ", ".join(f"{k}={v}" for k, v in summ["by_category"].items() if v))
        for c in fd.changes:
            out(f"  {c.category:<9} {c.description}")
        return 0
    if fd.identical:
        out(f"{name}: no differences")
        return 0
    d = fd.to_dict()
    d.setdefault("view", {}).setdefault("plugin", plugin.name)
    from binarygit.server import app as app_mod
    token = app_mod.add_preset_diff(name, d)
    url, server = app_mod.start_background()
    page = f"{url}#/diff?preset={token}"
    out(f"{name}: {len(fd.changes)} change(s) - {page}")
    if open_browser:
        webbrowser.open(page)
    def until_loaded():
        # not interactive: keep serving until the page has loaded the comparison
        t0 = time.time()
        while token not in app_mod.PRESET_FETCHED and time.time() - t0 < 120:
            time.sleep(0.2)
        time.sleep(2)
    try:
        if wait is not None:
            while wait() and token not in app_mod.PRESET_FETCHED:
                time.sleep(0.2)
        elif sys.stdin is not None and sys.stdin.isatty():
            try:
                input("Press Enter for the next file ...")
            except EOFError:          # Windows reports the NUL device as a terminal
                until_loaded()
        else:
            until_loaded()
    except KeyboardInterrupt:
        pass
    finally:
        server.should_exit = True
    return 0
