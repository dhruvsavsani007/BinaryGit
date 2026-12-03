# BinaryGit for VS Code

Resolve Git conflicts in Excel, Word, PowerPoint, LibreOffice, SQLite, Parquet
and image files without leaving VS Code. BinaryGit merges these files cell by
cell, paragraph by paragraph and slide by slide; this extension opens its merge
and diff views for the file you are looking at.

## What it adds

| Where | Command |
|---|---|
| Explorer, editor tab and Source Control context menus of a supported file | **Resolve Conflicts in BinaryGit**, **Compare with HEAD in BinaryGit**, **File History in BinaryGit** |
| Source Control, *Merge Changes* group | **Resolve Conflicts in BinaryGit** (also as an inline button) |
| Status bar | *N BinaryGit conflicts* while a merge, rebase or cherry-pick stops on such files - click to pick one |
| Command palette | **BinaryGit: Open BinaryGit**, **BinaryGit: Show Conflicted Files** |

When a merge stops on a workbook or document, the extension offers once to
resolve it in BinaryGit.

## Requirements

BinaryGit itself (version 0.3 or later): the Windows installer, or
`pipx install binarygit`. The extension starts it in the background
(`binarygit gui --no-browser`) and reuses a BinaryGit that is already running
for your user. Set up the Git drivers once with `binarygit install --global`
so Git merges independent changes automatically and only real conflicts are
left for this view.

## Settings

| Setting | Default | |
|---|---|---|
| `binarygit.command` | `binarygit` | Full path to `binarygit` / `binarygit.exe` when it is not on PATH |
| `binarygit.openIn` | `vscode` | `vscode` (Simple Browser beside the editor), `browser` (your web browser) or `clipboard` (copy the link) |
| `binarygit.watchConflicts` | `true` | Status bar item and the offer to resolve conflicted files |

BinaryGit only listens on `127.0.0.1`; nothing leaves your machine.
