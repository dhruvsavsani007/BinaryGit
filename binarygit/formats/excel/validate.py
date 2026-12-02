"""Validation of a merged workbook before it may be written to the repository."""

from __future__ import annotations

import io
import posixpath
import warnings

from binarygit.core.errors import BinaryGitError
from binarygit.core.model import ValidationReport
from binarygit.core.opc import CT_PART, Package, parse_content_types, parse_rels, part_ext
from binarygit.core.xmlutil import parse_xml


def _input_parts(sess) -> dict[str, set[bytes]]:
    """Parts of ours / theirs: an output part identical to one of them was
    not produced by the merge (its XML was already read with the inputs)."""
    out: dict[str, set[bytes]] = {}
    for wb in (getattr(sess, "o", None), getattr(sess, "t", None)):
        pkg = getattr(wb, "package", None)
        if pkg is None:
            continue
        for n, blob in pkg.parts.items():
            out.setdefault(n, set()).add(blob)
    return out


def validate_package(data: bytes, report: ValidationReport,
                     skip: dict[str, set[bytes]] | None = None) -> Package | None:
    try:
        pkg = Package.from_bytes(data, "merged output")
    except BinaryGitError as exc:
        report.errors.append(f"Output is not a valid package: {exc}")
        return None
    report.checks.append("ZIP container readable, no unsafe entries")
    bad = 0
    for name, blob in pkg.parts.items():
        if skip and blob in skip.get(name, ()):
            continue          # byte-identical to the same part of ours or theirs
        if name.endswith((".xml", ".rels")):
            try:
                parse_xml(blob, name)
            except BinaryGitError as exc:
                bad += 1
                report.errors.append(str(exc))
    if not bad:
        report.checks.append("All XML parts are well-formed")
    defaults, overrides = parse_content_types(pkg.parts[CT_PART])
    for name in pkg.parts:
        if name == CT_PART:
            continue
        ext = part_ext(name)
        if "/" + name.lower() not in overrides and ext not in defaults:
            report.errors.append(f"Part {name} has no content type")
    for pn in overrides:
        if not pkg.has(pn.lstrip("/")):
            report.errors.append(f"Content type override for missing part {pn}")
    report.checks.append("Content types cover every part")
    for name, blob in pkg.parts.items():
        if not name.endswith(".rels"):
            continue
        src = "" if name == "_rels/.rels" else posixpath.join(posixpath.dirname(posixpath.dirname(name)),
                                                               posixpath.basename(name)[:-5])
        for r in parse_rels(blob, name):
            if r.mode == "External":
                continue
            try:
                tgt = Package.resolve(src, r.target)
            except BinaryGitError as exc:
                report.errors.append(str(exc))
                continue
            if not pkg.has(tgt):
                report.errors.append(f"Relationship {r.id} in {name} points to missing part {tgt}")
    report.checks.append("All internal relationships resolve")
    return pkg


# from this size on, the independent openpyxl read runs in a second process
# while BinaryGit does its own checks
PARALLEL_READ_BYTES = 2_000_000


def openpyxl_read(data: bytes, sheets: set[str] | None = None) -> int:
    """Open the workbook with openpyxl and read every cell of ``sheets``
    (None: all sheets).  Returns the number of sheets; raises on failure."""
    import openpyxl
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        # read-only mode streams every cell without building object models
        # for pivot caches etc. (30x faster on large files)
        owb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, keep_links=True)
        try:
            for ws in owb.worksheets:
                if sheets is not None and ws.title not in sheets:
                    continue
                for _row in ws.iter_rows(values_only=True):
                    pass
            return len(owb.sheetnames)
        finally:
            owb.close()


def openpyxl_check_main(args: list[str]) -> int:
    """Hidden ``_openpyxl-check`` subcommand: workbook on stdin, sheet names
    (JSON list or null) as argument; prints {"sheets": n} or {"error": msg}."""
    import json
    import sys
    names = json.loads(args[0]) if args else None
    try:
        n = openpyxl_read(sys.stdin.buffer.read(), set(names) if names is not None else None)
        sys.stdout.write(json.dumps({"sheets": n}))
    except ImportError:
        sys.stdout.write(json.dumps({"missing": True}))
    except Exception as exc:  # noqa: BLE001
        sys.stdout.write(json.dumps({"error": str(exc)}))
    return 0


def _start_openpyxl_check(data: bytes, sheets: set[str] | None):
    import json
    import subprocess
    import sys
    import threading
    cmd = ([sys.executable, "_openpyxl-check"] if getattr(sys, "frozen", False)
           else [sys.executable, "-m", "binarygit", "_openpyxl-check"])
    try:
        p = subprocess.Popen(cmd + [json.dumps(sorted(sheets) if sheets is not None else None)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return None

    def feed():
        try:
            p.stdin.write(data)
            p.stdin.close()
        except OSError:
            pass
    threading.Thread(target=feed, daemon=True).start()
    return p


def _finish_openpyxl_check(p, data: bytes, sheets: set[str] | None, report: ValidationReport) -> None:
    import json
    res = None
    if p is not None:
        try:
            out, _ = p.communicate(timeout=600)
            res = json.loads(out or b"null")
        except Exception:  # noqa: BLE001 - fall back to reading in this process
            p.kill()
            res = None
    if not isinstance(res, dict):
        try:
            res = {"sheets": openpyxl_read(data, sheets)}
        except ImportError:
            res = {"missing": True}
        except Exception as exc:  # noqa: BLE001
            res = {"error": str(exc)}
    if res.get("missing"):
        report.warnings.append("openpyxl not installed: independent read check skipped")
    elif "error" in res:
        report.errors.append(f"openpyxl failed to open the merged workbook: {res['error']}")
    else:
        what = "every sheet" if sheets is None else f"{len(sheets)} changed sheet(s)"
        report.checks.append(f"Read by openpyxl (independent reader, {res['sheets']} sheets; {what} read completely)")


def validate_output(data: bytes, sess) -> ValidationReport:
    from binarygit.formats.excel.parser import load_workbook
    report = ValidationReport(ok=False)
    # sheets written back byte for byte from ours need no second reading
    check_sheets = None
    if sess is not None and getattr(sess, "whole_file_choice", None) is None and getattr(sess, "sheets", None):
        check_sheets = {o.name for o in sess.sheets.values() if not o.removed and not o.untouched}
    reader = _start_openpyxl_check(data, check_sheets) if len(data) >= PARALLEL_READ_BYTES else None
    pkg = validate_package(data, report, skip=_input_parts(sess))
    if pkg is None:
        if reader is not None:
            reader.kill()
        return report
    try:
        wb = load_workbook(data, "merged")
        report.checks.append("Workbook re-parsed by BinaryGit")
    except BinaryGitError as exc:
        report.errors.append(f"Merged workbook cannot be parsed: {exc}")
        return report

    if sess is not None and sess.whole_file_choice is None:
        expected = [sess.sheets[k] for k in sess.order if k in sess.sheets and not sess.sheets[k].removed]
        names = [s.name for s in wb.sheets]
        if names != [s.name for s in expected]:
            report.errors.append(f"Sheet list mismatch: expected {[s.name for s in expected]}, got {names}")
        else:
            report.checks.append(f"Sheet list matches the merge plan ({len(names)} sheets)")
            mism = 0
            for out, got in zip(expected, wb.sheets, strict=True):
                if out.kind != "worksheet":
                    continue
                if out.ours_sheet is not None and got.raw == out.ours_sheet.raw and out.template is out.ours_sheet \
                        and out.untouched:
                    continue      # untouched and byte-identical to ours' sheet: nothing to compare
                for k, cell in out.cells.items():
                    g = got.cells.get(k)
                    want_f = sess.to_output(cell.formula, (cell.origin or "o"), out.key) \
                        if cell.formula is not None else None
                    if cell.has_content:
                        if g is None:
                            mism += 1
                        elif want_f is not None:
                            if (g.formula or "").strip() != want_f.strip():
                                mism += 1
                        elif g.content_key() != cell.content_key():
                            mism += 1
                    if mism and mism <= 5 and (g is None or g.content_key() != cell.content_key()) and cell.has_content \
                            and want_f is None:
                        report.errors.append(f"{out.name}!{cell.ref}: expected {cell.display()!r}, "
                                             f"found {g.display() if g else None!r}")
                for k, g in got.cells.items():
                    if g.has_content and k not in out.cells:
                        mism += 1
                if out.merged != got.merged:
                    report.errors.append(f"{out.name}: merged ranges differ from the merge plan")
            if mism:
                report.errors.append(f"{mism} cell(s) differ from the merge plan")
            else:
                report.checks.append("Every cell value/formula matches the merge plan")
        # feature preservation
        for feat in sorted(set(sess.o.features) | set(sess.t.features)):
            have = wb.features.get(feat, 0)
            o_n, t_n = sess.o.features.get(feat, 0), sess.t.features.get(feat, 0)
            if have == 0 and (o_n or t_n):
                b_n = sess.b.features.get(feat, 0)
                if not (b_n and (o_n == 0 or t_n == 0)):   # not an intended deletion
                    report.errors.append(f"Feature '{feat}' present in ours/theirs is missing in the output")
            elif have < min(o_n, t_n):
                report.warnings.append(f"Fewer '{feat}' parts in output ({have}) than in ours ({o_n}) / theirs ({t_n})")
        report.checks.append("Workbook features preserved: " +
                             ", ".join(f"{k}={v}" for k, v in sorted(wb.features.items())) if wb.features else
                             "Workbook features preserved (none present)")

    # independent check with openpyxl (started above for large files)
    _finish_openpyxl_check(reader, data, check_sheets, report)

    # independent check with a real spreadsheet application (LibreOffice)
    opts = getattr(sess, "opts", None) or {}
    mode = opts.get("libreoffice", "off")            # off | auto | required
    if mode != "off" and not report.errors:
        from binarygit.formats.excel.external import find_soffice, libreoffice_check
        soffice = find_soffice(opts.get("libreoffice_path") or None)
        if soffice:
            libreoffice_check(data, sess, soffice, report, wb.fmt if wb.fmt in ("xlsx", "xlsm") else "xlsx")
        elif mode == "required":
            report.errors.append("LibreOffice check is required but LibreOffice was not found "
                                 "(set libreoffice_path in Settings)")
        else:
            report.warnings.append("LibreOffice not found: application-level check skipped")
    report.ok = not report.errors
    return report
