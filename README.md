# BinaryGit — intelligent diff & merge for binary files in Git

BinaryGit makes Excel workbooks (and other binary files) first-class citizens
in Git. Without it, `git diff` reports "Binary files differ" and every
concurrent edit of a workbook is a conflict. With it you get:

- **Structured diffs**: added, deleted or renamed sheets, sheet order;
  inserted and deleted rows/columns; changed values, formulas, formulas
  replaced by hard-coded values, number formats, fonts, fills, borders,
  alignment, merged cells, conditional formatting, data validation, named
  ranges, tables, hidden rows/columns, sheet protection, workbook metadata;
  and changes to charts, images, macros and pivots.
- **A real three-way merge**: changes to different cells (or a value on one
  side and formatting on the other) merge automatically. Rows inserted on one
  branch shift the other branch's edits and rewrite its formula references.
  Sheet renames propagate into formulas.
- **Explicit conflicts**: same cell changed differently, delete vs. modify,
  concurrent renames, conflicting formulas, formatting, structure, named
  ranges, metadata or binary parts. Each conflict shows base / ours / theirs
  and lets you pick ours, theirs, base, or a manual value or formula.
- **Feature preservation**: charts, images, macros (`vbaProject.bin`), tables,
  pivots, external links and unknown Excel extensions are carried over
  byte-for-byte. Anything that cannot be merged safely is reported, never
  dropped.
- **Native Git integration**: a `textconv` diff driver and a merge driver
  configured through `.gitattributes`.
- **A Git GUI for binary files**: dashboard, changes, side-by-side
  spreadsheet diff viewer, merge-conflict resolution, file history, settings.

## Installation

Requirements: Python 3.12+, Git 2.30+, and Node 18+ (only to rebuild the GUI).

```bash
git clone <this repository> binarygit && cd binarygit
python -m venv .venv
.venv/Scripts/activate            # Windows (bash: source .venv/Scripts/activate)
# source .venv/bin/activate       # macOS / Linux
pip install -e ".[legacy,dev]"    # legacy = .xls/.xlsb readers, dev = pytest/httpx

# build the web UI (output goes to binarygit/server/static)
cd frontend && npm install && npm run build && cd ..
```

## Quick start

```bash
cd /path/to/your/repo
binarygit install            # configures diff/merge drivers + .gitattributes for this repo
# binarygit install --global # ...or for every repository of this user

git diff budget.xlsx         # readable, cell-level text diff
git merge feature            # workbooks merge automatically when changes are independent

binarygit serve              # GUI at http://127.0.0.1:8765
```

When a merge stops on a conflict:

```bash
binarygit conflicts -v                       # what conflicts, where, base/ours/theirs
binarygit resolve budget.xlsx -i             # interactive, conflict by conflict
binarygit resolve budget.xlsx --confirm --stage   # write (with backup) + git add
# ...or open the "Merge Conflicts" page of the GUI
```

Try it on ready-made scenarios:

```bash
python examples/make_demo_repos.py demo-repos
cd demo-repos/cell-conflicts && git merge feature && binarygit serve --repo .
```

## Command reference

| Command | Purpose |
|---|---|
| `binarygit serve [--repo PATH] [--port 8765]` | Start the GUI/API (localhost only) |
| `binarygit install [--global] [--no-attributes] [--pattern GLOB] [--hook]` | Configure Git drivers (and optionally a pre-commit hook) |
| `binarygit uninstall [--global]` / `binarygit check` | Remove / inspect the configuration |
| `binarygit status [--json]` | Binary-aware working tree status |
| `binarygit diff OLD NEW [--format text\|json\|html\|md\|csv] [-o FILE]` | Diff two files on disk |
| `binarygit diff-rev PATH [--old REV] [--new REV\|WORKTREE\|INDEX]` | Diff a file between revisions |
| `binarygit log PATH` | History of a file (follows renames) |
| `binarygit merge BASE OURS THEIRS -o OUT [--rules F] [--take ours\|theirs]` | Three-way merge files on disk |
| `binarygit conflicts [-v]` | Analyse conflicted files in the repository |
| `binarygit resolve PATH [-i] [--rules F] [--take S] [--confirm] [--stage]` | Resolve a conflicted file |
| `binarygit lint [FILES] [--staged] [--strict]` | Check workbooks: #REF!, error values, external links, overwritten formulas |
| `binarygit pr-report --base REV [--head REV]` | Markdown summary of workbook changes for pull-request comments |
| `binarygit textconv FILE` / `binarygit merge-driver %O %A %B %P` | Used by Git (Git LFS pointers are handled) |

## Safety guarantees

- Inputs are only ever read during analysis. The merge driver writes `%A`
  only with a validated result.
- Merges are built in memory and validated before anything touches the
  working tree. Validation covers package structure, relationships, content
  types, cell-by-cell conformance with the merge plan, feature preservation,
  and an independent read with openpyxl.
- Applying a resolution makes a backup (`.git/binarygit/backups/`), writes
  atomically, and stages the file only after explicit confirmation.
- Corrupt, password-protected and unsafe files (zip bombs, path traversal,
  XML entities) are rejected with clear errors. Macros are never executed.

## Supported formats

| Format | Diff | Merge |
|---|---|---|
| `.xlsx`, `.xlsm`, `.xltx`, `.xltm` | Full structural | Full three-way |
| `.csv`, `.tsv` | Cell-level with row alignment | Cell-level three-way |
| `.xls`, `.xlsb` | Values (via xlrd / pyxlsb) | Refused (reported as conflict) |
| Anything else | Size/hash | Only when one side is unchanged |

New formats are plugins (`binarygit.plugins` entry point). See
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#8-writing-a-plugin).

## Documentation

- [User guide](docs/USER_GUIDE.md): GUI walkthrough, resolution workflows,
  rules files, settings, troubleshooting.
- [Architecture](docs/ARCHITECTURE.md): design decisions, data model, merge
  algorithm, limitations, roadmap.
- [examples/](examples/): `.gitattributes` and Git config samples, demo
  repository generator.

## Development

```bash
pytest                        # unit tests + end-to-end tests against real Git repositories
ruff check binarygit tests tools
python tools/corpus_check.py <folder-of-workbooks> [--libreoffice]   # real-world corpus check (keep corpora out of the repo)
cd frontend && npm run dev    # GUI dev server (proxies /api to binarygit serve on :8765)
```
