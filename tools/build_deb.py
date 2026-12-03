"""Build a Debian / Ubuntu package (.deb) from the standalone Linux build.

    python tools/build_exe.py            # on Linux: dist/binarygit/
    python tools/build_deb.py [--arch amd64] [--src dist/binarygit]

Output: ``dist/binarygit_<version>_<arch>.deb``, installable with
``sudo apt install ./binarygit_<version>_<arch>.deb``:

* the program in ``/opt/binarygit``, and ``/usr/bin/binarygit`` pointing to it;
* an application-menu entry (``binarygit gui``: background server, browser,
  tray icon) with the BinaryGit icon;
* depends on ``git``; suggests ``git-lfs`` (file locking) and ``libreoffice``
  (re-checking merged workbooks).

The package is assembled in Python (ar + tar), so it can be built - and its
contents checked - on any platform, without dpkg-deb.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import platform
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DESKTOP = """[Desktop Entry]
Type=Application
Name=BinaryGit
GenericName=Diff and merge for Office files
Comment=Compare and merge Excel, Word, PowerPoint and other binary files in Git
Exec=/usr/bin/binarygit gui
Icon=binarygit
Terminal=false
Categories=Development;RevisionControl;
Keywords=git;merge;diff;excel;xlsx;docx;pptx;
"""


def _arch() -> str:
    m = platform.machine().lower()
    return {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(m, m)


def _icon_png() -> bytes:
    from PIL import Image
    ico = Image.open(ROOT / "packaging" / "binarygit.ico")
    im = ico.ico.getimage(max(ico.info.get("sizes", [ico.size])))       # the largest picture in the .ico
    buf = io.BytesIO()
    im.convert("RGBA").resize((256, 256)).save(buf, "PNG")
    return buf.getvalue()


def _is_exec(p: Path, rel: str) -> bool:
    if rel == "binarygit":
        return True
    if os.name != "nt":
        return os.access(p, os.X_OK)
    return rel.endswith((".so",)) or ".so." in rel


def _tar(entries: list[tuple[str, bytes | None, int, str | None]]) -> bytes:
    """entries: (path, data or None for a directory, mode, symlink target)."""
    buf = io.BytesIO()
    now = int(time.time())
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.GNU_FORMAT) as t:
        for name, data, mode, link in entries:
            ti = tarfile.TarInfo("./" + name.lstrip("/"))
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = "root"
            ti.mtime = now
            ti.mode = mode
            if link is not None:
                ti.type = tarfile.SYMTYPE
                ti.linkname = link
                t.addfile(ti)
            elif data is None:
                ti.type = tarfile.DIRTYPE
                t.addfile(ti)
            else:
                ti.size = len(data)
                t.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def _ar(members: list[tuple[str, bytes]]) -> bytes:
    out = [b"!<arch>\n"]
    now = int(time.time())
    for name, data in members:
        hdr = f"{name:<16}{now:<12}{0:<6}{0:<6}{0o100644:<8o}{len(data):<10}`\n".encode()
        assert len(hdr) == 60
        out += [hdr, data, b"\n" if len(data) % 2 else b""]
    return b"".join(out)


def build(src: Path, version: str, arch: str, out_dir: Path) -> Path:
    if not (src / "binarygit").exists():
        raise SystemExit(f"{src}/binarygit not found: run tools/build_exe.py on Linux first")
    entries: list[tuple[str, bytes | None, int, str | None]] = []
    dirs: set[str] = set()

    def add_dirs(path: str) -> None:
        parts = path.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            d = "/".join(parts[:i])
            if d and d not in dirs:
                dirs.add(d)
                entries.append((d, None, 0o755, None))
    size = 0
    md5: list[str] = []
    for p in sorted(src.rglob("*")):
        if p.is_dir():
            continue
        rel = p.relative_to(src).as_posix()
        target = f"opt/binarygit/{rel}"
        add_dirs(target)
        data = p.read_bytes()
        size += len(data)
        entries.append((target, data, 0o755 if _is_exec(p, rel) else 0o644, None))
        md5.append(f"{hashlib.md5(data).hexdigest()}  {target}")  # noqa: S324 - dpkg's md5sums format
    extra = [("usr/share/applications/binarygit.desktop", DESKTOP.encode()),
             ("usr/share/icons/hicolor/256x256/apps/binarygit.png", _icon_png()),
             ("usr/share/doc/binarygit/copyright",
              (ROOT / "LICENSE").read_bytes() if (ROOT / "LICENSE").exists()
              else b"Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\n"
                   b"Upstream-Name: binarygit\n\nFiles: *\nLicense: MIT\n")]
    for target, data in extra:
        add_dirs(target)
        entries.append((target, data, 0o644, None))
        size += len(data)
        md5.append(f"{hashlib.md5(data).hexdigest()}  {target}")  # noqa: S324
    add_dirs("usr/bin/binarygit")
    entries.append(("usr/bin/binarygit", b"", 0o777, "/opt/binarygit/binarygit"))
    control = (f"Package: binarygit\nVersion: {version}\nArchitecture: {arch}\n"
               "Maintainer: BinaryGit maintainers <binarygit@users.noreply.github.com>\n"
               f"Installed-Size: {size // 1024}\nDepends: git\nSuggests: git-lfs, libreoffice-calc\n"
               "Section: vcs\nPriority: optional\nHomepage: https://github.com/dhruvsavsani007/BinaryGit\n"
               "Description: diff and three-way merge for Excel, Word, PowerPoint and other binary files in Git\n"
               " BinaryGit merges .xlsx/.docx/.pptx, LibreOffice, SQLite, Parquet, JSON, YAML, TOML and more\n"
               " cell by cell and paragraph by paragraph, as a Git merge driver, with a GUI in the browser.\n")
    control_tar = _tar([("control", control.encode(), 0o644, None),
                        ("md5sums", ("\n".join(md5) + "\n").encode(), 0o644, None)])
    data_tar = _tar(entries)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"binarygit_{version}_{arch}.deb"
    out.write_bytes(_ar([("debian-binary", b"2.0\n"), ("control.tar.gz", control_tar), ("data.tar.gz", data_tar)]))
    return out


def read_deb(path: Path) -> dict[str, bytes]:
    """The members of a .deb (for checks): {name: bytes}."""
    data = path.read_bytes()
    if not data.startswith(b"!<arch>\n"):
        raise ValueError("not an ar archive")
    pos, out = 8, {}
    while pos < len(data):
        hdr = data[pos:pos + 60]
        name, size = hdr[:16].decode().strip(), int(hdr[48:58].decode().strip())
        out[name] = data[pos + 60:pos + 60 + size]
        pos += 60 + size + (size % 2)
    return out


def main() -> int:
    from binarygit import __version__
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=str(ROOT / "dist" / "binarygit"))
    ap.add_argument("--arch", default=_arch())
    ap.add_argument("--out", default=str(ROOT / "dist"))
    a = ap.parse_args()
    out = build(Path(a.src), __version__, a.arch, Path(a.out))
    print(f"built {out} ({out.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
