"""Native OS dialogs for the local GUI.

Browsers cannot reveal the absolute path of a folder the user picks, so the
(local) server shows the operating system's folder picker itself.  The dialog
runs in a separate Python process so a Tk failure can never hang or crash the
API server.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from binarygit.core.errors import BinaryGitError

_SCRIPT = r"""
import json, sys
try:
    import tkinter as tk
    from tkinter import filedialog
except Exception as exc:
    print(json.dumps({"error": "tkinter is not available: %s" % exc})); sys.exit(0)
root = tk.Tk()
root.withdraw()
root.attributes("-topmost", True)   # appear in front of the browser
root.update()
path = filedialog.askdirectory(parent=root, title=sys.argv[1], initialdir=sys.argv[2] or None, mustexist=True)
root.destroy()
print(json.dumps({"path": path or None}))
"""


def pick_folder(title: str = "Select a Git repository folder", initial: str | None = None,
                timeout: int = 600) -> str | None:
    """Show the native folder picker; returns the chosen path or None if cancelled."""
    init = initial if initial and Path(initial).is_dir() else ""
    try:
        # a frozen build (binarygit.exe) cannot run "-c": it has a hidden subcommand instead
        cmd = [sys.executable, "_pick-folder"] if getattr(sys, "frozen", False) else [sys.executable, "-c", _SCRIPT]
        res = subprocess.run(cmd + [title, init], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise BinaryGitError("The folder dialog was open too long and was closed") from exc
    try:
        data = json.loads(res.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise BinaryGitError(f"Could not open the folder dialog: {res.stderr.strip() or 'no output'}") from exc
    if data.get("error"):
        raise BinaryGitError(f"Could not open the folder dialog ({data['error']}); type the path instead")
    return str(Path(data["path"])) if data.get("path") else None


def run_dialog_script(args: list[str]) -> None:
    """Entry point of the hidden '_pick-folder' subcommand (frozen builds)."""
    sys.argv = ["_pick-folder", *args]
    exec(compile(_SCRIPT, "<folder-dialog>", "exec"), {"__name__": "__main__"})  # noqa: S102 - our own constant
