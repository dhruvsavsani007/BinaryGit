"""Git diff/merge driver entry points.

merge driver protocol (gitattributes(5)):
    driver = binarygit merge-driver %O %A %B %P
    %O base (ancestor) temp file, %A ours temp file - the result must be
    written here, %B theirs temp file, %P pathname in the repository.
    exit 0 = merged cleanly, non-zero = conflict / failure.

Safety rules implemented here:
* %O/%A/%B are only read during analysis.
* %A is overwritten only with a merged result that passed validation.
* On conflict %A is left as ours (or with a partial merge when explicitly
  configured) and a JSON conflict report is written to
  ``.git/binarygit/conflicts/`` for the GUI / ``binarygit resolve``.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

from binarygit.core.errors import BinaryGitError
from binarygit.core.registry import find_plugin
from binarygit.git import lfs

EXIT_OK = 0
EXIT_CONFLICT = 1
EXIT_ERROR = 2   # still non-zero -> git treats the file as conflicted


def _git_dir() -> Path | None:
    import subprocess
    try:
        out = subprocess.run(["git", "rev-parse", "--git-dir"], capture_output=True, check=False)
    except FileNotFoundError:
        return None
    if out.returncode != 0:
        return None
    return Path(out.stdout.decode().strip()).resolve()


def report_path(git_dir: Path, repo_path: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", repo_path)
    return git_dir / "binarygit" / "conflicts" / f"{safe}.json"


def atomic_write(path: Path, data: bytes) -> None:
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=".binarygit-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def merge_driver(base_path: str, ours_path: str, theirs_path: str, repo_path: str = "",
                 conflict_output: str = "ours", quiet: bool = False, out=None) -> int:
    out = out or sys.stderr
    def say(msg: str):
        if not quiet:
            print(f"binarygit: {msg}", file=out)

    name = repo_path or ours_path
    try:
        base = Path(base_path).read_bytes() if base_path and Path(base_path).exists() else b""
        ours = Path(ours_path).read_bytes()
        theirs = Path(theirs_path).read_bytes()
    except OSError as exc:
        say(f"cannot read merge inputs for {name}: {exc}")
        return EXIT_ERROR

    # Git LFS: git hands us pointer files - merge the real workbooks instead and
    # give git a pointer back (the merged content goes into the LFS store)
    use_lfs = lfs.is_pointer(ours) or lfs.is_pointer(theirs)
    if use_lfs:
        try:
            base = lfs.smudge(base, name) if lfs.is_pointer(base) else base
            ours = lfs.smudge(ours, name) if lfs.is_pointer(ours) else ours
            theirs = lfs.smudge(theirs, name) if lfs.is_pointer(theirs) else theirs
        except BinaryGitError as exc:
            say(f"{name}: cannot read Git LFS content ({exc}); leaving ours unchanged")
            return EXIT_ERROR

    def store(data: bytes) -> None:
        atomic_write(Path(ours_path), lfs.clean(data, name) if use_lfs else data)

    plugin = find_plugin(name, ours or theirs)
    try:
        from binarygit.services.settings import load as _load_settings
        session = plugin.merge(base or None, ours, theirs, name, _load_settings().merge_options())
    except BinaryGitError as exc:
        say(f"{name}: cannot merge automatically - {exc}")
        _write_report(name, {"path": name, "status": "error", "error": str(exc), "time": time.time()})
        return EXIT_ERROR
    except Exception as exc:  # noqa: BLE001 - never crash git
        say(f"{name}: internal error during merge - {exc!r}; leaving ours unchanged")
        return EXIT_ERROR

    report = session.to_dict()
    report["time"] = time.time()
    if session.conflicts:
        report["status"] = "conflicts"
        if conflict_output == "partial":
            try:
                partial = session.build_output(allow_unresolved=True)
                if session.validate(partial).ok:
                    store(partial)
                    report["working_file"] = "partial merge (conflicts default to ours)"
            except Exception as exc:  # noqa: BLE001
                say(f"{name}: partial output failed ({exc}); leaving ours")
        _write_report(name, report)
        cats = ", ".join(f"{k}: {v}" for k, v in sorted(report["categories"].items()))
        say(f"{name}: {len(session.conflicts)} conflict(s) need manual resolution ({cats}). "
            f"Run 'binarygit resolve {name}' or open the BinaryGit GUI.")
        return EXIT_CONFLICT

    try:
        merged = session.build_output()
        validation = session.validate(merged)
    except Exception as exc:  # noqa: BLE001
        say(f"{name}: failed to build merged output ({exc}); leaving ours unchanged")
        return EXIT_ERROR
    if not validation.ok:
        report["status"] = "validation_failed"
        report["validation"] = validation.to_dict()
        _write_report(name, report)
        say(f"{name}: merged output failed validation ({'; '.join(validation.errors[:3])}); leaving ours unchanged")
        return EXIT_ERROR
    try:
        store(merged)
    except BinaryGitError as exc:
        say(f"{name}: cannot store the merged workbook in Git LFS ({exc}); leaving ours unchanged")
        return EXIT_ERROR
    say(f"{name}: merged automatically ({len(session.notes)} change(s) from both sides combined)")
    return EXIT_OK


def _write_report(repo_path: str, report: dict) -> None:
    gd = _git_dir()
    if gd is None:
        return
    p = report_path(gd, repo_path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    except OSError:
        pass


def textconv(path: str, out=None) -> int:
    """Print a text rendering; never fails hard (git diff would abort)."""
    out = out or sys.stdout
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        out.write(f"<binarygit: cannot read {path}: {exc}>\n")
        return 0
    if lfs.is_pointer(data):
        try:
            data = lfs.smudge(data, path)
        except BinaryGitError as exc:
            out.write(f"<binarygit: Git LFS object not available: {exc}>\n")
            return 0
    plugin = find_plugin(path, data)
    try:
        text = plugin.textconv(data, path)
    except BinaryGitError as exc:
        text = f"<binarygit: {exc}>\n" + find_plugin("x.bin").textconv(data, path)
    except Exception as exc:  # noqa: BLE001
        text = f"<binarygit: unexpected error {exc!r}>\n"
    out.write(text)
    out.flush()
    return 0
