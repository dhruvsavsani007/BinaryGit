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


def convert_with_libreoffice(data: bytes, soffice: str, suffix: str = ".xlsx", timeout: int = 180,
                             target: str = "xlsx") -> bytes:
    """Open ``data`` in LibreOffice and convert it to ``target`` (default: a
    round-trip to .xlsx); returns the converted file."""
    # LibreOffice (soffice.bin) may still hold files in its profile for a moment after
    # exiting; on Windows that makes deleting the folder fail, which must not turn a
    # successful conversion into an error.
    with tempfile.TemporaryDirectory(prefix="binarygit-lo-", ignore_cleanup_errors=True) as tmp:
        tmpdir = Path(tmp)
        src = tmpdir / f"merged{suffix}"
        src.write_bytes(data)
        out_dir = tmpdir / "out"
        profile = (tmpdir / "profile").as_uri()
        cmd = [soffice, f"-env:UserInstallation={profile}", "--headless", "--norestore", "--nologo",
               "--nolockcheck", "--convert-to", target, "--outdir", str(out_dir), str(src)]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"LibreOffice did not finish within {timeout}s") from exc
        out = out_dir / f"merged.{target.split(':', 1)[0]}"
        if not out.exists():
            raise RuntimeError("LibreOffice could not open the file: " +
                               (res.stderr.strip() or res.stdout.strip() or f"exit code {res.returncode}"))
        return out.read_bytes()


def libreoffice_check(data: bytes, sess, soffice: str, report, fmt: str = "xlsx") -> None:
    """Append LibreOffice findings to ``report`` (a ValidationReport)."""
    from binarygit.formats.excel.parser import load_workbook
    from binarygit.formats.excel.refs import parse_range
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
    text_diffs = []
    new_errors = []
    pivots = pivot_ranges(data)
    skipped = 0
    newer_fx = 0
    for out, got in zip(expected, lo.sheets, strict=True):
        if out.kind != "worksheet":
            continue
        boxes = pivots.get(out.name, [])
        # the other cells of an array formula / data table hold cached results, not constants
        arrays = [parse_range(c.fattrs["ref"]) for c in out.cells.values()
                  if c.fkind in ("array", "dataTable") and c.fattrs.get("ref")]
        for k, cell in out.cells.items():
            if any(r1 <= k[0] <= r2 and c1 <= k[1] <= c2 for r1, c1, r2, c2 in boxes):
                skipped += 1      # LibreOffice rebuilds pivot tables from their source data
                continue
            if cell.formula is None and any(r1 <= k[0] <= r2 and c1 <= k[1] <= c2 for r1, c1, r2, c2 in arrays):
                continue          # recalculated with the array formula
            g = got.cells.get(k)
            if cell.formula is not None:
                if "_xlfn." in cell.formula:
                    # newer Excel functions (UNIQUE, FILTER, XLOOKUP ...) that LibreOffice may not know
                    newer_fx += 1
                    continue
                # recalculated result: flag formulas that now evaluate to an error
                if g is not None and g.vtype == "error" and str(g.value) in ERROR_VALUES \
                        and not (cell.vtype == "error"):
                    new_errors.append(f"{out.name}!{cell.ref} = {g.value}")
                continue
            if not cell.has_content:
                continue
            if g is None or not _same_value(cell, g):
                msg = (f"{out.name}!{cell.ref}: expected {_short(cell.value)!r}, LibreOffice reads "
                       f"{_short(g.value) if g is not None else None!r}")
                if g is not None and cell.vtype == "string" and g.vtype == "string":
                    text_diffs.append(msg)      # LibreOffice normalises some text on read
                else:
                    mismatches.append(msg)
    if text_diffs:
        report.warnings.append(f"{len(text_diffs)} text value(s) read differently by LibreOffice (it does not decode "
                               f"some Excel escapes and alters very long strings); e.g. " + "; ".join(text_diffs[:3]))
    if newer_fx:
        report.checks.append(f"{newer_fx} formula(s) using newer Excel-only functions not recalculation-checked")
    if skipped:
        report.checks.append(f"{skipped} cell(s) inside pivot tables not compared (LibreOffice regenerates pivot output)")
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


def pivot_ranges(data: bytes) -> dict[str, list[tuple[int, int, int, int]]]:
    """Output ranges of pivot tables per sheet name (from pivotTable parts)."""
    from binarygit.core.opc import Package
    from binarygit.core.xmlutil import local, parse_xml
    from binarygit.formats.excel.parser import load_workbook
    from binarygit.formats.excel.refs import parse_range
    out: dict[str, list] = {}
    try:
        pkg = Package.from_bytes(data)
        wb = load_workbook(data, "pivot scan")
    except Exception:  # noqa: BLE001
        return out
    for s in wb.sheets:
        if not s.part:
            continue
        for r in pkg.rels(s.part):
            if r.short_type != "pivotTable":
                continue
            blob = pkg.get(Package.resolve(s.part, r.target))
            if not blob:
                continue
            for el in parse_xml(blob, "pivotTable"):
                if local(el.tag) == "location" and el.get("ref"):
                    try:
                        r1, c1, r2, c2 = parse_range(el.get("ref"))
                    except ValueError:
                        continue
                    # include the page-field area above the table
                    out.setdefault(s.name, []).append((max(1, r1 - 3), c1, r2, c2))
    return out


CR, LF = chr(13), chr(10)
CRLF = CR + LF


def _short(v, n: int = 60):
    return v[:n] + "..." if isinstance(v, str) and len(v) > n else v


def _norm_text(s: str) -> str:
    from binarygit.core.xmlutil import decode_ooxml_text
    return decode_ooxml_text(str(s)).replace(CRLF, LF).replace(CR, LF)


def _same_value(a, b) -> bool:
    if a.vtype == "number" and b.vtype == "number":
        try:
            return abs(float(a.value) - float(b.value)) <= 1e-9 * max(1.0, abs(float(a.value)))
        except (TypeError, ValueError):
            return False
    if a.vtype == "bool" or b.vtype == "bool":
        # LibreOffice saves booleans as the numbers 1 / 0 with a boolean format
        try:
            return bool(a.value) == bool(b.value) and {a.vtype, b.vtype} <= {"bool", "number"}                 and float(a.value) in (0.0, 1.0) and float(b.value) in (0.0, 1.0)
        except (TypeError, ValueError):
            return False
    if a.vtype == "string" and b.vtype == "string":
        return _norm_text(a.value) == _norm_text(b.value)
    return str(a.value) == str(b.value)
