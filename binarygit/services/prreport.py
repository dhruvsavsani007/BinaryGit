"""Markdown report of changes to workbooks, documents, presentations,
databases and data files between two revisions, for pull request comments
("binarygit pr-report")."""

from __future__ import annotations

from binarygit.core.errors import BinaryGitError
from binarygit.core.model import CATEGORIES
from binarygit.core.registry import find_plugin
from binarygit.git.repo import GitRepo

MAX_CHARS = 60_000          # GitHub comments are limited to 65,536 characters
MARKER = "<!-- binarygit-pr-report -->"   # lets a CI job update its previous comment
# (file-level heading, location column headings) per format
LABELS = {
    "excel": ("Workbook", "Sheet", "Cell"), "xls": ("Workbook", "Sheet", "Cell"), "xlsb": ("Workbook", "Sheet", "Cell"),
    "csv": ("File", "Table", "Cell"), "word": ("Document", "Section", "Paragraph"),
    "powerpoint": ("Presentation", "Slide", "Shape"), "sqlite": ("Database", "Table", "Row"),
    "parquet": ("File", "Table", "Row"), "json": ("File", "", "Path"), "yaml": ("File", "", "Path"),
    "toml": ("File", "", "Path"), "xml": ("File", "", "Element"), "odf": ("Document", "Section", "Location"),
}


def _cell(v) -> str:
    if v is None:
        return ""
    s = str(v).replace("|", "\\|").replace("\r", " ").replace("\n", " ")
    return (s[:80] + "…") if len(s) > 80 else s


def pr_report(repo: GitRepo, base: str, head: str, max_rows: int = 50, lint: bool = True) -> str:
    base_sha = repo.text("merge-base", base, head, check=False).strip() or repo.resolve_rev(base)
    from binarygit.services.lint import OPT_IN

    def wanted(path: str) -> bool:
        name = find_plugin(path).name
        if name == "opaque":
            return False
        # text formats (JSON, XML, CSV) only where the repository assigns them to BinaryGit
        attrs = repo.attributes(path) if name in OPT_IN else {}
        return name not in OPT_IN or "binarygit" in (attrs.get("merge"), attrs.get("diff"))
    files = [cf for cf in repo.changed_files(base_sha, head) if wanted(cf.path)]
    lines = [MARKER, f"## BinaryGit: changes `{base}` → `{head}`", ""]
    if not files:
        lines.append("No workbook, document, presentation, database or other supported file changed.")
        return "\n".join(lines) + "\n"
    header = "| File | Status | " + " | ".join(c.capitalize() for c in CATEGORIES) + " | Total |"
    lines += [header, "|" + "---|" * (len(CATEGORIES) + 3)]
    sections: list[str] = []
    for cf in files:
        status = {"A": "added", "D": "deleted", "M": "modified", "R": "renamed", "C": "copied"}.get(cf.status, cf.status)
        name = f"{cf.old_path} → {cf.path}" if cf.old_path else cf.path
        old = repo.read(base_sha, cf.old_path or cf.path) if cf.status != "A" else None
        new = repo.read(head, cf.path) if cf.status != "D" else None
        try:
            plugin = find_plugin(cf.path, new or old)
            fd = plugin.diff(old, new, cf.path, "base", "head", {"ignore_calculated": True})
        except BinaryGitError as exc:
            lines.append(f"| `{name}` | {status} | " + " | ".join("" for _ in CATEGORIES) + " | ⚠️ |")
            sections.append(f"### `{name}`\n\n⚠️ Could not be analysed: {exc}\n")
            continue
        summary = fd.summary()
        counts = [str(summary["by_category"].get(c, 0) or "") for c in CATEGORIES]
        lines.append(f"| `{name}` | {status} | " + " | ".join(counts) + f" | **{summary['total']}** |")
        sec = [f"### `{name}`", ""]
        file_label, group_label, loc_label = LABELS.get(plugin.name, ("File", "Part", "Location"))
        wb_level = [c for c in fd.changes if c.scope in ("workbook", "part")]
        if wb_level:
            sec += [f"**{file_label}**", ""] + [f"- {c.description}" for c in wb_level[:20]] + [""]
        cell_level = [c for c in fd.changes if c.scope not in ("workbook", "part")]
        if cell_level:
            shown = cell_level[:max_rows]
            with_group = bool(group_label) and any(c.sheet for c in shown)
            thead = (f"| {group_label} " if with_group else "") + f"| {loc_label} | Change | Old | New |"
            sec += [f"<details><summary>{len(cell_level)} change(s)"
                    f"{f' (first {max_rows} shown)' if len(cell_level) > max_rows else ''}</summary>", "",
                    thead, "|---" * (5 if with_group else 4) + "|"]
            for c in shown:
                grp = f"| {_cell(c.sheet)} " if with_group else ""
                sec.append(f"{grp}| `{_cell(c.ref)}` | {c.kind.replace('_', ' ')} | {_cell(c.old)} | {_cell(c.new)} |")
            sec += ["", "</details>", ""]
        if lint and new is not None:
            from binarygit.services.lint import OPT_IN, kind_of, lint_data
            kind = kind_of(cf.path, new)
            opted = kind not in OPT_IN or repo.attributes(cf.path).get("merge") == "binarygit"
            findings = lint_data(new, cf.path, old, repo.root) if kind and opted else []
            if findings:
                sec += ["**Checks**", ""] + [
                    f"- {'❌' if f.severity == 'error' else '⚠️'} "
                    f"{(f.sheet + '!' + f.ref + ': ') if f.sheet and f.ref else ''}{f.message}" for f in findings[:20]] + [""]
        for w in fd.warnings:
            sec.append(f"> ⚠️ {w}")
        sections.append("\n".join(sec))
    out = "\n".join(lines) + "\n\n" + "\n".join(sections)
    if len(out) > MAX_CHARS:
        out = out[:MAX_CHARS - 200] + "\n\n…report truncated (too long for a comment). Run `binarygit diff-rev` locally.\n"
    return out + "\n<sub>Generated by BinaryGit</sub>\n"
