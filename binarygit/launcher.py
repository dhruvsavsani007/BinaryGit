"""Start BinaryGit like a desktop app: no console window, one instance.

    binarygit gui [--repo PATH] [--port N] [--no-browser]

* If BinaryGit is already running for this user, the browser opens on it and
  nothing else starts.
* Otherwise a background copy of BinaryGit is started without a console
  window (``--foreground`` runs it in this process instead - used by that
  background copy and by the ``binarygitw`` entry point, which Windows
  starts without a console).  It writes ``~/.binarygit/server.json`` so the
  next start finds it, and logs to ``~/.binarygit/binarygit.log``.
* With the optional ``pystray`` package (``pip install binarygit[tray]``,
  included in the Windows installer) a tray icon offers *Open BinaryGit* and
  *Quit*.  Without it, BinaryGit is stopped from its Settings page.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from binarygit import __version__
from binarygit.services.settings import home

DEFAULT_PORT = 8765


def state_file() -> Path:
    return home() / "server.json"


def log_file() -> Path:
    return home() / "binarygit.log"


def running_url(timeout: float = 1.0) -> str | None:
    """The address of a BinaryGit already serving for this user, if any."""
    try:
        st = json.loads(state_file().read_text(encoding="utf-8"))
        url = st["url"]
        with urllib.request.urlopen(url + "api/ping", timeout=timeout) as r:
            if json.loads(r.read().decode()).get("app") == "binarygit":
                return url
    except Exception:  # noqa: BLE001 - not running, stale or unreadable
        return None
    return None


def _free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _open(url: str, repo: str | None) -> None:
    target = url
    if repo:
        from urllib.parse import quote
        target = f"{url}#/?repo={quote(str(Path(repo).resolve()))}"
    webbrowser.open(target)


CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000


def hide_child_consoles() -> None:
    """Windows: every program this process starts (git, LibreOffice, a second
    Python) gets no console window - a process without a visible console would
    otherwise give each of them a window that flashes up and closes."""
    if os.name != "nt" or getattr(subprocess.Popen, "_binarygit_hidden", False):
        return
    original = subprocess.Popen.__init__

    def init(self, *args, **kw):
        flags = kw.get("creationflags", 0) or 0
        if not flags & (0x00000008 | 0x00000010):               # unless DETACHED / NEW_CONSOLE was asked for
            kw["creationflags"] = flags | CREATE_NO_WINDOW
        original(self, *args, **kw)
    subprocess.Popen.__init__ = init
    subprocess.Popen._binarygit_hidden = True


def _spawn(argv: list[str]) -> None:
    """Start ``binarygit gui --foreground ...`` in the background, with a hidden console."""
    if getattr(sys, "frozen", False):
        # the console executable (binarygitw.exe has no console to give its children)
        exe = Path(sys.executable).with_name("binarygit.exe" if os.name == "nt" else "binarygit")
        cmd = [str(exe if exe.exists() else sys.executable), "gui", "--foreground", "--log", *argv]
    else:
        exe = sys.executable
        if os.name == "nt" and Path(exe).name.lower() == "pythonw.exe":
            p = Path(exe).with_name("python.exe")
            exe = str(p) if p.exists() else exe
        cmd = [exe, "-m", "binarygit", "gui", "--foreground", "--log", *argv]
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                "close_fds": True}
    if os.name == "nt":
        # a hidden console (not none): the git / LibreOffice processes the server starts share it
        # instead of each opening a console window of its own
        kw["creationflags"] = CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    else:
        kw["start_new_session"] = True
    subprocess.Popen(cmd, **kw)  # noqa: S603 - our own executable


def _tray_image():
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 2, 62, 62), radius=12, fill=(37, 99, 235, 255))
    try:
        d.text((13, 16), "01", fill=(255, 255, 255, 255), font_size=28)
    except TypeError:                              # Pillow < 10.1: default font only
        d.text((24, 26), "01", fill=(255, 255, 255, 255))
    return img


def serve(repo: str | None, port: int, browser: bool, tray: bool, log: bool = False) -> int:
    """Run the server in this process until Quit (tray, Settings page)."""
    hide_child_consoles()
    home().mkdir(parents=True, exist_ok=True)
    # (Windows reports the NUL device as a terminal: the background copy is told to log)
    if log or sys.stdout is None or sys.stderr is None:
        log = open(log_file(), "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - lives as long as the process
        sys.stdout = sys.stderr = log
    print(f"--- BinaryGit {__version__} starting {time.strftime('%Y-%m-%d %H:%M:%S')}", flush=True)
    from binarygit.server import app as server_app
    if not port:
        port = DEFAULT_PORT if _free(DEFAULT_PORT) else 0
    url, server = server_app.start_background(repo, port)
    stop = threading.Event()
    server_app.QUIT_HANDLERS.append(stop.set)
    state_file().write_text(json.dumps({"url": url, "pid": os.getpid(), "version": __version__}), encoding="utf-8")
    print(f"serving {url}", flush=True)
    if browser:
        _open(url, repo)
    icon = None
    if tray:
        try:
            import pystray
            icon = pystray.Icon("binarygit", _tray_image(), f"BinaryGit {__version__}", menu=pystray.Menu(
                pystray.MenuItem("Open BinaryGit", lambda: _open(url, None), default=True),
                pystray.MenuItem("Quit", lambda: stop.set())))
        except Exception as exc:  # noqa: BLE001 - no tray support: quit from the Settings page
            print(f"no tray icon ({exc})", flush=True)
            icon = None
    try:
        if icon is not None:
            def watch():
                while not stop.wait(0.5) and server.started:
                    pass
                icon.stop()
            threading.Thread(target=watch, daemon=True).start()
            icon.run()
        else:
            while not stop.wait(0.5):
                pass
    except KeyboardInterrupt:
        pass
    finally:
        server.should_exit = True
        try:
            st = json.loads(state_file().read_text(encoding="utf-8"))
            if st.get("pid") == os.getpid():
                state_file().unlink()
        except Exception:  # noqa: BLE001
            pass
        print("stopped", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="binarygit gui", description="Open BinaryGit without a console window")
    ap.add_argument("--repo", help="repository to open")
    ap.add_argument("--port", type=int, default=0, help=f"port (default {DEFAULT_PORT}, or any free one)")
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser")
    ap.add_argument("--no-tray", action="store_true", help="no tray icon")
    ap.add_argument("--foreground", action="store_true", help="serve in this process (no background copy)")
    ap.add_argument("--quit", action="store_true", help="stop the BinaryGit running in the background")
    ap.add_argument("--log", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args(argv if argv is not None else sys.argv[1:])
    url = running_url()
    if a.quit:
        if not url:
            print("BinaryGit is not running")
            return 0
        req = urllib.request.Request(url + "api/app/quit", data=b"{}", method="POST",
                                     headers={"x-binarygit": "1", "Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=5).read()
        except Exception as exc:  # noqa: BLE001
            print(f"could not stop BinaryGit: {exc}", file=sys.stderr)
            return 1
        for _ in range(50):
            if running_url(0.3) is None:
                print("BinaryGit stopped")
                return 0
            time.sleep(0.2)
        return 1
    if url:
        if not a.no_browser:
            _open(url, a.repo)
        print(f"BinaryGit is already running: {url}")
        return 0
    windowless = sys.stdout is None or os.path.basename(sys.executable).lower().startswith("pythonw")
    if a.foreground or windowless:
        return serve(a.repo, a.port, not a.no_browser, not a.no_tray, a.log)
    extra = [x for x in (["--repo", a.repo] if a.repo else []) + (["--port", str(a.port)] if a.port else [])
             + (["--no-browser"] if a.no_browser else []) + (["--no-tray"] if a.no_tray else [])]
    _spawn(extra)
    for _ in range(100):                           # wait until it answers, so the caller can rely on it
        url = running_url(0.5)
        if url:
            print(f"BinaryGit is running in the background: {url}  (log: {log_file()})")
            return 0
        time.sleep(0.2)
    print(f"BinaryGit did not start; see {log_file()}", file=sys.stderr)
    return 1


def gui_main() -> None:
    """Entry point of ``binarygitw`` (a windowless executable on Windows)."""
    sys.exit(main())
