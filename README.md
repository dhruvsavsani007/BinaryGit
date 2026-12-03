# BinaryGit — intelligent diff & merge for binary files in Git

BinaryGit makes Excel workbooks, Word documents, PowerPoint decks, SQLite
databases and other binary or structured files first-class citizens in Git.
Without it, `git diff` reports "Binary files differ" and every concurrent edit
of such a file is a conflict. With it you get (Excel shown; the other formats
are summarised under [Supported formats](#supported-formats)):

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

**Windows installer:** download `binarygit-<version>-setup.exe` from the
releases page and run it. It installs for your user only, so no administrator
rights are needed. It adds a *BinaryGit* Start-menu entry (opens the GUI) and,
optionally, adds `binarygit` to PATH and sets up Git for all your repositories.
Uninstall it from *Settings → Apps*.

**Standalone (no Python needed):** download `binarygit-<version>-<os>.zip` from
the releases page, unzip it anywhere and put the `binarygit` folder on your
PATH. It includes YAML/TOML and image support; Parquet files are compared as whole files in this build.

**Ubuntu / Debian:** `sudo apt install ./binarygit_<version>_amd64.deb` from the
releases page (installs to `/opt/binarygit`, adds `binarygit` and an
application-menu entry).

**macOS (Homebrew):** each release has a `binarygit.rb` formula; put it in a tap
(`<owner>/homebrew-binarygit`, folder `Formula/`) and `brew install
<owner>/binarygit/binarygit`.

**VS Code:** install `binarygit-<version>.vsix` from the releases page
(*Extensions → … → Install from VSIX*). It adds *Resolve Conflicts in BinaryGit*
and *Compare with HEAD in BinaryGit* to the Explorer, editor and Source Control
menus, and a status-bar item while workbooks or documents are in conflict
([vscode/README.md](vscode/README.md)).

**With Python 3.12+** (once published on PyPI): `pipx install binarygit`, or
`pipx install "binarygit[legacy,parquet,yaml,toml,image]"` for .xls/.xlsb, Parquet, YAML/TOML merges and the
image diff.

**Per-user install from a checkout** (creates a private environment, adds a
`binarygit` command; no administrator rights):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 [-ConfigureGit] [-WithParquet] [-Shortcut]
# remove again: scripts\install.ps1 -Uninstall
```

```bash
sh scripts/install.sh [--configure-git] [--with-parquet]     # macOS / Linux; --uninstall to remove
```

`-ConfigureGit` / `--configure-git` registers the drivers in your global Git
configuration; without it, run `binarygit install` inside each repository.

**For development** — requirements: Python 3.12+, Git 2.30+, and Node 18+ (only to rebuild the GUI):

```bash
git clone <this repository> binarygit && cd binarygit
python -m venv .venv
.venv/Scripts/activate            # Windows (bash: source .venv/Scripts/activate)
# source .venv/bin/activate       # macOS / Linux
pip install -e ".[legacy,parquet,yaml,toml,image,dev]"   # legacy = .xls/.xlsb, parquet = pyarrow, yaml/toml = merge, image = Pillow, dev = tests

# build the web UI (output goes to binarygit/server/static)
cd frontend && npm install && npm run build && cd ..
```

## Quick start

```bash
cd /path/to/your/repo
binarygit install            # diff/merge drivers + .gitattributes for Excel, Word, PowerPoint
# binarygit install --formats excel,word,powerpoint,odf,sqlite,json   # choose formats (or: all)
# binarygit install --global # ...or for every repository of this user

git diff budget.xlsx         # readable, cell-level text diff
git merge feature            # files merge automatically when changes are independent
binarygit cell-history budget.xlsx "Budget!C7"   # every commit that changed one cell

binarygit gui                # GUI in the browser; runs in the background (tray icon), no console window
binarygit serve              # or: GUI at http://127.0.0.1:8765 from this terminal (Ctrl+C stops it)
```

When a merge stops on a conflict:

```bash
binarygit conflicts -v                       # what conflicts, where, base/ours/theirs
binarygit resolve budget.xlsx -i             # interactive, conflict by conflict
binarygit resolve budget.xlsx --confirm --stage   # write (with backup) + git add
git mergetool --tool=binarygit               # ...or one file after the other in the GUI (works from VS Code's terminal)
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
| `binarygit gui [--repo PATH] [--no-browser] [--quit]` | Open the GUI like an app: started in the background without a console window, one instance per user (a second start opens the browser on the running one), tray icon with *Open* / *Quit* when `pystray` is installed (`binarygit[tray]`; included in the Windows installer). Log: `~/.binarygit/binarygit.log`. `binarygitw` is the same without a console (Windows) |
| `binarygit serve [--repo PATH] [--port 8765]` | Start the GUI/API in this terminal (localhost only) |
| `binarygit locks [--json]` | Git LFS locks: who holds which file, and a warning for each changed file someone else has locked (exit code 1 then) |
| `binarygit install [--global] [--formats LIST] [--no-attributes] [--pattern GLOB] [--hook]` | Configure Git drivers (and optionally a pre-commit hook) |
| `binarygit uninstall [--global]` / `binarygit check` | Remove / inspect the configuration |
| `binarygit status [--json]` | Binary-aware working tree status |
| `binarygit diff OLD NEW [--format text\|json\|html\|md\|csv] [-o FILE]` | Diff two files on disk |
| `binarygit diff-rev PATH [--old REV] [--new REV\|WORKTREE\|INDEX]` | Diff a file between revisions |
| `binarygit log PATH` | History of a file (follows renames) |
| `binarygit cell-history PATH Sheet!A1 [--rev REV] [-n N] [--json]` | Every commit that changed one cell (follows inserted rows, sheet and file renames) |
| `binarygit merge BASE OURS THEIRS -o OUT [--rules F] [--take ours\|theirs]` | Three-way merge files on disk |
| `binarygit conflicts [-v]` | Analyse conflicted files in the repository |
| `binarygit resolve PATH [-i] [--rules F] [--take S] [--confirm] [--stage]` | Resolve a conflicted file |
| `binarygit lint [FILES] [--staged] [--strict]` | Check files: Excel errors and overwritten formulas, leftover tracked changes and broken links in Word/PowerPoint, SQLite integrity, invalid JSON/XML, conflict markers |
| `binarygit pr-report --base REV [--head REV]` | Markdown summary of changes (all supported formats) for pull-request comments |
| `git mergetool --tool=binarygit` / `git difftool --tool=binarygit` | Resolve or compare in the GUI from any Git client's terminal (`binarygit mergetool` / `difftool`, `--cli` for the terminal) |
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
| `.docx`, `.docm`, `.dotx` | Paragraphs, tables, headers/footers, footnotes, comments, formatting, styles, media | Paragraph- and word-level three-way (tables cell by cell; styles, lists, notes merged by id; images carried over) |
| `.pptx`, `.pptm`, `.potx` | Slides added / removed / moved, shape text, moved or resized shapes, speaker notes | Slide-, shape-, paragraph- and word-level three-way (colliding new slide/shape ids renumbered, with animations and connectors) |
| `.odt`, `.ods`, `.odp` (LibreOffice) | Paragraphs, slides, sheet cells, pictures; LibreOffice's renumbered automatic styles are not reported | Word-level paragraphs; .ods cells on aligned rows and columns (inserted rows / columns move the other side's edits and formulas); pictures as files |
| `.sqlite`, `.sqlite3`, `.db`, `.db3` | Schema and rows by primary key | Row- and cell-level three-way; schema objects by name |
| `.json`, `.ipynb`, `.geojson` | Paths (`$.a.b[2]`) | Key- and item-level three-way, layout kept |
| `.yaml`, `.yml`, `.toml` (merge needs `binarygit[yaml]` / `binarygit[toml]`) | Paths, with line numbers | Key- and item-level three-way; comments, quoting and every untouched line of ours kept |
| `.xml`, `.csproj`, `.props`, `.resx`, `.svg` … | Elements and attributes | Element-level three-way (items aligned by `Include`, `id`, `name` …) |
| `.parquet` (needs `pyarrow`) | Schema and rows (by key column) | Row- and cell-level three-way, rows matched by a key column or, without one, by content (schema change on one side applied) |
| `.png`, `.jpg`, `.gif`, `.bmp`, `.webp`, `.tif` (needs Pillow) | Size, format, colour mode, changed pixels (count, area) shown before / after / highlighted | One side, or choose |
| `.csv`, `.tsv` | Cell-level with row alignment | Cell-level three-way |
| `.xls`, `.xlsb` | Values (via xlrd / pyxlsb) | Refused (reported as conflict) |
| Anything else | Size/hash | Only when one side is unchanged |

Git already merges JSON, YAML, TOML and XML line by line; `binarygit install --formats json,yaml,toml,xml`
replaces only the *merge* for them (two branches adding a key or a
`PackageReference` no longer conflict) and keeps Git's own line diff.

New formats are plugins (`binarygit.plugins` entry point). See
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#8-writing-a-plugin).

## Documentation

- [User guide](docs/USER_GUIDE.md): GUI walkthrough, resolution workflows,
  rules files, settings, troubleshooting.
- [Architecture](docs/ARCHITECTURE.md): design decisions, data model, merge
  algorithm, limitations, roadmap.
- [Releasing](docs/RELEASING.md): building the installer, code signing,
  publishing to PyPI.
- [examples/](examples/): `.gitattributes` and Git config samples, demo
  repository generator.

## Development

```bash
pytest                        # unit tests + end-to-end tests against real Git repositories
ruff check binarygit tests tools
python tools/make_corpus.py corpus-out [--libreoffice]   # shareable synthetic corpus (CI runs the checks below on it)
python tools/corpus_check.py <folder-of-workbooks> [--libreoffice] [--strict]   # real-world corpus check (keep real corpora out of the repo)
python tools/corpus_office.py [--libreoffice] [--strict] <folder-of-docx-pptx>  # same for Word / PowerPoint
python tools/corpus_sqlite.py [--strict] <folder-of-databases>
python tools/ui_check.py      # browser checks of the GUI (Playwright)
cd frontend && npm run dev    # GUI dev server (proxies /api to binarygit serve on :8765)
pip install pyinstaller && python tools/build_exe.py   # standalone build in dist/
python tools/build_installer.py                        # Windows installer (needs Inno Setup 6 or 7)
```
