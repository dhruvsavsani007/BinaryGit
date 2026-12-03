# BinaryGit user guide

## 1. Setting up a repository

```bash
binarygit install             # this repository: .git/config + .gitattributes
binarygit install --global    # every repository: ~/.gitconfig + global attributes file
binarygit install --formats excel,word,powerpoint,odf,sqlite,parquet,csv,json,yaml,toml,xml,image   # or --formats all
binarygit check               # show what is configured and which formats are supported
```

Without `--formats`, `install` sets up Excel, Word and PowerPoint. CSV, JSON
and XML only get the merge driver: Git's own line diff is already good for
them, but its line-based merge is not (two branches adding a key to the same
JSON object, or a `PackageReference` to the same `ItemGroup`, conflict in plain
Git and merge cleanly with BinaryGit). The XML group covers project and
resource files (`*.csproj`, `*.props`, `*.resx` …); add other XML files with
`--pattern "*.xml"`.

**Installing BinaryGit itself.** `scripts/install.ps1` (Windows) and
`scripts/install.sh` (macOS / Linux) install into a private folder of the
current user and put a `binarygit` command on the PATH; `-ConfigureGit` /
`--configure-git` also runs `binarygit install --global`. The standalone zip
from the releases page needs no Python at all; `binarygit install` run from it
registers the executable itself as the Git driver.

`install` writes the driver configuration (see `examples/gitconfig`) using the
absolute path of the Python interpreter BinaryGit is installed in, so it also
works from a virtualenv. Commit the generated `.gitattributes` so your whole
team gets the same behaviour. Each teammate must run `binarygit install`
once, because Git never reads driver commands from the repository.

## 2. Everyday diffs

- `git diff book.xlsx`, `git log -p book.xlsx` and `git show` now print one
  line per cell (`B3 = 4242`, `D2 = =B2+C2  -> 300`), plus sheet properties,
  named ranges, merged cells, CF/DV rules and package parts.
- `binarygit diff-rev book.xlsx --old main --new feature --format html -o report.html`
  produces a full structured report.
- `binarygit diff a.xlsx b.xlsx` compares any two files on disk.
- `git diff report.docx` prints the document's paragraphs (`[Heading 1] …`,
  headers, footnotes, comments); `git diff deck.pptx` prints each slide's
  shape texts and speaker notes; `git diff app.sqlite` prints the schema and
  every table's rows sorted by primary key.
- `binarygit cell-history book.xlsx "Budget!C7"` lists every commit that
  changed one cell, newest first, with the value or formula before and after.
  It follows the cell when rows or columns are inserted above it, when the
  sheet is renamed and when the file is renamed; formulas that only shifted
  because rows moved are not counted as changes. In the Diff Viewer, select a
  cell and press **History of C7**.

## 3. The GUI

Start it with `binarygit gui` (or the *BinaryGit* Start menu shortcut of the
Windows installer): it runs in the background without a console window, opens
your browser, and puts an icon in the system tray (*Open BinaryGit*, *Quit*).
Starting it again just opens the browser on the running copy. Without the tray
icon, stop it from **Settings → Quit BinaryGit** or with `binarygit gui --quit`.
`binarygit serve` runs it in the terminal instead (Ctrl+C stops it). Add
`--repo PATH` to open a repository directly. It only listens on 127.0.0.1.

| Page | What it does |
|---|---|
| **Dashboard** | Open a repository (or pick a recent one). Shows branch, merge-in-progress banner, uncommitted and conflicted files, recent commits touching binary files. Also compares any two files you upload. |
| **Changes** | Modified/added/deleted/renamed files with type, staged state and conflict status. Stage, unstage, restore (asks for confirmation) or open the diff. *Compare revisions* lists the files changed between any two branches, commits, `INDEX` or `WORKTREE`. |
| **Diff Viewer** | Sheet tabs; side-by-side spreadsheet grids aligned row by row, so inserted/deleted rows line up. Colours: green = added, red = deleted, yellow = modified value, blue = formula change, purple = formatting. Filter by category, search a cell reference or value, jump to next/previous change, inspect old/new value, formula and formatting deltas, toggle formula display, export HTML/CSV/JSON/Markdown reports. Merged cells are drawn as merged; range-level changes (conditional formats, validations, tables, hyperlinks, autofilter) are outlined with dashed boxes. |
| **Diff Viewer (documents)** | Word, PowerPoint, LibreOffice, JSON, YAML, TOML and XML files are shown side by side as aligned paragraphs, slide texts or lines, with changed words highlighted and long unchanged stretches folded. PowerPoint slides (and Word headers, footers, footnotes) are tabs; changes that are not text (styles, images, layouts) are listed under *File*. SQLite tables, Parquet files and LibreOffice spreadsheets use the spreadsheet grid. Images are shown side by side, as changed pixels (red over a faded copy) or as an overlay with a slider. |
| **Merge Conflicts** | Every conflicted file with conflict counts per category and how much was merged automatically. Opening a file shows each conflict as a Base / Ours / Theirs table with a three-way mini grid around the cell. Choose *ours*, *theirs*, *base* or *manual* (a value, or a formula starting with `=`), or resolve a whole category at once. *Validate* runs the full output validation; *Write resolved file* asks for confirmation, makes a backup and can also mark the file resolved (`git add`). The header says what *ours*/*theirs* mean for the running operation (merge, rebase, cherry-pick, revert; note that a rebase swaps them). **Preview merged result** shows the file as it will be written, updating with every decision: for workbooks the merged sheets coloured by origin, and for every format the changes of the result compared with ours, theirs or base in the format's own viewer (paragraphs, slides, grids, images, data files). Unresolved conflicts keep ours in the preview. Decisions are saved as you go (`.git/binarygit/sessions/`) and restored if you come back later or the server restarts; **Undo** reverts the last action, **Clear** un-resolves one conflict. After writing and staging, **Continue merge/rebase/cherry-pick** (or **Abort**) finishes the operation after a confirmation. |
| **Branches** | Local (and optionally remote) branches. *Compare* lists the files that differ; *Merge…* first shows a **merge preview** — every binary file changed on both branches is merged in memory, so you see “clean” or “N conflicts” per workbook before anything changes — then merges after a confirmation; *Switch* changes branch after a confirmation. |
| **History** | Commit history of a file (following renames). Compare any two versions, or a version with the working tree. |
| **Settings** | Git executable, diff defaults (ignore formatting, hide recalculated values, show volatile metadata), merge preferences (working-file content on conflict, backups), ignore patterns, supported formats and driver status. |

## 4. Resolving conflicts

When `git merge` stops with `CONFLICT (content): Merge conflict in book.xlsx`:

1. Your working file is still **ours**. Git keeps base/ours/theirs in the
   index stages. A JSON report is in `.git/binarygit/conflicts/book.xlsx.json`.
2. Resolve with any of the following:
   - **GUI**: *Merge Conflicts* page.
   - **`git mergetool --tool=binarygit`** (see below): opens each conflicted
     file in the GUI and tells Git when it is resolved.
   - **Interactive CLI**: `binarygit resolve book.xlsx -i`.
   - **Rules file**: `binarygit resolve book.xlsx --rules rules.json`.
   - **One side entirely**: `binarygit resolve book.xlsx --take theirs`.
3. Write the result: `--confirm` writes it (after validation and a backup);
   add `--stage` to also run `git add`.
4. Finish the merge with `git commit` as usual.

Nothing is written and nothing is staged without `--confirm` (CLI) or the
confirmation dialog (GUI).

### From VS Code, GitHub Desktop and other Git tools

**VS Code extension.** Install `binarygit-<version>.vsix` (from the releases
page: *Extensions → … → Install from VSIX*). Right-click a workbook, document or
presentation in the Explorer, the editor tab or the Source Control view for
**Resolve Conflicts in BinaryGit**, **Compare with HEAD in BinaryGit** or
**File History in BinaryGit**. While a merge stops on such files the status bar
shows *N BinaryGit conflicts* (click to pick one), and the first time it offers
to open them. Pages open in VS Code's Simple Browser beside the editor
(`binarygit.openIn`: `browser` for your web browser); the extension starts
BinaryGit in the background or reuses the one already running.

`binarygit install` also registers BinaryGit as a Git *mergetool* and
*difftool*, so any terminal works, including the one built into VS Code and the
one GitHub Desktop opens (*Repository → Open in Command Prompt / Terminal*):

```bash
git mergetool --tool=binarygit            # every conflicted file, one after the other
git mergetool --tool=binarygit book.xlsx  # one file
git difftool  --tool=binarygit main -- report.docx   # compare in the GUI
```

For each file, mergetool first tries the merge itself. A clean result is
validated, written and marked resolved at once. Otherwise the GUI opens on that
file's conflicts. When you click *Write merged file*, Git marks the file
resolved and moves on. Press Ctrl+C in the terminal to leave the conflict as it
is. To make BinaryGit the default (`git mergetool` without `--tool`), run
`git config merge.tool binarygit`, and likewise `diff.tool` for difftool.

To stay in the terminal, change the command to add `--cli`: conflicts are then
asked one by one, as with `binarygit resolve -i`, and difftool prints the
changes:

```bash
git config mergetool.binarygit.cmd "$(git config mergetool.binarygit.cmd) --cli"
```

Both commands only handle formats BinaryGit merges. Text files (JSON and XML
included, unless you set them up with `install --formats`) stay with your usual
tool.

### Rules files

Map locations or categories to a choice. Any other string is used as a
manual value, and a leading `=` makes it a formula:

```json
{
  "Budget!B2": "theirs",
  "Budget!E3": "=SUM(B3:D3)",
  "category:format": "ours",
  "*": "ours"
}
```

The full form allows several criteria at once:

```json
{"rules": [{"category": "formula", "sheet": "Budget", "choice": "theirs"},
           {"choice": "ours"}]}
```

The first matching rule wins. Conflict categories:

`cell_value`, `formula`, `format`, `structure`, `sheet_delete_modify`,
`sheet_rename`, `sheet_add_add`, `sheet_order`, `sheet_visibility`,
`sheet_objects`, `merged_cells`, `conditional_format`, `data_validation`, `hyperlink`, `autofilter`,
`row_col`, `protection`, `defined_name`, `workbook_metadata`, `part`,
`unsupported`, `binary`.

### Merging files outside a repository

```bash
binarygit merge base.xlsx mine.xlsx theirs.xlsx -o merged.xlsx --rules rules.json --report merge.json
```

## 5. What merges automatically

| Situation | Result |
|---|---|
| Different cells changed | Merged |
| Same cell: value on one side, formatting on the other | Merged (both applied) |
| Same cell, same new value on both sides | Merged |
| Rows/columns inserted or deleted on one side, cells edited on the other | Merged; edits are moved and their formula references adjusted |
| Rows/columns inserted or deleted on *both* sides, at different places | Merged into one layout; every edit, formula, named range, conditional format, validation, merged range, hyperlink, autofilter and table range is moved accordingly |
| Hyperlinks added on both sides (different cells) | Merged |
| Charts/images added on both sides (even with the same internal file names) | Both kept |
| Sheet renamed on one side, formulas referencing it added on the other | Merged; formulas rewritten to the new name |
| Sheet added on one side / deleted (unmodified) on the other | Merged |
| Sheet added on both sides with the same name | Contents merged cell by cell |
| Named ranges, CF, DV, merged cells added on different ranges | Merged |
| Chart/image/macro changed on one side only | Merged (part taken from that side) |
| Drawing changed on both sides (a chart moved on one, a picture added or another shape edited on the other) | Merged shape by shape; shapes added on both sides with the same id are renumbered |
| Chart changed on both sides (title on one, series or legend on the other) | Merged element by element; the values Excel caches in a chart never conflict |
| Threaded comments added, edited or answered on both sides | Merged comment by comment (and the list of people) |
| Same cell changed differently | **Conflict** |
| Same shape moved or edited differently; same chart setting or comment changed differently | **Conflict** for that shape / setting / comment |
| Row deleted on one side, cell in it modified on the other | **Conflict** |
| Rows/columns inserted at the same place on both sides with different content | **Conflict** (choose a whole sheet) |
| Sheet deleted on one side, modified on the other | **Conflict** |
| Sheet renamed differently / reordered differently | **Conflict** |
| Same binary part (e.g. macros) changed on both sides | **Conflict** |
| Theirs added external links / pivot caches / workbook relationships | **Conflict** (`unsupported`) |

**Other formats**

| Format | Merges automatically | Conflict |
|---|---|---|
| Word | Different paragraphs, table cells, headers/footers, footnotes or styles edited; different words of the same paragraph edited (or text on one side, formatting on the other); paragraphs or images inserted at different places (image files are carried over and renamed if both branches used the same name) | The same words of a paragraph edited differently (choose a side or type the text); a paragraph deleted on one side and edited on the other; different paragraphs inserted at the same place (*Keep both* available) |
| PowerPoint | Different slides edited; slides added on both sides (ids renumbered); different shapes or text boxes on the same slide; different words of the same paragraph; a slide removed on one side and untouched on the other | The same words of a paragraph, or the same shape, changed differently; a slide removed on one side and edited on the other (keeping it brings its speaker notes back) |
| SQLite | Different rows, or different columns of the same row; rows added on both sides with different keys; indexes / views added | Same cell changed differently; a row added on both sides with the same key; deleted vs. changed row; a table whose definition changed on one side while its rows changed on the other; a change that would break a `UNIQUE` / `CHECK` constraint |
| JSON | Different keys; items of arrays of objects with `id` / `key` / `name` fields; different keys added at the same place | Same value changed differently (manual JSON allowed); removed vs. changed; different items inserted at the same position (*Keep both*) |
| XML | Different elements, attributes or texts; items with different `Include` / `id` / `name` added at the same place | Same attribute or text changed differently; removed vs. changed element |
| Parquet | Different rows or cells; rows added or deleted; a column added / removed / retyped on one side. Rows are matched by a key column such as `id`, or by content when there is none | Same cell changed differently; deleted vs. changed row; both sides changed the columns differently (choose a version) |
| YAML / TOML | Different keys or list items, like JSON; comments, quoting and every untouched line of ours stay exactly as they were | Same value changed differently (manual value allowed); removed vs. changed |
| LibreOffice (`.odt`, `.ods`, `.odp`) | Different paragraphs, cells, slides, styles; different words of the same paragraph (a word made bold on one side, text added on the other); rows or columns inserted or deleted on one side while the other edits cells or adds formulas - the edits move with the rows and formulas are adjusted, as in Excel; pictures added on both sides. Renumbered automatic styles, save-time fields, list ids and shape positions that LibreOffice changes on every save are not changes | The same words or cell changed differently (typed text or value allowed); rows inserted by both sides at the same place; the same picture file changed on both sides |
| Images | One side unchanged | Changed on both sides (choose a version) |

Word, PowerPoint and XML results keep everything BinaryGit does not interpret
(unknown elements, extensions, namespace prefixes and declarations, comments,
the XML declaration); a part that had to be merged is rewritten with
double-quoted attributes. Merged JSON keeps the file's indentation, key order,
one-line arrays/objects, escaping and number spelling (`1.50` stays `1.50`). SQLite results pass `PRAGMA integrity_check` and are
compared row by row with the merge plan before anything is written.

## 6. Team workflow

**Pre-commit check.** `binarygit install --hook` adds a pre-commit hook that runs
`binarygit lint --staged` on the files being committed. It always checks Excel,
Word, PowerPoint and SQLite files. JSON, XML and CSV files are checked only
where `.gitattributes` assigns them to BinaryGit (`binarygit install --formats
json,xml,csv`), so other text files in the repository, such as `tsconfig.json`
with comments, are left alone. `binarygit lint FILES` checks whatever you name.

| Rule | Severity | Finds |
|---|---|---|
| `broken-reference` | error | `#REF!` in formulas or named ranges (e.g. after deleting rows or sheets) |
| `error-value` | error (`#N/A`: warning) | cells showing `#DIV/0!`, `#NAME?`, `#VALUE!`, `#REF!`, `#NUM!`, `#NULL!` |
| `external-link` | warning | links to other workbooks ("not found" if the file is missing from the repository) |
| `hardcoded-value` | warning | a number typed where its neighbours in the row/column share one formula |
| `formula-replaced` | warning | a formula at HEAD that is now a plain value |
| `tracked-changes` | warning | Word: tracked changes not yet accepted or rejected |
| `review-comments` | warning | Word, PowerPoint: review comments still in the file |
| `broken-link` | error | Word, PowerPoint: a link to a part missing from the file, or to a missing bookmark |
| `integrity` | error | SQLite: `PRAGMA integrity_check` fails |
| `foreign-key` | error | SQLite: rows that violate a foreign key |
| `wal-not-checkpointed` | error | SQLite: a non-empty `-wal` file next to the database holds changes that are not in the committed file |
| `invalid` | error | JSON, XML: does not parse (JSON with comments and trailing commas is accepted) |
| `duplicate-key` | warning | JSON: an object repeats a key |
| `conflict-marker` | error | JSON, XML, CSV: leftover `<<<<<<<` / `>>>>>>>` lines from a merge |
| `ragged-rows` | warning | CSV: rows with a different number of fields than the header |

Errors block the commit (bypass once with `git commit --no-verify`); `--strict`
makes warnings fail too; `--disable RULE` turns a rule off. The hook is never
installed over an existing hook unless you pass `--force`.

**Pull requests.** `binarygit pr-report --base origin/main --head HEAD` prints a
Markdown summary for every changed workbook, document, presentation and
database (change counts, a collapsible table of changes with sheet/cell,
slide/shape or table/row locations, lint findings). JSON, XML and CSV files are
included where `.gitattributes` assigns them to BinaryGit. `examples/github-workflow-workbook-diff.yml` posts it on
every pull request and updates the same comment on later pushes.

**File locking (Git LFS).** When people take turns instead of editing a file at
the same time, nothing has to be merged. `binarygit install --lockable` marks
the files BinaryGit handles `lockable` (Git LFS then keeps them read-only until
you `git lfs lock` them). BinaryGit shows the locks: the **Changes** page marks
each changed file *locked by Bob*, *locked by you* or *lockable*, with **Lock** /
**Unlock** buttons and a warning when you changed a file someone else has locked
(your push would be refused, and your changes will conflict with theirs). The
merge page suggests making a file lockable when it ends up in conflict.
`binarygit locks` prints the same in the terminal. Locks are read from the LFS
server (cached for a minute; the last known list is used when the server cannot
be reached).

**Git LFS.** Workbooks tracked with Git LFS work transparently: keep the
`filter=lfs` line that `git lfs track` writes and run `binarygit install`; the
merge driver reads the real workbooks from LFS and stores the merged result back
in LFS, and `git diff` shows cell-level text.

## 7. Settings file

`~/.binarygit/settings.json` (relocate with the `BINARYGIT_HOME` environment
variable):

| Key | Default | Meaning |
|---|---|---|
| `git_path` | `git` | Git executable |
| `ignore_formatting` | `false` | Hide formatting changes in diffs |
| `ignore_calculated` | `false` | Hide "calculated result changed" for unchanged formulas |
| `show_volatile` | `false` | Show `modified` / `lastModifiedBy` document properties |
| `conflict_output` | `ours` | Working-file content after a conflicting merge: `ours`, or `partial` (all non-conflicting changes applied, conflicts default to ours) |
| `create_backups` | `true` | Back up the working file before writing a resolution |
| `libreoffice_check` | `auto` | Also open every merged workbook in LibreOffice before it can be written: `auto` (when installed), `required` (fail if LibreOffice is missing), `off` |
| `libreoffice_path` | `""` | Path to `soffice` if it is not found automatically |
| `ignore_patterns` | `["~$*"]` | Files hidden from change lists (Excel lock files) |

## 8. Troubleshooting

| Symptom | Fix |
|---|---|
| `git diff` still says "Binary files differ" | Run `binarygit check`; make sure `.gitattributes` contains the pattern and the file isn't marked `binary`/`-diff` by another rule (`git check-attr diff merge -- file.xlsx`). |
| Merge driver not invoked | `git check-attr merge -- file.xlsx` must print `binarygit`. Re-run `binarygit install`. |
| `... is password-protected` | Remove the password in Excel, or resolve with `git checkout --ours/--theirs`. |
| `.xls`/`.xlsb` always conflicts | By design (no safe binary writer). Convert to `.xlsx`, or choose a side. |
| `unsupported` conflict | Theirs changed workbook-level structures (external links, pivot caches). Keep ours, or take theirs' whole file and re-apply your changes. |
| Parquet files only show "Binary content changed" | Install `pyarrow` (`pip install binarygit[parquet]`, or `install.ps1 -WithParquet`). The standalone build leaves it out. |
| A `.db` file is treated as binary | Only SQLite databases are recognised (by their header); other `.db` formats fall back to whole-file handling. |
| JSON / XML merge changed the formatting | A file that only one branch changed is taken byte for byte. A merged JSON file is rewritten with the indentation of its first indented line, so files with mixed indentation are normalised; merged XML uses double-quoted attributes. Report the file if anything else changed. |
| Validation failed | Nothing was written. Check the reported errors (the report export includes them) and report a bug with the three input files if possible. |
