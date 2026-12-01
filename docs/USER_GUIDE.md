# BinaryGit user guide

## 1. Setting up a repository

```bash
binarygit install             # this repository: .git/config + .gitattributes
binarygit install --global    # every repository: ~/.gitconfig + global attributes file
binarygit check               # show what is configured and which formats are supported
```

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

## 3. The GUI

Start it with `binarygit serve` (add `--repo PATH` to open a repository
directly). It only listens on 127.0.0.1.

| Page | What it does |
|---|---|
| **Dashboard** | Open a repository (or pick a recent one). Shows branch, merge-in-progress banner, uncommitted and conflicted files, recent commits touching binary files. Also compares any two files you upload. |
| **Changes** | Modified/added/deleted/renamed files with type, staged state and conflict status. Stage, unstage, restore (asks for confirmation) or open the diff. *Compare revisions* lists the files changed between any two branches, commits, `INDEX` or `WORKTREE`. |
| **Diff Viewer** | Sheet tabs; side-by-side spreadsheet grids aligned row by row, so inserted/deleted rows line up. Colours: green = added, red = deleted, yellow = modified value, blue = formula change, purple = formatting. Filter by category, search a cell reference or value, jump to next/previous change, inspect old/new value, formula and formatting deltas, toggle formula display, export HTML/CSV/JSON/Markdown reports. Merged cells are drawn as merged; range-level changes (conditional formats, validations, tables, hyperlinks, autofilter) are outlined with dashed boxes. |
| **Merge Conflicts** | Every conflicted file with conflict counts per category and how much was merged automatically. Opening a file shows each conflict as a Base / Ours / Theirs table with a three-way mini grid around the cell. Choose *ours*, *theirs*, *base* or *manual* (a value, or a formula starting with `=`), or resolve a whole category at once. *Validate* runs the full output validation; *Write resolved file* asks for confirmation, makes a backup and can also mark the file resolved (`git add`). The header says what *ours*/*theirs* mean for the running operation (merge, rebase, cherry-pick, revert; note that a rebase swaps them). **Preview merged result** shows the workbook as it will be written, coloured by origin, updating with every decision. Decisions are saved as you go (`.git/binarygit/sessions/`) and restored if you come back later or the server restarts; **Undo** reverts the last action, **Clear** un-resolves one conflict. After writing and staging, **Continue merge/rebase/cherry-pick** (or **Abort**) finishes the operation after a confirmation. |
| **Branches** | Local (and optionally remote) branches. *Compare* lists the files that differ; *Merge…* first shows a **merge preview** — every binary file changed on both branches is merged in memory, so you see “clean” or “N conflicts” per workbook before anything changes — then merges after a confirmation; *Switch* changes branch after a confirmation. |
| **History** | Commit history of a file (following renames). Compare any two versions, or a version with the working tree. |
| **Settings** | Git executable, diff defaults (ignore formatting, hide recalculated values, show volatile metadata), merge preferences (working-file content on conflict, backups), ignore patterns, supported formats and driver status. |

## 4. Resolving conflicts

When `git merge` stops with `CONFLICT (content): Merge conflict in book.xlsx`:

1. Your working file is still **ours**. Git keeps base/ours/theirs in the
   index stages. A JSON report is in `.git/binarygit/conflicts/book.xlsx.json`.
2. Resolve with any of the following:
   - **GUI**: *Merge Conflicts* page.
   - **Interactive CLI**: `binarygit resolve book.xlsx -i`.
   - **Rules file**: `binarygit resolve book.xlsx --rules rules.json`.
   - **One side entirely**: `binarygit resolve book.xlsx --take theirs`.
3. Write the result: `--confirm` writes it (after validation and a backup);
   add `--stage` to also run `git add`.
4. Finish the merge with `git commit` as usual.

Nothing is written and nothing is staged without `--confirm` (CLI) or the
confirmation dialog (GUI).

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
| Same cell changed differently | **Conflict** |
| Row deleted on one side, cell in it modified on the other | **Conflict** |
| Rows/columns inserted at the same place on both sides with different content | **Conflict** (choose a whole sheet) |
| Sheet deleted on one side, modified on the other | **Conflict** |
| Sheet renamed differently / reordered differently | **Conflict** |
| Same binary part (e.g. macros) changed on both sides | **Conflict** |
| Theirs added external links / pivot caches / workbook relationships | **Conflict** (`unsupported`) |

## 6. Team workflow

**Pre-commit check.** `binarygit install --hook` adds a pre-commit hook that runs
`binarygit lint --staged` on the workbooks being committed:

| Rule | Severity | Finds |
|---|---|---|
| `broken-reference` | error | `#REF!` in formulas or named ranges (e.g. after deleting rows or sheets) |
| `error-value` | error (`#N/A`: warning) | cells showing `#DIV/0!`, `#NAME?`, `#VALUE!`, `#REF!`, `#NUM!`, `#NULL!` |
| `external-link` | warning | links to other workbooks ("not found" if the file is missing from the repository) |
| `hardcoded-value` | warning | a number typed where its neighbours in the row/column share one formula |
| `formula-replaced` | warning | a formula at HEAD that is now a plain value |

Errors block the commit (bypass once with `git commit --no-verify`); `--strict`
makes warnings fail too; `--disable RULE` turns a rule off. The hook is never
installed over an existing hook unless you pass `--force`.

**Pull requests.** `binarygit pr-report --base origin/main --head HEAD` prints a
Markdown summary (change counts per workbook, a collapsible table of cell
changes, lint findings). `examples/github-workflow-workbook-diff.yml` posts it on
every pull request and updates the same comment on later pushes.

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
| Validation failed | Nothing was written. Check the reported errors (the report export includes them) and report a bug with the three input files if possible. |
