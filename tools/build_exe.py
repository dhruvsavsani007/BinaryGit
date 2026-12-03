"""Build a standalone BinaryGit that runs without Python (PyInstaller).

    pip install pyinstaller
    python tools/build_exe.py [--skip-smoke-test]

Output: ``dist/binarygit/`` (the executable plus its libraries) and
``dist/binarygit-<version>-<platform>.zip``.  Build the frontend first
(``npm run build`` in frontend/) so the GUI is bundled.  Optional heavy
packages (pyarrow for Parquet, test-only libraries) are left out; Parquet
files are then compared as whole files.
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# One folder, two programs sharing its libraries: binarygit (console: the Git drivers and the
# command line) and, on Windows, binarygitw (no console: the Start menu shortcut runs
# `binarygitw gui`, so no console window appears).
SPEC = r'''
from PyInstaller.utils.hooks import collect_submodules

hidden = (collect_submodules("uvicorn") + collect_submodules("binarygit") + collect_submodules("pystray")
          + ["tkinter", "tkinter.filedialog"])
a = Analysis([r"{main}"], datas=[(r"{static}", "binarygit/server/static")], hiddenimports=hidden,
             excludes=["pyarrow", "pandas", "pytest", "docx", "pptx", "lxml", "IPython", "matplotlib"])
pyz = PYZ(a.pure)
exes = [EXE(pyz, a.scripts, [], exclude_binaries=True, name="binarygit", console=True, icon=r"{icon}")]
if {windowed}:
    exes.append(EXE(pyz, a.scripts, [], exclude_binaries=True, name="binarygitw", console=False, icon=r"{icon}"))
coll = COLLECT(*exes, a.binaries, a.datas, name="binarygit")
'''


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-smoke-test", action="store_true")
    a = ap.parse_args()
    import PyInstaller.__main__

    from binarygit import __version__
    static = ROOT / "binarygit" / "server" / "static"
    if not (static / "index.html").exists():
        print("frontend not built: run 'npm run build' in frontend/ first", file=sys.stderr)
        return 1
    dist, build = ROOT / "dist", ROOT / "build" / "pyinstaller"
    build.mkdir(parents=True, exist_ok=True)
    spec = build / "binarygit.spec"
    spec.write_text(SPEC.format(main=str(ROOT / "binarygit" / "__main__.py"), static=str(static),
                                icon=str(ROOT / "packaging" / "binarygit.ico"), windowed=os.name == "nt"),
                    encoding="utf-8")
    PyInstaller.__main__.run([str(spec), "--noconfirm", "--clean", "--distpath", str(dist), "--workpath", str(build)])
    exe = dist / "binarygit" / ("binarygit.exe" if os.name == "nt" else "binarygit")
    if os.name == "nt" and not (dist / "binarygit" / "binarygitw.exe").exists():
        print("binarygitw.exe (the windowless launcher) is missing", file=sys.stderr)
        return 1
    if not a.skip_smoke_test:
        out = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=120)
        print(out.stdout.strip() or out.stderr.strip())
        if out.returncode != 0 or __version__ not in out.stdout:
            print("smoke test failed", file=sys.stderr)
            return 1
    plat = {"Windows": "windows", "Darwin": "macos"}.get(platform.system(), "linux")
    arch = platform.machine().lower().replace("amd64", "x64").replace("x86_64", "x64")
    archive = shutil.make_archive(str(dist / f"binarygit-{__version__}-{plat}-{arch}"), "zip", dist, "binarygit")
    print(f"built {exe}\npackaged {archive}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
