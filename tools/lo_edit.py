"""Edit spreadsheets with LibreOffice itself (for the .ods regression harness).

Runs under LibreOffice's own Python (it needs the ``uno`` module), so it is
kept compatible with old Python 3 versions (no f-strings):

    "C:/Program Files/LibreOffice/program/python.exe" tools/lo_edit.py JOBS.json

JOBS.json: {"soffice": "...soffice.exe", "jobs": [{"in": path, "out": path,
"ops": [[op, ...], ...]}, ...]}.  Operations (indices are 0-based):

    ["insert_rows", sheet, row, count]      ["delete_rows", sheet, row, count]
    ["insert_cols", sheet, col, count]      ["delete_cols", sheet, col, count]
    ["set", sheet, col, row, value]         value: number, text, or "=formula"

LibreOffice updates every formula that refers to moved cells, exactly as when
a person inserts rows in the program.  The result is saved as .ods.
"""

import json
import os
import subprocess
import sys
import tempfile
import time

import uno
from com.sun.star.beans import PropertyValue


def prop(name, value):
    p = PropertyValue()
    p.Name = name
    p.Value = value
    return p


def url(path):
    return uno.systemPathToFileUrl(os.path.abspath(path))


def connect(soffice, profile):
    pipe = "bgedit{}".format(os.getpid())
    proc = subprocess.Popen([soffice, "--headless", "--invisible", "--norestore", "--nologo",
                             "-env:UserInstallation=" + url(profile),
                             "--accept=pipe,name={};urp;".format(pipe)])
    local = uno.getComponentContext()
    resolver = local.ServiceManager.createInstanceWithContext("com.sun.star.bridge.UnoUrlResolver", local)
    for _ in range(120):
        try:
            ctx = resolver.resolve("uno:pipe,name={};urp;StarOffice.ComponentContext".format(pipe))
            return proc, ctx.ServiceManager.createInstanceWithContext("com.sun.star.frame.Desktop", ctx)
        except Exception:  # noqa: BLE001 - not listening yet
            time.sleep(0.5)
    proc.kill()
    raise RuntimeError("LibreOffice did not start")


def apply(doc, op):
    kind = op[0]
    sheet = doc.Sheets.getByIndex(op[1])
    if kind == "insert_rows":
        sheet.Rows.insertByIndex(op[2], op[3])
    elif kind == "delete_rows":
        sheet.Rows.removeByIndex(op[2], op[3])
    elif kind == "insert_cols":
        sheet.Columns.insertByIndex(op[2], op[3])
    elif kind == "delete_cols":
        sheet.Columns.removeByIndex(op[2], op[3])
    elif kind == "set":
        cell = sheet.getCellByPosition(op[2], op[3])
        v = op[4]
        if isinstance(v, (int, float)):
            cell.setValue(v)
        elif isinstance(v, str) and v.startswith("="):
            cell.setFormula(v)
        else:
            cell.setString(v)
    else:
        raise ValueError("unknown operation " + kind)


def main():
    spec = json.load(open(sys.argv[1], encoding="utf-8"))
    profile = tempfile.mkdtemp(prefix="bg-lo-")
    proc, desktop = connect(spec["soffice"], profile)
    failed = 0
    try:
        for job in spec["jobs"]:
            try:
                doc = desktop.loadComponentFromURL(url(job["in"]), "_blank", 0, (prop("Hidden", True),))
                for op in job["ops"]:
                    apply(doc, op)
                doc.calculateAll()
                doc.storeToURL(url(job["out"]), (prop("FilterName", "calc8"),))
                doc.close(True)
                print("ok", job["out"])
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print("FAIL", job["in"], exc)
            sys.stdout.flush()
    finally:
        try:
            desktop.terminate()
        except Exception:  # noqa: BLE001 - the bridge drops when LibreOffice exits
            pass
        try:
            proc.wait(30)
        except Exception:  # noqa: BLE001
            proc.kill()
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
