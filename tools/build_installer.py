"""Build the Windows installer from the standalone build (Inno Setup 6).

    python tools/build_exe.py                 # first: dist/binarygit/
    python tools/build_installer.py [--iscc PATH\\TO\\ISCC.exe] [--sign "signtool sign ... $f"]

Output: dist/binarygit-<version>-setup.exe (Inno Setup 6 or 7).  ISCC.exe is looked up with
--iscc, the ISCC environment variable, PATH and the usual install folders.

Signing: ``--sign`` (or the BINARYGIT_SIGN environment variable) is a command
line with ``$f`` where the file goes, e.g.
``signtool sign /f cert.pfx /p PASSWORD /fd sha256 /tr http://timestamp.digicert.com /td sha256 $f``.
It is applied to binarygit.exe before packaging and to the setup program.
Without it the installer is built unsigned (Windows SmartScreen then warns
on first run).
"""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CANDIDATES = [str(base / f"Inno Setup {v}" / "ISCC.exe") for v in (7, 6)
              for base in (Path(r"C:\Program Files (x86)"), Path(r"C:\Program Files"),
                           Path(os.environ.get("LOCALAPPDATA", "")) / "Programs")]


def find_iscc(explicit: str | None) -> str | None:
    for c in (explicit, os.environ.get("ISCC"), shutil.which("iscc"), *CANDIDATES):
        if c and Path(c).is_file():
            return c
    return None


def sign(cmd: str | None, f: Path) -> None:
    if not cmd:
        return
    args = [a.replace("$f", str(f)) for a in shlex.split(cmd, posix=False)]
    if not any(str(f) in a for a in args):
        args.append(str(f))
    subprocess.run(args, check=True)
    print(f"signed {f.name}")


def main() -> int:
    from binarygit import __version__
    ap = argparse.ArgumentParser()
    ap.add_argument("--iscc")
    ap.add_argument("--sign", default=os.environ.get("BINARYGIT_SIGN"))
    ap.add_argument("--source", default=str(ROOT / "dist" / "binarygit"))
    ap.add_argument("--output", default=str(ROOT / "dist"))
    a = ap.parse_args()
    src = Path(a.source)
    exe = src / "binarygit.exe"
    if not exe.is_file():
        print(f"{exe} not found: run tools/build_exe.py first", file=sys.stderr)
        return 1
    out = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=120)
    if __version__ not in out.stdout:
        print(f"{exe} reports {out.stdout.strip()!r}, expected {__version__}: rebuild it", file=sys.stderr)
        return 1
    iscc = find_iscc(a.iscc)
    if not iscc:
        print("ISCC.exe (Inno Setup 6) not found: install it or pass --iscc", file=sys.stderr)
        return 1
    sign(a.sign, exe)
    subprocess.run([iscc, "/Q", f"/DAppVersion={__version__}", f"/DSourceDir={src}", f"/DOutputDir={a.output}",
                    str(ROOT / "packaging" / "binarygit.iss")], check=True)
    setup = Path(a.output) / f"binarygit-{__version__}-setup.exe"
    sign(a.sign, setup)
    print(f"built {setup} ({setup.stat().st_size / 1e6:.1f} MB){'' if a.sign else ' - unsigned'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
