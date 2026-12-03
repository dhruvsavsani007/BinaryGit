"""Command-line interface.

    binarygit serve                      start the GUI (http://127.0.0.1:8765)
    binarygit install [--global]         configure git diff/merge drivers
    binarygit status                     binary changes in the current repo
    binarygit diff OLD NEW               structured diff of two files
    binarygit diff-rev PATH [--old REV --new REV]
    binarygit log PATH                   commit history of a file
    binarygit merge BASE OURS THEIRS -o OUT [--rules rules.json]
    binarygit conflicts                  conflicted files + analysis
    binarygit resolve PATH [--take ours|theirs] [--rules f.json] [--interactive] --confirm [--stage]
    binarygit textconv FILE              (used by git diff)
    binarygit merge-driver %O %A %B %P   (used by git merge)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from binarygit import __version__
from binarygit.core.errors import BinaryGitError


def _out(text: str):
    sys.stdout.write(text if text.endswith("\n") else text + "\n")


# ---------------------------------------------------------------------------
# rules for non-interactive resolution
# ---------------------------------------------------------------------------

def load_rules(path: str | None) -> list[dict]:
    if not path:
        return []
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict) and "rules" not in data:
        rules = []
        for k, v in data.items():
            choice, manual = (v, None) if isinstance(v, str) and v in ("ours", "theirs", "base") else ("manual", str(v))
            if k == "*":
                rules.append({"choice": choice, "manual": manual})
            elif k.startswith("category:"):
                rules.append({"category": k.split(":", 1)[1], "choice": choice, "manual": manual})
            elif "!" in k:
                sheet, ref = k.rsplit("!", 1)
                rules.append({"sheet": sheet, "ref": ref, "choice": choice, "manual": manual})
            else:
                rules.append({"ref": k, "choice": choice, "manual": manual})
        return rules
    return list(data.get("rules", data if isinstance(data, list) else []))


def apply_rules(session, rules: list[dict]) -> int:
    n = 0
    for c in session.conflicts:
        if c.resolved:
            continue
        for r in rules:
            if all(r.get(k) is None or r.get(k) == getattr(c, k) for k in ("category", "sheet", "ref")):
                choice = r.get("choice", "ours")
                if choice in c.options:
                    session.resolve(c.id, choice, r.get("manual"))
                    n += 1
                break
    return n


def print_conflicts(session, stream=sys.stdout):
    for c in session.conflicts:
        loc = (f"{c.sheet}!{c.ref}" if c.sheet and c.ref else c.sheet or c.ref) or "-"
        state = c.resolution or "UNRESOLVED"
        stream.write(f"  [{c.id}] {c.category:<20} {loc:<22} base={c.base!r} ours={c.ours!r} theirs={c.theirs!r}  -> {state}\n")


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------

def cmd_textconv(a) -> int:
    from binarygit.git.driver import textconv
    return textconv(a.file)


def cmd_merge_driver(a) -> int:
    from binarygit.git.driver import merge_driver
    from binarygit.services import settings
    mode = a.conflict_output or settings.load().conflict_output
    return merge_driver(a.base, a.ours, a.theirs, a.path or "", conflict_output=mode)


def cmd_diff(a) -> int:
    from binarygit.core.registry import find_plugin
    old = Path(a.old).read_bytes()
    new = Path(a.new).read_bytes()
    plugin = find_plugin(a.new, new)
    fd = plugin.diff(old, new, a.new, a.old, a.new, {"ignore_formatting": a.ignore_formatting})
    return _emit_diff(fd, a)


def _emit_diff(fd, a) -> int:
    from binarygit.services.report import diff_report
    if a.format == "text":
        s = fd.summary()
        _out(f"{fd.path}: {s['total']} change(s) " +
             ", ".join(f"{k}={v}" for k, v in s["by_category"].items() if v))
        for c in fd.changes:
            _out(f"  {c.category:<9} {c.description}")
        for w in fd.warnings:
            _out(f"  warning: {w}")
    else:
        data, _ = diff_report(fd, a.format)
        if a.output:
            Path(a.output).write_bytes(data)
            _out(f"report written to {a.output}")
        else:
            sys.stdout.write(data.decode("utf-8"))
    return 0 if fd.identical or not a.exit_code else 1


def cmd_diff_rev(a) -> int:
    from binarygit.services.workspace import diff_file, open_repo
    repo = open_repo(a.repo)
    fd = diff_file(repo, a.path, a.old, a.new, {"ignore_formatting": a.ignore_formatting})
    return _emit_diff(fd, a)


def cmd_status(a) -> int:
    from binarygit.services.workspace import open_repo, repo_summary
    repo = open_repo(a.repo)
    s = repo_summary(repo)
    if a.json:
        _out(json.dumps(s, indent=2, default=str))
        return 0
    _out(f"repository: {s['root']}")
    _out(f"branch:     {s['branch'] or '(detached)'}")
    if s["merge"]:
        _out(f"in progress: {s['merge']['kind']}")
    for ch in s["changes"]:
        flag = "S" if ch["staged"] else " "
        flag += "U" if ch["unstaged"] else " "
        mark = "*" if ch["supported"] else " "
        _out(f"  {flag} {mark} {ch['change']:<11} {ch['path']}  [{ch['label']}]")
    if s["conflicts"]:
        _out("conflicted: " + ", ".join(s["conflicts"]))
    return 0


def cmd_log(a) -> int:
    from binarygit.services.workspace import open_repo
    repo = open_repo(a.repo)
    for c in repo.log(a.path, limit=a.limit):
        _out(f"{c.short} {c.date[:10]} {c.author:<18} {c.subject}" + (f"  ({c.path})" if c.path != a.path else ""))
    return 0


def cmd_cell_history(a) -> int:
    from binarygit.services.cellhistory import cell_history
    from binarygit.services.workspace import open_repo
    sheet, sep, ref = a.cell.rpartition("!")
    if not sep or not sheet:
        print("binarygit: the cell must look like Sheet!A1", file=sys.stderr)
        return 2
    if sheet.startswith("'") and sheet.endswith("'"):
        sheet = sheet[1:-1].replace("''", "'")
    h = cell_history(open_repo(a.repo), a.path, sheet, ref, a.rev, a.limit)
    if a.json:
        _out(json.dumps(h, indent=2, default=str))
        return 0
    for e in h["entries"]:
        cm = e["commit"]
        when = f"{cm['short']} {cm['date'][:10]} {cm['author']:<16}" if cm else f"{e['version']:<36}"
        val = e["formula"] or ("(empty)" if e["value"] is None else repr(e["value"]))
        extra = ""
        if e.get("before"):
            b = e["before"]
            extra = f"   was {b['formula'] or ('(empty)' if b['value'] is None else repr(b['value']))}"
        if e.get("moved_from"):
            extra += f"   (was at {e['moved_from']})"
        if e.get("note"):
            extra += f"   [{e['note']}]"
        _out(f"{when} {e['kind']:<8} {e['sheet']}!{e['ref']} = {val}{extra}" + (f"  - {cm['subject']}" if cm else ""))
    if not h["complete"]:
        _out(f"(stopped after {h['limit']} commits; use -n for more)")
    return 0


def cmd_merge(a) -> int:
    from binarygit.core.registry import find_plugin
    from binarygit.git.driver import atomic_write
    base = Path(a.base).read_bytes() if a.base and Path(a.base).exists() and Path(a.base).stat().st_size else None
    ours, theirs = Path(a.ours).read_bytes(), Path(a.theirs).read_bytes()
    plugin = find_plugin(a.ours, ours)
    from binarygit.services.settings import load as _load_settings
    session = plugin.merge(base, ours, theirs, a.ours, _load_settings().merge_options())
    if a.take:
        session.use_whole_file(a.take)
    apply_rules(session, load_rules(a.rules))
    if a.report:
        Path(a.report).write_text(json.dumps(session.to_dict(), indent=2, default=str), encoding="utf-8")
    _out(f"{len(session.notes)} automatic change(s), {len(session.conflicts)} conflict(s), "
         f"{len(session.unresolved)} unresolved")
    if session.conflicts:
        print_conflicts(session)
    if not session.is_complete:
        _out("not writing output: resolve remaining conflicts with --rules or --take")
        return 1
    data = session.build_output()
    rep = session.validate(data)
    for chk in rep.checks:
        _out(f"  ok   {chk}")
    for e in rep.errors:
        _out(f"  FAIL {e}")
    if not rep.ok:
        return 2
    if Path(a.output).resolve() in {Path(a.ours).resolve(), Path(a.theirs).resolve()} | (
            {Path(a.base).resolve()} if a.base else set()):
        if not a.force:
            _out("refusing to overwrite an input file (use --force)")
            return 2
    atomic_write(Path(a.output), data)
    _out(f"merged workbook written to {a.output}")
    return 0


def cmd_locks(a) -> int:
    from binarygit.services.locks import file_hints
    from binarygit.services.workspace import open_repo
    repo = open_repo(a.repo)
    status = repo.status()
    d = file_hints(repo, [fs.path for fs in status], {fs.path for fs in status if fs.conflicted}, refresh=True)
    if a.json:
        _out(json.dumps(d, indent=2))
        return 0
    if not d["available"]:
        _out("git-lfs is not installed: file locking is not available")
        return 0
    if d["error"]:
        _out(f"LFS server: {d['error']}")
    _out(f"{len(d['locks'])} lock(s)" + (" (cached list)" if d["source"] == "cached" else ""))
    for lk in d["locks"]:
        who = "you" if lk["mine"] else lk["owner"]
        _out(f"  {lk['path']}  locked by {who}  {lk['locked_at']}")
    for path, h in d["files"].items():
        _out(f"{'!' if h['state'] == 'locked_by_other' else '-'} {path}: {h['message']}")
    return 1 if any(h["state"] == "locked_by_other" for h in d["files"].values()) else 0


def cmd_conflicts(a) -> int:
    from binarygit.services.sessions import manager
    from binarygit.services.workspace import open_repo
    repo = open_repo(a.repo)
    items = repo.conflicts()
    if not items:
        _out("no conflicted files")
        return 0
    for it in items:
        try:
            e = manager.from_conflict(repo, it["path"])
            s = e.session
            _out(f"{it['path']}: {len(s.conflicts)} conflict(s) " +
                 ", ".join(f"{k}={v}" for k, v in s.to_dict()["categories"].items()))
            if a.verbose:
                print_conflicts(s)
        except BinaryGitError as exc:
            _out(f"{it['path']}: {exc}")
    return 0


def cmd_resolve(a) -> int:
    from binarygit.services.sessions import manager
    from binarygit.services.workspace import open_repo
    repo = open_repo(a.repo)
    e = manager.from_conflict(repo, a.path)
    s = e.session
    if a.take:
        s.use_whole_file(a.take)
    apply_rules(s, load_rules(a.rules))
    if a.interactive and not s.is_complete:
        from binarygit.services.mergetool import ask_conflicts
        ask_conflicts(s, _out)
    print_conflicts(s)
    if not s.is_complete:
        _out(f"{len(s.unresolved)} conflict(s) unresolved; nothing written")
        return 1
    rep = manager.preview(e.id)
    for chk in rep["checks"]:
        _out(f"  ok   {chk}")
    for err in rep["errors"]:
        _out(f"  FAIL {err}")
    if not rep["ok"]:
        return 2
    if not a.confirm:
        _out("validation passed. Re-run with --confirm to write the file (and --stage to mark it resolved)")
        return 1
    res = manager.apply(e.id, confirm=True, mark_resolved=a.stage)
    _out(f"written {a.path}" + (f" (backup: {res['backup']})" if res.get("backup") else ""))
    _out("marked as resolved (git add)" if res["staged"] else "not staged: run 'git add' when satisfied")
    return 0


def cmd_mergetool(a) -> int:
    from binarygit.services.mergetool import mergetool
    return mergetool(a.base or None, a.local, a.remote, a.merged, cli=a.cli, open_browser=not a.no_browser, out=_out)


def cmd_difftool(a) -> int:
    from binarygit.services.mergetool import difftool
    return difftool(a.local, a.remote, a.path, cli=a.cli, open_browser=not a.no_browser, out=_out)


def cmd_install(a) -> int:
    from binarygit.git.install import default_command, install
    formats = [f.strip().lower() for f in a.formats.split(",") if f.strip()]
    for line in install("global" if a.glob else "local", a.repo, a.command, not a.no_attributes,
                        a.pattern or None, formats=formats, lockable=a.lockable):
        _out(line)
    if a.hook:
        from binarygit.services.lint import install_hook
        from binarygit.services.workspace import open_repo
        _out(f"pre-commit hook: {install_hook(open_repo(a.repo or '.'), a.command or default_command(), a.force)}")
    return 0


def cmd_pr_report(a) -> int:
    from binarygit.services.prreport import pr_report
    from binarygit.services.workspace import open_repo
    text = pr_report(open_repo(a.repo), a.base, a.head, a.max_rows, not a.no_lint)
    if a.output:
        Path(a.output).write_text(text, encoding="utf-8")
        _out(f"report written to {a.output}")
    else:
        sys.stdout.write(text)
    return 0


def cmd_lint(a) -> int:
    from binarygit.services import lint
    rules = set(lint.RULES) - set(a.disable or [])
    if a.staged:
        from binarygit.services.workspace import open_repo
        findings = lint.lint_staged(open_repo(a.repo), rules)
    else:
        if not a.files:
            _out("nothing to check: pass files or --staged")
            return 2
        findings = lint.lint_files(a.files, rules, Path(a.repo).resolve())
    _out(lint.report(findings, a.format))
    failing = [f for f in findings if f.severity == "error" or (a.strict and f.severity == "warning")]
    return 1 if failing else 0


def cmd_uninstall(a) -> int:
    from binarygit.git.install import uninstall
    for line in uninstall("global" if a.glob else "local", a.repo):
        _out(line)
    return 0


def cmd_check(a) -> int:
    from binarygit.core.registry import plugins
    from binarygit.git.install import status
    st = status(a.repo)
    _out(f"git: {st['git']}")
    _out(f"textconv:     {st['textconv'] or '(not configured)'}")
    _out(f"merge driver: {st['merge_driver'] or '(not configured)'}")
    _out(f"mergetool:    {st.get('mergetool') or '(not configured)'}")
    _out("plugins:")
    for p in plugins():
        i = p.info()
        _out(f"  {i['name']:<10} {i['label']:<32} {' '.join(i['extensions'])}  merge={'yes' if i['merge'] else 'no'}")
    return 0


def cmd_gui(a) -> int:
    from binarygit.launcher import main as launcher_main
    return launcher_main(a.rest)


def cmd_serve(a) -> int:
    from binarygit.server.app import run
    run(host=a.host, port=a.port, repo=a.repo, open_browser=not a.no_browser)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="binarygit", description="Intelligent diff & merge for binary files in Git")
    p.add_argument("--version", action="version", version=f"binarygit {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("textconv", help="text rendering for git diff")
    s.add_argument("file")
    s.set_defaults(fn=cmd_textconv)

    s = sub.add_parser("merge-driver", help="git merge driver: %%O %%A %%B %%P")
    s.add_argument("base")
    s.add_argument("ours")
    s.add_argument("theirs")
    s.add_argument("path", nargs="?")
    s.add_argument("--conflict-output", choices=["ours", "partial"])
    s.set_defaults(fn=cmd_merge_driver)

    for name, fn, helptext in (("diff", cmd_diff, "diff two files"), ("diff-rev", cmd_diff_rev, "diff a file between revisions")):
        s = sub.add_parser(name, help=helptext)
        if name == "diff":
            s.add_argument("old")
            s.add_argument("new")
        else:
            s.add_argument("path")
            s.add_argument("--old", default="HEAD")
            s.add_argument("--new", default="WORKTREE", help="revision, WORKTREE or INDEX")
            s.add_argument("--repo", default=".")
        s.add_argument("--format", choices=["text", "json", "html", "md", "csv"], default="text")
        s.add_argument("-o", "--output")
        s.add_argument("--ignore-formatting", action="store_true")
        s.add_argument("--exit-code", action="store_true", help="exit 1 when differences exist")
        s.set_defaults(fn=fn)

    s = sub.add_parser("status", help="binary-aware repository status")
    s.add_argument("--repo", default=".")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("log", help="history of a file")
    s.add_argument("path")
    s.add_argument("--repo", default=".")
    s.add_argument("-n", "--limit", type=int, default=50)
    s.set_defaults(fn=cmd_log)

    s = sub.add_parser("cell-history", help="history of one worksheet cell (follows inserted rows, renames)")
    s.add_argument("path", help="workbook path inside the repository")
    s.add_argument("cell", help="Sheet!A1 (quote sheet names with spaces: 'My Sheet'!B4)")
    s.add_argument("--repo", default=".")
    s.add_argument("--rev", default="WORKTREE", help="start version (default: the working tree)")
    s.add_argument("-n", "--limit", type=int, default=25, help="commits to look at")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_cell_history)

    s = sub.add_parser("merge", help="three-way merge of files on disk")
    s.add_argument("base")
    s.add_argument("ours")
    s.add_argument("theirs")
    s.add_argument("-o", "--output", required=True)
    s.add_argument("--rules", help="JSON resolution rules")
    s.add_argument("--take", choices=["ours", "theirs"], help="take one whole file")
    s.add_argument("--report", help="write JSON merge report")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_merge)

    s = sub.add_parser("conflicts", help="analyse conflicted binary files")
    s.add_argument("--repo", default=".")
    s.add_argument("-v", "--verbose", action="store_true")
    s.set_defaults(fn=cmd_conflicts)

    s = sub.add_parser("locks", help="Git LFS locks: who is editing which file, and hints for your changes")
    s.add_argument("--repo", default=".")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_locks)

    s = sub.add_parser("resolve", help="resolve a conflicted file")
    s.add_argument("path")
    s.add_argument("--repo", default=".")
    s.add_argument("--take", choices=["ours", "theirs"])
    s.add_argument("--rules")
    s.add_argument("-i", "--interactive", action="store_true")
    s.add_argument("--confirm", action="store_true", help="actually write the resolved file")
    s.add_argument("--stage", action="store_true", help="git add the file (mark resolved)")
    s.set_defaults(fn=cmd_resolve)

    s = sub.add_parser("mergetool", help="git mergetool --tool=binarygit: resolve a conflict in the GUI (or --cli)")
    s.add_argument("base", help="$BASE (may be empty)")
    s.add_argument("local", help="$LOCAL")
    s.add_argument("remote", help="$REMOTE")
    s.add_argument("merged", help="$MERGED (the conflicted file)")
    s.add_argument("--cli", action="store_true", help="ask in the terminal instead of opening the GUI")
    s.add_argument("--no-browser", action="store_true", help="print the GUI address instead of opening it")
    s.set_defaults(fn=cmd_mergetool)
    s = sub.add_parser("difftool", help="git difftool --tool=binarygit: compare two versions in the GUI (or --cli)")
    s.add_argument("local", help="$LOCAL (old version)")
    s.add_argument("remote", help="$REMOTE (new version)")
    s.add_argument("path", nargs="?", help="$MERGED (the file's name in the repository)")
    s.add_argument("--cli", action="store_true", help="print the changes instead of opening the GUI")
    s.add_argument("--no-browser", action="store_true", help="print the GUI address instead of opening it")
    s.set_defaults(fn=cmd_difftool)
    s = sub.add_parser("install", help="configure git drivers")
    s.add_argument("--global", dest="glob", action="store_true")
    s.add_argument("--repo", default=None)
    s.add_argument("--command", help="command git should run (default: this interpreter -m binarygit)")
    s.add_argument("--no-attributes", action="store_true", help="do not edit .gitattributes")
    s.add_argument("--pattern", action="append", help="file pattern (repeatable; overrides --formats)")
    s.add_argument("--formats", default="excel,word,powerpoint",
                   help="comma-separated: excel, word, powerpoint, sqlite, parquet, csv, json, xml, or all "
                        "(csv/json/xml get the merge driver only and keep Git's line diff)")
    s.add_argument("--hook", action="store_true", help="also install a pre-commit hook running 'binarygit lint --staged'")
    s.add_argument("--lockable", action="store_true",
                   help="also mark the files lockable (Git LFS file locking: people take turns instead of merging)")
    s.add_argument("--force", action="store_true", help="replace an existing non-binarygit pre-commit hook")
    s.set_defaults(fn=cmd_install)

    s = sub.add_parser("pr-report", help="Markdown report of workbook changes between two revisions (PR comments)")
    s.add_argument("--base", required=True, help="e.g. origin/main")
    s.add_argument("--head", default="HEAD")
    s.add_argument("--repo", default=".")
    s.add_argument("--max-rows", type=int, default=50, help="cell changes listed per file")
    s.add_argument("--no-lint", action="store_true", help="do not include lint findings")
    s.add_argument("-o", "--output")
    s.set_defaults(fn=cmd_pr_report)

    s = sub.add_parser("lint", help="check workbooks, documents, databases and data files (see docs)")
    s.add_argument("files", nargs="*")
    s.add_argument("--staged", action="store_true", help="check staged files (pre-commit)")
    s.add_argument("--repo", default=".")
    s.add_argument("--strict", action="store_true", help="warnings also fail")
    from binarygit.services.lint import RULES as LINT_RULES
    s.add_argument("--disable", action="append", choices=list(LINT_RULES), help="skip a rule (repeatable)")
    s.add_argument("--format", choices=["text", "json"], default="text")
    s.set_defaults(fn=cmd_lint)

    s = sub.add_parser("uninstall", help="remove git driver configuration")
    s.add_argument("--global", dest="glob", action="store_true")
    s.add_argument("--repo", default=None)
    s.set_defaults(fn=cmd_uninstall)

    s = sub.add_parser("check", help="show configuration and plugins")
    s.add_argument("--repo", default=None)
    s.set_defaults(fn=cmd_check)

    s = sub.add_parser("serve", help="start the web GUI")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--repo", default=None)
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(fn=cmd_serve)
    g = sub.add_parser("gui", add_help=False,
                       help="open BinaryGit like an app: no console window, one instance, tray icon")
    g.add_argument("rest", nargs=argparse.REMAINDER)
    g.set_defaults(fn=cmd_gui)
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    raw = sys.argv[1:] if argv is None else argv
    if not raw and sys.stdout is None:        # binarygitw.exe without arguments (no console): open the GUI
        raw = ["gui"]
    if raw[:1] == ["gui"]:                    # options go to the launcher's own parser
        from binarygit.launcher import main as launcher_main
        return launcher_main(raw[1:])
    if raw[:1] == ["_openpyxl-check"]:       # internal: independent workbook read in a second process
        from binarygit.formats.excel.validate import openpyxl_check_main
        return openpyxl_check_main(raw[1:])
    if raw[:1] == ["_pick-folder"]:          # internal: native folder dialog (standalone builds)
        from binarygit.services.dialogs import run_dialog_script
        run_dialog_script(raw[1:])
        return 0
    args = build_parser().parse_args(argv)
    try:
        return int(args.fn(args) or 0)
    except BinaryGitError as exc:
        sys.stderr.write(f"binarygit: {exc}\n")
        return 2
    except KeyboardInterrupt:
        return 130
