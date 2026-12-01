"""Create example Git repositories that demonstrate BinaryGit.

    python examples/make_demo_repos.py [target-dir]

Creates (default target: ./demo-repos):

  clean-merge/      main and 'feature' edit different cells -> `git merge feature` succeeds automatically
  cell-conflicts/   both branches edit the same cells / formulas / formatting -> conflicts to resolve
  structure/        'feature' inserts rows + renames a sheet while main edits cells -> clean merge with shifting
  sheet-conflicts/  delete-vs-modify sheet, concurrent renames, conflicting named range
  macro-workbook/   .xlsm with a VBA project: cells merged, macros preserved byte-for-byte

Each repository has the BinaryGit drivers configured locally and is left
*before* the merge, so you can run `git merge feature` yourself and then
`binarygit serve --repo <dir>` to explore.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import openpyxl
from openpyxl.chart import BarChart, Reference
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Font, PatternFill
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation

ENV = {**os.environ, "GIT_AUTHOR_NAME": "Demo", "GIT_AUTHOR_EMAIL": "demo@example.invalid",
       "GIT_COMMITTER_NAME": "Demo", "GIT_COMMITTER_EMAIL": "demo@example.invalid"}


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, env=ENV, capture_output=True)


def budget(mod=None) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Budget"
    ws.append(["Item", "Jan", "Feb", "Mar", "Total"])
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="DDEBF7")
    items = ["Rent", "Salaries", "Travel", "Software", "Hardware", "Marketing", "Training", "Utilities"]
    for i, name in enumerate(items, start=2):
        ws.append([name, 1000 * i, 1100 * i, 1200 * i, f"=SUM(B{i}:D{i})"])
    n = len(items) + 1
    ws.append(["Total", f"=SUM(B2:B{n})", f"=SUM(C2:C{n})", f"=SUM(D2:D{n})", f"=SUM(E2:E{n})"])
    for c in ws[n + 1]:
        c.font = Font(bold=True)
    ws.conditional_formatting.add(f"E2:E{n}", CellIsRule(operator="greaterThan", formula=["20000"],
                                                         fill=PatternFill("solid", fgColor="FFC7CE")))
    dv = DataValidation(type="decimal", operator="greaterThanOrEqual", formula1="0")
    dv.add(f"B2:D{n}")
    ws.add_data_validation(dv)
    ch = BarChart()
    ch.title = "Quarterly budget"
    ch.add_data(Reference(ws, min_col=2, min_row=1, max_col=4, max_row=n), titles_from_data=True)
    ch.set_categories(Reference(ws, min_col=1, min_row=2, max_row=n))
    ws.add_chart(ch, "G2")
    wb.defined_names["GrandTotal"] = DefinedName("GrandTotal", attr_text=f"Budget!$E${n + 1}")
    s = wb.create_sheet("Summary")
    s["A1"] = "Grand total"
    s["B1"] = f"=Budget!E{n + 1}"
    s["A2"] = "Largest item"
    s["B2"] = f"=MAX(Budget!E2:E{n})"
    s.merge_cells("A4:B4")
    s["A4"] = "Prepared by Finance"
    a = wb.create_sheet("Assumptions")
    a["A1"] = "Inflation"
    a["B1"] = 0.03
    a["B1"].number_format = "0.0%"
    if mod:
        mod(wb)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def with_vba(data: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        parts = {n: zf.read(n) for n in zf.namelist()}
    ct = parts["[Content_Types].xml"].decode()
    ct = ct.replace("spreadsheetml.sheet.main+xml", "PLACEHOLDER")
    ct = ct.replace("application/vnd.openxmlformats-officedocument.PLACEHOLDER",
                    "application/vnd.ms-excel.sheet.macroEnabled.main+xml")
    ct = ct.replace("</Types>", '<Default Extension="bin" ContentType="application/vnd.ms-office.vbaProject"/></Types>')
    parts["[Content_Types].xml"] = ct.encode()
    rels = parts["xl/_rels/workbook.xml.rels"].decode().replace(
        "</Relationships>", '<Relationship Id="rIdVba" Type="http://schemas.microsoft.com/office/2006/relationships/vbaProject" '
                            'Target="vbaProject.bin"/></Relationships>')
    parts["xl/_rels/workbook.xml.rels"] = rels.encode()
    parts["xl/vbaProject.bin"] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"DEMO VBA PROJECT (never executed) " * 32
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for n, b in parts.items():
            zf.writestr(n, b)
    return out.getvalue()


def make_repo(root: Path, name: str, filename: str, base: bytes, ours: bytes, theirs: bytes, story: str) -> Path:
    repo = root / name
    if repo.exists():
        shutil.rmtree(repo)
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "commit.gpgsign", "false")
    subprocess.run([sys.executable, "-m", "binarygit", "install"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text(f"# {name}\n\n{story}\n\nTry:\n\n    git merge feature\n    binarygit conflicts -v\n"
                                    f"    binarygit serve --repo .\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "Configure BinaryGit")
    (repo / filename).write_bytes(base)
    git(repo, "add", filename)
    git(repo, "commit", "-q", "-m", f"Add {filename}")
    git(repo, "checkout", "-q", "-b", "feature")
    (repo / filename).write_bytes(theirs)
    git(repo, "commit", "-q", "-am", "Feature branch changes")
    git(repo, "checkout", "-q", "main")
    (repo / filename).write_bytes(ours)
    git(repo, "commit", "-q", "-am", "Main branch changes")
    return repo


def main(target: str = "demo-repos") -> None:
    root = Path(target).resolve()
    root.mkdir(parents=True, exist_ok=True)

    def set_(sheet, ref, val):
        return lambda wb: wb[sheet].__setitem__(ref, val)

    def many(*fns):
        return lambda wb: [f(wb) for f in fns]

    def bold(sheet, ref, color):
        return lambda wb: setattr(wb[sheet][ref], "font", Font(bold=True, color=color))

    make_repo(root, "clean-merge", "budget.xlsx", budget(),
              budget(many(set_("Budget", "B3", 2500), set_("Assumptions", "B2", "reviewed"))),
              budget(many(set_("Budget", "C5", 4800), bold("Budget", "A4", "FF0000FF"))),
              "main and feature change different cells; the merge driver combines them automatically.")
    make_repo(root, "cell-conflicts", "budget.xlsx", budget(),
              budget(many(set_("Budget", "B2", 2100), set_("Budget", "E3", "=B3+C3"), bold("Budget", "A2", "FFFF0000"),
                          set_("Budget", "C9", 99))),
              budget(many(set_("Budget", "B2", 1900), set_("Budget", "E3", "=SUM(B3:D3)*1.1"),
                          bold("Budget", "A2", "FF00AA00"), set_("Budget", "D9", 77))),
              "Both branches change B2 (value), E3 (formula) and A2 (formatting): three conflicts. C9/D9 merge cleanly.")

    def insert(wb):
        wb["Budget"].insert_rows(4, 2)
        wb["Budget"]["A4"] = "Consulting"
        wb["Budget"]["A5"] = "Legal"
        wb["Summary"].title = "Overview"
    make_repo(root, "structure", "budget.xlsx", budget(),
              budget(many(set_("Budget", "B7", 7777), set_("Assumptions", "A3", "=Summary!B1/12"))),
              budget(insert),
              "feature inserts two rows and renames 'Summary'; main edits B7 and adds a formula referencing Summary. "
              "The merge moves main's edit to B9 and rewrites the formula to =Overview!B1/12. "
              "(Note: these demo files are generated with openpyxl, which - unlike Excel - does not adjust "
              "formula references when inserting rows, so the feature branch's own totals still point at the "
              "pre-insert ranges.)")

    def drop_assumptions(wb):
        del wb["Assumptions"]
        wb["Summary"].title = "Totals"
        wb.defined_names["GrandTotal"].attr_text = "Budget!$E$2"

    def edit_assumptions(wb):
        wb["Assumptions"]["B1"] = 0.05
        wb["Summary"].title = "Overview"
        wb.defined_names["GrandTotal"].attr_text = "Budget!$E$3"
    make_repo(root, "sheet-conflicts", "budget.xlsx", budget(), budget(edit_assumptions), budget(drop_assumptions),
              "feature deletes 'Assumptions' (main modified it), both renamed 'Summary' differently and both changed "
              "the GrandTotal named range.")
    make_repo(root, "macro-workbook", "tool.xlsm", with_vba(budget()),
              with_vba(budget(set_("Budget", "B2", 3000))), with_vba(budget(set_("Budget", "D2", 3600))),
              "A macro-enabled workbook. Cells merge automatically; vbaProject.bin is preserved byte-for-byte and never executed.")
    print(f"Demo repositories created in {root}")
    for d in sorted(root.iterdir()):
        print(f"  {d.name}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "demo-repos")
