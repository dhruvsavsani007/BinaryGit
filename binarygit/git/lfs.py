"""Git LFS support.

With Git LFS, Git stores small pointer files and the real content lives in
the LFS object store.  Git hands merge drivers the *pointer* text, so the
driver must fetch the real workbooks (``git lfs smudge``), merge them, and
give Git a pointer back (``git lfs clean`` stores the merged workbook in the
LFS store and prints its pointer).
"""

from __future__ import annotations

import subprocess

from binarygit.core.errors import GitError

POINTER_HEADER = b"version https://git-lfs.github.com/spec/v1"


def is_pointer(data: bytes | None) -> bool:
    return bool(data) and data.startswith(POINTER_HEADER) and len(data) < 1024


def _run(args: list[str], data: bytes, cwd: str | None, git: str = "git") -> bytes:
    try:
        res = subprocess.run([git, "lfs", *args], input=data, capture_output=True, cwd=cwd)
    except FileNotFoundError as exc:
        raise GitError("Git LFS is required for this file but git was not found") from exc
    if res.returncode != 0:
        err = res.stderr.decode(errors="replace").strip()
        raise GitError(f"git lfs {args[0]} failed: {err or res.returncode}", err, res.returncode)
    return res.stdout


def smudge(data: bytes, path: str, cwd: str | None = None) -> bytes:
    """Pointer -> real content (downloads the object if it is not local)."""
    return _run(["smudge", "--", path], data, cwd)


def clean(data: bytes, path: str, cwd: str | None = None) -> bytes:
    """Real content -> pointer, storing the content in the local LFS store."""
    return _run(["clean", "--", path], data, cwd)
