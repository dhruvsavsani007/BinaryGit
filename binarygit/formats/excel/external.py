"""Independent verification of a merged workbook with LibreOffice.

LibreOffice is a full spreadsheet engine: it must be able to open the file,
it recalculates every formula, and it lets us compare what a real application
sees with what the merge plan intended.

The check runs ``soffice --headless --convert-to xlsx`` in a throw-away user
profile (so it never interferes with a LibreOffice window the user has open)
and re-reads the converted copy with BinaryGit's own parser.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

_CANDIDATES = [
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    "/usr/bin/soffice", "/usr/bin/libreoffice", "/usr/local/bin/soffice", "/snap/bin/libreoffice",
]
ERROR_VALUES = {"#REF!", "#NAME?", "#VALUE!", "#DIV/0!", "#N/A", "#NUM!", "#NULL!"}


def find_soffice(explicit: str | None = None) -> str | None:
    for c in [explicit, os.environ.get("BINARYGIT_SOFFICE")]:
        if c and Path(c).exists():
            return c
    for name in ("soffice", "libreoffice"):
        p = shutil.which(name)
        if p:
            return p
    for c in _CANDIDATES:
        if Path(c).exists():
            return c
    return None


def convert_with_libreoffice(data: bytes, soffice: str, suffix: str = ".xlsx", timeout: int = 180) -> bytes:
    """Round-trip ``data`` through LibreOffice; returns the converted .xlsx."""
    with tempfile.TemporaryDirectory(prefix="binarygit-lo-") as tmp:
        tmpdir = Path(tmp)
        src = tmpdir / f"merged{suffix}"
        src.write_bytes(data)
        out_dir = tmpdir / "out"
        profile = (tmpdir / "profile").as_uri()
        cmd = [soffice, f"-env:UserInstallation={profile}", "--headless", "--norestore", "--nologo",
               "--nolockcheck", "--convert-to", "xlsx", "--outdir", str(out_dir), str(src)]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"LibreOffice did not finish within {timeout}s") from exc
        out = out_dir / "merged.xlsx"
        if not out.exists():
            raise RuntimeError("LibreOffice could not open the file: " +
                               (res.stderr.strip() or res.stdout.strip() or f"exit code {res.returncode}"))
        return out.read_bytes()


def libreoffice_check(data: bytes, sess, soffice: str, report, fmt: str = "xlsx") -> None:
    """Append LibreOffice findings to ``report`` (a ValidationReport)."""
    from binarygit.formats.excel.parser import load_workbook
    try:
        converted = convert_with_libreoffice(data, soffice, "." + fmt)
        lo = load_workbook(converted, "LibreOffice copy")
    except Exception as exc:  # noqa: BLE001
        report.errors.append(f"LibreOffice check failed: {exc}")
        return
    report.checks.append("Opened and recalculated successfully by LibreOffice")
    if sess is None or getattr(sess, "whole_file_choice", None) is not None:
        return
    expected = [sess.sheets[k] for k in sess.order if k in sess.sheets and not sess.sheets[k].removed]
    lo_names = [s.name for s in lo.sheets]
    if lo_names != [s.name for s in expected]:
        report.errors.append(f"LibreOffice sees sheets {lo_names}, expected {[s.name for s in expected]}")
        return
    mismatches = []
    new_errors = []
    for out, got in zip(expected, lo.sheets, strict=True):
        if out.kind != "worksheet":
            continue
        for k, cell in out.cells.items():
            g = got.cells.get(k)
            if cell.formula is not None:
                # recalculated result: flag formulas that now evaluate to an error
                if g is not None and g.vtype == "error" and str(g.value) in ERROR_VALUES \
                        and not (cell.vtype == "error"):
                    new_errors.append(f"{out.name}!{cell.ref} = {g.value}")
                continue
            if not cell.has_content:
                continue
            if g is None or not _same_value(cell, g):
                mismatches.append(f"{out.name}!{cell.ref}: expected {cell.value!r}, LibreOffice reads "
                                  f"{g.value if g is not None else None!r}")
    if mismatches:
        report.errors.append(f"{len(mismatches)} value(s) differ when read by LibreOffice, e.g. "
                             + "; ".join(mismatches[:5]))
    else:
        report.checks.append("Every constant value matches the merge plan in LibreOffice")
    if new_errors:
        report.warnings.append(f"{len(new_errors)} formula(s) evaluate to an error after recalculation: "
                               + ", ".join(new_errors[:8]))
    else:
        report.checks.append("No formula evaluates to an error after recalculation")


def _same_value(a, b) -> bool:
    if a.vtype == "number" and b.vtype == "number":
        try:
            return abs(float(a.value) - float(b.value)) <= 1e-9 * max(1.0, abs(float(a.value)))
        except (TypeError, ValueError):
            return False
    if a.vtype == "bool" or b.vtype == "bool":
        return bool(a.value) == bool(b.value) and a.vtype == b.vtype
    return str(a.value) == str(b.value)
