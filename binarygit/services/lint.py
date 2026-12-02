"""File checks for pre-commit hooks and CI ("binarygit lint").

Excel rules are below; Word, PowerPoint, SQLite, JSON, XML and CSV rules are
in lintformats.py.  ``lint --staged`` (the pre-commit hook) always checks
Excel, Word, PowerPoint and SQLite files, and JSON / XML / CSV files only
where .gitattributes assigns them to BinaryGit (``binarygit install
--formats json,xml``), so a repository's other text files are left alone.

Excel rules
-----------
broken-reference   (error)    formula or named range contains #REF! (e.g. after deleting rows/sheets)
error-value        (error)    cell value is #DIV/0!, #NAME?, #VALUE!, #REF!, #NUM!, #NULL!
                   (warning)  #N/A (often used deliberately)
external-link      (warning)  the workbook links to another workbook; "not found" if the
                              linked file is a relative path missing from the repository
hardcoded-value    (warning)  a typed number where its row/column neighbours share one formula
                              (e.g. a total that was overwritten by hand)
formula-replaced   (warning)  compared with the previous version: a formula became a plain value
"""

from __future__ import annotations

import json
import posixpath
from dataclasses import asdict, dataclass
from pathlib import Path

from binarygit.core.errors import BinaryGitError
from binarygit.core.opc import Package
from binarygit.formats.excel import formula as fx
from binarygit.formats.excel.model import Workbook
from binarygit.formats.excel.parser import load_workbook
from binarygit.formats.excel.plugin import EXCEL_EXTS
from binarygit.formats.excel.refs import ref as a1

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"   # git's empty tree (repository without commits)
ERROR_VALUES = {"#DIV/0!", "#NAME?", "#VALUE!", "#REF!", "#NUM!", "#NULL!"}
EXCEL_RULES = ("broken-reference", "error-value", "external-link", "hardcoded-value", "formula-replaced")
OPT_IN = {"json", "yaml", "toml", "xml", "csv"}   # text formats: checked by --staged only when attributed to BinaryGit
LINTED = {"excel", "word", "powerpoint", "sqlite"} | OPT_IN


RULES = EXCEL_RULES + ("tracked-changes", "review-comments", "broken-link", "integrity", "foreign-key",
                       "wal-not-checkpointed", "invalid", "duplicate-key", "conflict-marker", "ragged-rows")


@dataclass
class Finding:
    rule: str
    severity: str        # error | warning
    path: str
    message: str
    sheet: str | None = None
    ref: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    def line(self) -> str:
        loc = f"{self.sheet}!{self.ref}" if self.sheet and self.ref else (self.sheet or "")
        return f"{self.path}:{loc + ':' if loc else ''} {self.severity}: {self.message} [{self.rule}]"


def lint_workbook(data: bytes, path: str, previous: bytes | None = None, repo_root: Path | None = None,
                  rules: set[str] | None = None) -> list[Finding]:
    rules = set(rules or RULES)
    try:
        wb = load_workbook(data, path)
    except BinaryGitError as exc:
        return [Finding("unreadable", "error", path, f"cannot read workbook: {exc}")]
    out: list[Finding] = []
    if "broken-reference" in rules:
        out += _broken_refs(wb, path)
    if "error-value" in rules:
        out += _error_values(wb, path)
    if "external-link" in rules:
        out += _external_links(wb, path, repo_root)
    if "hardcoded-value" in rules:
        out += _hardcoded(wb, path)
    if "formula-replaced" in rules and previous is not None:
        out += _formula_replaced(previous, data, path)
    return _collapse(out)


COLLAPSE_AT = 10


def _collapse(findings: list[Finding]) -> list[Finding]:
    """Many identical findings on one sheet (e.g. a column of #NUM!) become one
    finding listing the first few cells, so the output stays readable."""
    groups: dict[tuple, list[Finding]] = {}
    for f in findings:
        what = f.message.split(" evaluates to ")[-1] if f.rule == "error-value" else f.message
        key = (f.rule, f.severity, f.sheet, what if f.rule == "error-value" else f.rule)
        groups.setdefault(key, []).append(f)
    out = []
    for (rule, sev, sheet, what), items in groups.items():
        if len(items) < COLLAPSE_AT or not items[0].ref:
            out += items
            continue
        refs = ", ".join(f.ref for f in items[:6])
        detail = what.replace("cell contains ", "") if rule == "error-value" else rule
        out.append(Finding(rule, sev, items[0].path, f"{len(items)} cells: {detail} (e.g. {refs}, ...)", sheet,
                           items[0].ref))
    return out


def _broken_refs(wb: Workbook, path: str) -> list[Finding]:
    out = []
    for s in wb.sheets:
        for cell in s.cells.values():
            if cell.formula and "#REF!" in cell.formula:
                out.append(Finding("broken-reference", "error", path, f"formula ={cell.formula} contains #REF!",
                                   s.name, cell.ref))
    for d in wb.names.values():
        if "#REF!" in (d.value or "") and not d.name.lower().startswith("_xlnm."):
            out.append(Finding("broken-reference", "error", path, f"named range '{d.name}' refers to {d.value}",
                               d.scope))
    return out


def _error_values(wb: Workbook, path: str) -> list[Finding]:
    out = []
    for s in wb.sheets:
        for cell in s.cells.values():
            if cell.vtype != "error":
                continue
            v = str(cell.value)
            sev = "warning" if v == "#N/A" else "error"
            what = f"formula ={cell.formula} evaluates to {v}" if cell.formula else f"cell contains {v}"
            out.append(Finding("error-value", sev, path, what, s.name, cell.ref))
    return out


def _external_links(wb: Workbook, path: str, repo_root: Path | None) -> list[Finding]:
    out = []
    pkg = wb.package
    for r in wb.wb_rels:
        if r.short_type != "externalLink":
            continue
        part = Package.resolve(wb.workbook_part, r.target)
        for lr in pkg.rels(part):
            if not lr.type.endswith("/externalLinkPath") and "externalLinkPath" not in lr.type:
                continue
            target = lr.target
            msg = f"links to external workbook '{target}'"
            if repo_root is not None and not target.lower().startswith(("http://", "https://", "file:", "\\\\")) \
                    and ":" not in target:
                here = posixpath.dirname(path)
                cand = (repo_root / here / target.replace("\\", "/")).resolve()
                if not cand.exists():
                    msg += " (file not found in the repository)"
            out.append(Finding("external-link", "warning", path, msg))
    return out


def _hardcoded(wb: Workbook, path: str) -> list[Finding]:
    """A number between/next to cells that share one formula pattern, in the
    same row or column, is probably a formula overwritten by a typed value."""
    out = []
    for s in wb.sheets:
        r1c1 = {k: fx.to_r1c1(c.formula, k[0], k[1]) for k, c in s.cells.items()
                if c.formula is not None and c.fkind != "array"}
        if not r1c1:
            continue
        seen: set[tuple[int, int]] = set()
        for (r, c), cell in s.cells.items():
            if cell.formula is not None or cell.vtype != "number":
                continue
            for dr, dc in ((0, 1), (1, 0)):
                before = [r1c1.get((r - dr * i, c - dc * i)) for i in (1, 2)]
                after = [r1c1.get((r + dr * i, c + dc * i)) for i in (1, 2)]
                pattern = None
                if before[0] and before[0] == after[0]:
                    pattern = before[0]                       # sandwiched: f  value  f
                elif before[0] and before[0] == before[1]:
                    pattern = before[0] if after[0] is None and (r + dr, c + dc) not in s.cells else None
                elif after[0] and after[0] == after[1]:
                    pattern = after[0] if before[0] is None and (r - dr, c - dc) not in s.cells else None
                if pattern and (r, c) not in seen:
                    seen.add((r, c))
                    neighbour = "row" if dr == 0 else "column"
                    example = s.cells.get((r - dr, c - dc)) or s.cells.get((r + dr, c + dc))
                    out.append(Finding("hardcoded-value", "warning", path,
                                       f"value {cell.value!r} where neighbouring cells in the {neighbour} use the "
                                       f"formula ={example.formula if example else '?'} (overwritten formula?)",
                                       s.name, a1(r, c)))
    return out


def _formula_replaced(previous: bytes, data: bytes, path: str) -> list[Finding]:
    from binarygit.formats.excel.plugin import ExcelPlugin
    try:
        fd = ExcelPlugin().diff(previous, data, path, options={"ignore_formatting": True})
    except BinaryGitError:
        return []
    return [Finding("formula-replaced", "warning", path,
                    f"formula {c.old} was replaced by the value {c.new!r}", c.sheet, c.ref)
            for c in fd.changes if c.kind == "formula_to_value"]


# ---------------------------------------------------------------------------
# entry points
# ---------------------------------------------------------------------------

def is_workbook(path: str) -> bool:
    return path.lower().endswith(EXCEL_EXTS)


def kind_of(path: str, data: bytes | None = None) -> str | None:
    """The checker for a file (plugin name), None when it is not checked."""
    from binarygit.core.registry import find_plugin
    name = find_plugin(path, data).name
    return name if name in LINTED else None


def lint_data(data: bytes, path: str, previous: bytes | None = None, repo_root: Path | None = None,
              rules: set[str] | None = None) -> list[Finding]:
    """Run the checks that apply to the file's format."""
    rules = set(rules or RULES)
    kind = kind_of(path, data)
    if kind is None:
        return []
    if kind == "excel":
        return lint_workbook(data, path, previous, repo_root, rules)
    from binarygit.services.lintformats import lint_other
    return lint_other(kind, data, path, repo_root, rules)


def lint_files(paths: list[str], rules: set[str] | None = None, root: Path | None = None) -> list[Finding]:
    out = []
    for p in paths:
        data = Path(p).read_bytes()
        rel = p.replace("\\", "/")
        if root is not None:
            try:
                rel = Path(p).resolve().relative_to(Path(root).resolve()).as_posix()
            except ValueError:
                pass
        out += lint_data(data, rel, None, root, rules)
    return out


def lint_staged(repo, rules: set[str] | None = None) -> list[Finding]:
    """Check the staged (index) version of every added/modified workbook,
    comparing with HEAD for the formula-replaced rule."""
    from binarygit.git.repo import INDEX
    out = []
    base = "HEAD" if repo.head() else None
    changed = repo.changed_files(base or EMPTY_TREE, INDEX)
    for cf in changed:
        if cf.status not in ("A", "M", "R", "C"):
            continue
        kind = kind_of(cf.path)
        if kind is None or (kind in OPT_IN and repo.attributes(cf.path).get("merge") != "binarygit"):
            continue
        data = repo.read(INDEX, cf.path)
        if data is None:
            continue
        prev = repo.read(base, cf.old_path or cf.path) if base else None
        out += lint_data(data, cf.path, prev, repo.root, rules)
    return out


def report(findings: list[Finding], fmt: str = "text") -> str:
    if fmt == "json":
        return json.dumps([f.to_dict() for f in findings], indent=2)
    if not findings:
        return "binarygit lint: no problems found"
    errors = sum(f.severity == "error" for f in findings)
    lines = [f.line() for f in findings]
    lines.append(f"binarygit lint: {errors} error(s), {len(findings) - errors} warning(s)")
    return "\n".join(lines)


HOOK = """#!/bin/sh
# binarygit pre-commit hook: check staged workbooks, documents and databases (errors block the commit).
# Bypass once with: git commit --no-verify
exec {cmd} lint --staged
"""


def install_hook(repo, command: str, force: bool = False) -> str:
    hook = repo.git_dir / "hooks" / "pre-commit"
    if hook.exists() and "binarygit" not in hook.read_text(errors="replace") and not force:
        raise BinaryGitError(f"{hook} already exists and is not a binarygit hook; add "
                             f"'{command} lint --staged' to it yourself, or use --force to replace it")
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(HOOK.format(cmd=command), encoding="utf-8", newline="\n")
    try:
        hook.chmod(0o755)
    except OSError:
        pass
    return str(hook)
