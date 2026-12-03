# BinaryGit architecture

This document explains how BinaryGit is put together, why the key decisions
were made, what the internal data model looks like, how the three-way merge
works, and where its limits are.

## 1. Goals and non-goals

**Goals**

- Make binary files (Excel first) *reviewable* in Git: structured diffs instead
  of "Binary files differ".
- Merge independent changes automatically and **never lose data silently**:
  anything that cannot be combined becomes an explicit conflict.
- Work both as a standalone Git GUI and as a native Git diff/merge driver.
- Keep format logic independent of Git so new formats are plugins.

**Non-goals**

- Recalculating formulas. Cached values are treated as derived data. Merged
  workbooks are flagged `fullCalcOnLoad` so Excel recalculates them on open.
- Executing or analysing VBA. Macros are opaque binary parts and are never
  executed.
- Rewriting history. BinaryGit never commits, rebases or resets on its own.

## 2. Project structure

```
binarygit/
  cli.py                     command-line interface (also the git driver entry point)
  launcher.py                `binarygit gui`: background server without a console, single instance, tray icon
  services/locks.py          Git LFS locks and per-file hints (locked by someone else, lockable, suggest lockable)
  core/
    errors.py                user-facing exception hierarchy
    model.py                 format-agnostic data model: Change, FileDiff, Conflict, MergeSession
    plugin.py                FormatPlugin contract + Capabilities
    registry.py              built-in + entry-point plugin discovery
    opc.py                   hardened ZIP/OPC package reader/writer
    xmlutil.py               safe XML parsing, byte-level splicing, namespace-preserving serializer
    xmltree.py               lossless prefix-literal XML tree (merging Word/PowerPoint/XML parts)
    merge3.py                diff3 over aligned sequences (shared by every structured merge)
  formats/
    excel/
      refs.py                A1 reference helpers
      formula.py             formula reference tokenizer: shift / remap rows+cols / rename sheets
      styles.py              styles.xml model, index-independent style resolution, style import
      model.py               Workbook / Sheet / Cell / RuleSet / DefinedName model
      parser.py              .xlsx/.xlsm -> model
      align.py               row/column alignment (insert/delete detection)
      diff.py                structured diff + viewer payload
      merge.py               three-way merge engine (ExcelMergeSession)
      objects.py             drawings, charts, threaded comments merged object by object
      writer.py              writes the merged package on top of "ours"
      validate.py            output validation
      textconv.py            text rendering for `git diff`
      plugin.py              ExcelPlugin
    ooxml/
      opcmerge.py            part-level three-way merge of Open XML packages, rId renumbering, validation
      word.py                Word: paragraph-level diff/merge profile, text extraction
      powerpoint.py          PowerPoint: slides by sldId, shapes by id, slide presence, id renumbering
      common.py              shared session base (LibreOffice check), document-properties profile
    treemerge.py             element-tree three-way merge with per-format profiles
    docview.py               side-by-side "document" view payload (aligned rows, word segments)
    json_plugin.py           JSON: value merge, layout-preserving writer
    xml_plugin.py            generic XML diff/merge
    sqlite_plugin.py         SQLite: schema/row diff, row-level merge replayed on ours
    parquet_plugin.py        Parquet (pyarrow): schema/row diff, keyed row/cell merge, rewrite with ours' settings
    yamltoml.py              YAML / TOML: JSON-engine merge applied to ours' round-trip document, untouched lines kept
    odf.py                   OpenDocument (.odt/.ods/.odp): automatic styles renamed by content, tree merge
    odfwords.py              one ODF paragraph changed on both branches merged word by word (spans, links, fields)
    odsgrid.py               .ods sheets merged on aligned grids (Excel's row/column alignment), formulas translated
    image_plugin.py          images (Pillow): size/format/mode and changed-pixel diff, side choice on merge
    tablediff.py             keyed-table diff + grid payload (SQLite, Parquet)
    grid.py                  generic value-grid diff/merge (CSV, legacy readers)
    csv_plugin.py            CSV/TSV: diff + cell-level merge
    legacy_excel.py          .xls (xlrd) / .xlsb (pyxlsb): read-only diff, merge refused
    opaque.py                fallback: hash diff, merge only when one side is unchanged
  git/
    repo.py                  Git CLI wrapper (status, revisions, history, stages, guarded mutations)
    driver.py                merge-driver and textconv entry points
    install.py               git config / .gitattributes installer (format groups)
  services/
    workspace.py             repository summary, revision diffs, comparisons
    cellhistory.py           history of one cell across commits
    sessions.py              merge-session manager and the safe apply pipeline
    report.py                diff/merge report export (HTML, Markdown, CSV, JSON)
    settings.py              user settings (~/.binarygit/settings.json)
    lint.py, lintformats.py  file checks (Excel; Word, PowerPoint, SQLite, JSON, XML, CSV) and the pre-commit hook
    prreport.py              Markdown change report for pull requests (all supported formats)
    mergetool.py             git mergetool / difftool: merge, then resolve in the GUI (or terminal) and wait
  server/
    app.py                   FastAPI REST API, WebSocket job channel, static GUI
    static/                  built frontend (generated by `npm run build`)
frontend/                    React + TypeScript single-page app
tests/                       pytest suite (unit tests + real Git repositories)
examples/                    gitattributes / gitconfig samples, demo repository generator
scripts/                     per-user installers (install.ps1, install.sh)
tools/                       corpus generator + harnesses, UI check, benchmark, standalone build (build_exe.py)
```

The layers map onto the requested components:

| Component | Module(s) |
|---|---|
| Git integration layer | `git/repo.py`, `git/driver.py`, `git/install.py` |
| Binary format detection | `core/registry.py`, `core/opc.py` (`sniff`), each plugin's `detect` |
| File parsing | `formats/excel/parser.py`, `styles.py`, `formula.py` |
| Structured diff engine | `formats/excel/align.py`, `diff.py`, `formats/grid.py` |
| Three-way merge engine | `formats/excel/merge.py`, `writer.py` |
| Conflict detection | `merge.py` (conflict creation during the merge) |
| Conflict resolution | `core/model.py` (`MergeSession.resolve*`), `services/sessions.py` |
| Visualization | `server/app.py` + `frontend/` |
| Reporting | `services/report.py` |
| Plugin system | `core/plugin.py`, `core/registry.py` |

Format plugins never import from `git/` or `services/`. The Git layer only
hands them bytes.

## 3. Key decisions

### 3.1 Direct OOXML instead of openpyxl for merging

openpyxl is excellent for reading cell data, but loading and saving a
workbook drops anything it doesn't model: charts, images, slicers, pivot
caches, form controls, many `extLst` extensions, and unknown namespaces.
A merge tool built on it would silently destroy data.

BinaryGit therefore:

1. Parses the package itself (zipfile + ElementTree) into its own model.
2. Writes the merged result **on top of ours' package**. Every part is copied
   verbatim unless the merge changed it.
3. Rewrites changed XML parts by *splicing*. Only the elements BinaryGit models
   (`sheetData`, `cols`, `mergeCells`, `conditionalFormatting`,
   `dataValidations`, `sheetProtection`, `dimension`; in `workbook.xml`:
   `sheets`, `definedNames`, `calcPr`, `workbookPr`, `workbookProtection`) are
   replaced at the byte level (`xmlutil.splice_children`). Namespace
   declarations, `mc:Ignorable`, `extLst` and unknown elements stay
   byte-identical. A naive re-serialisation would rename prefixes and break
   `mc:Ignorable`, which makes Excel report the file as corrupt.
4. Merges every part it does not interpret (charts, drawings, media,
   `vbaProject.bin`, pivots, themes, external links) three-way at the part
   level. Parts that store cell coordinates are first moved into the output
   coordinates (`excel/anchors.py`): drawing anchors (following `editAs`:
   twoCell moves and resizes, oneCell moves, absolute stays), chart series
   formulas (also follow sheet renames), and cell notes with their VML
   shapes. So a chart added on one branch lands where the other branch's
   inserted rows pushed its cells. Cell notes are merged note by note
   (`excel/comments.py`); the same note changed differently on both branches
   is a `comment` conflict. Drawings, charts, threaded comments and the
   people list changed on *both* branches are merged as XML trees object by
   object (`excel/objects.py`): shapes by id (theirs' colliding new ids are
   renumbered), chart series by `c:idx` (cached values ignored), comments by
   GUID; relationship ids are compared by target and renumbered on writing.

openpyxl is still used, but only to generate test fixtures and as an
**independent second reader** during validation.

### 3.2 Git CLI instead of GitPython

The `git` executable (configurable path) is called directly:

- behaviour matches what the user sees in the terminal (their config, hooks
  and LFS);
- it avoids a heavy dependency;
- merge stages (`:1:`, `:2:`, `:3:`) and `ls-files -u` are first-class.

Git LFS pointers are smudged transparently when reading blobs.

### 3.3 Facet-based cell comparison

Every cell is compared on two independent facets:

- **content**: value or formula. For formula cells, only the formula counts;
  the cached result is derived data.
- **style**: the *resolved* format (`font.b`, `fill.patternFill.fgColor.rgb`,
  `numFmt`, ...). It is index-independent, so two workbooks with different
  `styles.xml` layouts still compare correctly.

This lets "ours changed the value, theirs made it bold" merge cleanly.

### 3.4 Structural alignment

Inserting a row shifts every cell below it. `align.py` aligns rows and
columns with a longest-matching-subsequence algorithm over signatures in
which formula references are masked, so shifted formulas still match. It
pairs edited rows inside changed blocks by similarity, and is deliberately
conservative: if fewer than 60% of non-empty rows match, it falls back to
positional alignment. Appending rows at the end is not treated as a
structural change, so two branches that both append data still merge cell
by cell.

### 3.5 Safety first

- Analysis is read-only. Inputs are never modified.
- Archives: zip-bomb limits (size, ratio, entry count), path-traversal and
  absolute-path rejection, encrypted-entry detection, duplicate-name
  rejection.
- XML: any DTD or entity declaration is refused (blocks XXE and
  billion-laughs; OOXML never needs one).
- Password-protected workbooks (CFB `EncryptedPackage`) and corrupt files
  produce clear errors.
- Repository paths are validated against traversal and `.git` access.
- Mutating Git operations require an explicit `confirm=True`.
- The REST API listens on 127.0.0.1. It rejects non-local `Host` headers
  (DNS rebinding) and requires an `X-BinaryGit: 1` header on every mutating
  request (cross-site request forgery).

## 4. Internal data model

### 4.1 Format-agnostic model (`core/model.py`)

```text
Change
  kind        cell_added | cell_deleted | value_changed | formula_changed | formula_to_value |
              value_to_formula | calculated_value_changed | cell_format | number_format |
              row_inserted | row_deleted | column_inserted | column_deleted | row_hidden |
              column_hidden | row_format | column_format | merged_cells | conditional_format |
              data_validation | table | sheet_protection | sheet_objects | sheet_added |
              sheet_deleted | sheet_renamed | sheet_order | sheet_visibility | defined_name |
              workbook_metadata | document_property | part_added | part_removed | part_modified
  category    added | deleted | modified | formula | format | structure | metadata   (drives UI colour)
  scope       workbook | sheet | row | column | cell | part | file
  sheet, ref  location (ref is in the NEW version; detail.old_ref when the cell moved)
  old, new    display values
  detail      kind-specific data (property deltas, cross-sheet references, ...)

FileDiff     path, format, labels, changes[], warnings[], view (plugin-specific viewer payload)

Conflict
  category    cell_value | formula | format | structure | sheet_delete_modify | sheet_rename |
              sheet_add_add | sheet_order | sheet_visibility | sheet_objects | merged_cells |
              conditional_format | data_validation | row_col | protection | defined_name |
              workbook_metadata | part | unsupported | binary
  base, ours, theirs   display values for the comparison table
  options     subset of ours | theirs | base | manual
  resolution, manual_value
  apply()     internal closure that mutates the merge plan

MergeSession conflicts[], notes[] (automatic decisions, for the report), warnings[],
             resolve / resolve_category / resolve_all / use_whole_file,
             build_output(), validate() -> ValidationReport
```

### 4.2 Excel model (`formats/excel/model.py`)

```text
Workbook   package, fmt (xlsx|xlsm|...), sheets[], names{(name, scope) -> DefinedName},
           wb_props, wb_protection, calc_props, core_props, styles (StyleSheet), sst,
           wb_skeleton (hash of unmodelled workbook structures), opaque_parts{path -> sha1}, features
Sheet      name, sheet_id, kind, state, cells{(row, col) -> Cell}, merged{ranges},
           cond_formats{sqref -> RuleSet}, validations{sqref -> RuleSet},
           rows{r -> attrs}, cols{c -> attrs}, protection, tables[], raw XML,
           skeleton (hash of the sheet XML minus modelled elements), rels
Cell       value, vtype, vraw, formula, fkind (normal|array|dataTable), rich text element,
           style index, src (owning workbook), style_src, origin (o|t|b|m after merging)
```

Shared formulas are expanded per cell on load. Each object keeps a
reference to the workbook it came from. When the writer emits a cell that
came from theirs, it imports the cell's style (and any rich-text shared
string or CF differential format) into ours' `styles.xml` / `sharedStrings.xml`,
deduplicating against existing entries.

## 5. The merge algorithm

```text
merge(base, ours, theirs):
  1. parse the three packages (base may be absent: add/add)
  2. match sheets base<->ours and base<->theirs:
       exact name -> else sheetId + content similarity (>= 50% Jaccard) => rename
     build triples (key, base?, ours?, theirs?); sheets added on both sides with the same
     name are paired against an empty base sheet
  3. for each worksheet triple: align rows/cols base->ours and base->theirs and build a combined
     output layout per axis (like a three-way line merge: base rows in order, each side's inserted
     rows in the gap where they were inserted, deletions from either side applied). Every version
     gets its own map into the output; insertions at the same gap conflict unless identical
     (formats/excel/space.py)
  4. for each triple:
       existence:  deleted+unchanged -> delete; deleted+modified -> sheet_delete_modify conflict
       name/state: scalar three-way
       cells:      for every base-anchored position p:
                     o = ours[map_o(p)], t = theirs[map_t(p)]
                     content: compare each side with base *projected into that side's space*
                              (formulas re-pointed through that side's row/col shifts and renames)
                     style:   compare resolved style keys
                     per facet: unchanged on one side -> take other; equal -> take; else conflict
                     if T deleted p's row/col but the other side changed p -> structure conflict
                   cells in rows/cols inserted by T are taken as they are
       rows/cols attributes, merged ranges, conditional formats, data validations,
       protection: keyed three-way (with structure on one side: changes from the other side -> conflict)
       skeleton (drawings, hyperlinks, page setup, filters, extLst): take the side that changed it;
                 both changed -> sheet_objects conflict
  5. workbook: sheet order (three-way on the relative order of common sheets, then insert
     added sheets after their predecessor), defined names (values projected like formulas),
     workbook/calc/document properties per attribute (volatile timestamps ignored),
     unmodelled workbook structures (external refs, pivot caches): theirs-only change ->
     "unsupported" conflict, never silently dropped
  6. opaque parts: three-way by path on SHA-1; both changed -> part conflict
  7. once every conflict is resolved: write on top of ours; formulas from a side are rewritten
     into output space (other side's row/col shifts, final sheet names); calcChain removed;
     fullCalcOnLoad=1; content types and relationships rebuilt; a reference-integrity pass
     restores any part still referenced; validate
```

**Validation** (`validate.py`, run before anything is written to the working tree):

- the ZIP is readable;
- every XML part is well-formed;
- every part has a content type;
- every internal relationship resolves;
- the workbook re-parses;
- the sheet list matches the plan;
- every cell value and formula matches the plan;
- merged ranges match;
- features (charts, images, macros, tables, pivots, ...) present in the inputs
  were not lost unless deliberately deleted;
- openpyxl can open the file;
- optionally, LibreOffice opens and recalculates the file (`formats/excel/external.py`): constant values must match the plan, and formulas that newly evaluate to an error (`#REF!`, `#NAME?`, ...) are reported as warnings.

Array formulas are merged as **one unit** per range (overlapping ranges from base/ours/theirs are combined): unchanged on one side, take the other; changed on both, one conflict for the whole range.

**Git driver protocol**: exit 0 only for a validated clean merge. Conflicts
leave `%A` as ours (or a partial merge, with `conflict_output=partial`) and
exit 1, with a JSON report in `.git/binarygit/conflicts/`. Internal errors
exit 2. Git treats any non-zero exit as a conflict, so nothing is
auto-committed.

**Applying a resolution** (`services/sessions.py`):

1. build the output;
2. validate it;
3. require explicit confirmation;
4. check that the index stages still match the analysed ones;
5. back up the working file to `.git/binarygit/backups/<timestamp>/`;
6. write atomically (temporary file, then rename) and verify the bytes;
7. `git add` only when the user also asked to mark the file resolved;
8. write an audit log of every decision to `.git/binarygit/resolutions/`.

### 5.1 Structured formats (Word, PowerPoint, JSON, XML, SQLite)

All of them share one idea: align, then diff3.

- `core/merge3.py` aligns base→ours and base→theirs with `SequenceMatcher`
  over an identity *key* (an `id` field, `w14:paraId`, a shape id, `Include`
  …, falling back to the canonical content) and pairs edited items inside
  replaced blocks by similarity. Items aligned on all three sides are
  *anchors* and are merged recursively; the regions between anchors follow
  diff3 rules (one side changed → take it, both changed → conflict). Two
  refinements avoid needless conflicts: different insertions of identified
  items at the same place are kept both (ours first), and a clashing region
  with the same number of compatible items on all sides is merged position by
  position. Conflicts own a *slot* (the output items of their region), so a
  decision only swaps that slot.
- `core/xmltree.py` parses XML with expat *without* namespace processing, so
  prefixes, declarations (including ones only `mc:Ignorable` refers to),
  comments and the prolog survive; DTD internal subsets and entity
  declarations are refused. `formats/treemerge.py` merges element trees
  (attributes and texts one by one, children with `merge_seq`) under a
  *profile* per vocabulary: Word ignores `w:rsid*` and proofing marks, treats
  paragraphs as units (with typed text as a manual option) and matches them
  by `w14:paraId`; PowerPoint matches shapes by `cNvPr/@id`. When both
  branches added a shape with the same id, theirs' copy is renumbered while
  writing, together with theirs' references to it (`p:spTgt`, `p:bldP`,
  `a:stCxn`/`a:endCxn`); ours' ids never change. A paragraph changed on both
  branches goes to `formats/ooxml/runmerge.py`: it becomes a list of tokens
  (each word and space with its run formatting; tabs, breaks, fields,
  hyperlinks and images as single tokens), the three lists are merged with
  `merge_seq`, and the paragraph is rebuilt with one run per stretch of equal
  formatting. How Word happened to split runs does not matter. An embedded
  object changed on both branches (a text box) is merged recursively with the
  same profile. Overlapping edits fall back to a paragraph conflict.
- `formats/ooxml/opcmerge.py` merges packages part by part. Parts get
  *canonical names* first — PowerPoint renames `slideN.xml` by position on
  every save, so slides are matched by `sldId`; media files are matched by
  content. A part changed on one side is taken with its relationships; a part
  changed on both is tree-merged. Content that comes from theirs (or base)
  keeps working because its `r:id` / `r:embed` values are renumbered against
  the output relationships *while writing* (a serializer hook — the merged
  tree is never mutated, so decisions can be changed and rebuilt). Slide
  presence is merged three-way on the slide list, kept slides keep their
  speaker notes, and the slide list is rebuilt to match the slides written.
- JSON is merged as values (objects by key, arrays by `merge_seq`); the writer
  re-creates the source layout (indent unit, separators, one-line containers,
  escaping, number spelling, final newline, CRLF, BOM).
- SQLite rows are keyed by primary key (`rowid` otherwise). The merge is a
  list of operations replayed on an in-memory copy of ours; each operation is
  tried in a savepoint first, and one that violates a constraint becomes a
  conflict. Triggers are suspended during the replay (their effects are
  already part of theirs' rows) and recreated afterwards. Validation runs
  `integrity_check`, re-reads every table and compares it with a pure Python
  model of the plan.

## 6. Technical limitations

| Area | Limitation | Behaviour |
|---|---|---|
| Word / PowerPoint | A paragraph changed on both branches is merged word by word | Edits that touch the same or adjacent words conflict; a paragraph property (alignment, style) changed on both sides conflicts; tracked changes and comments are carried as content, not interpreted |
| Word / PowerPoint | Part names other than slides and media are matched by path | Headers/footers renumbered between versions would be compared by name |
| PowerPoint | Animations (`p:timing`) are merged as a whole | Animations changed on both branches of the same slide conflict. When a shape theirs added gets a new id, theirs' animation targets, build steps and connector ends follow it |
| JSON / XML | Merged files are re-serialised | JSON keeps the first indentation unit (mixed indentation is normalised); XML attributes are written with double quotes |
| SQLite | Up to 2 million rows; no common ancestor → no row merge | Bigger databases are compared as whole files; without a base the merge is refused |
| Parquet | Up to 500,000 rows | Without a key column rows are matched by content: a one-column row that changed is a removal plus an addition. Different schema changes on both sides: a merge takes one side or asks. The merged file is rewritten (ours' codec, row-group size and schema metadata), so its bytes differ from both sides |
| YAML / TOML | Round-trip libraries are optional extras | Without `ruamel.yaml` / `tomlkit` the merge is refused (diffs still work). Anchors and aliases are merged as plain values; a key renamed on one side is a removal plus an addition |
| LibreOffice | Paragraphs merge word by word; spreadsheet cells merge on aligned rows and columns | Overlapping word edits conflict. Rows (or columns) inserted by both branches at the same place conflict. Sheets with row groups, header rows or column groups use the element merge (no alignment). Named ranges, validations and conditional formats are not moved with rows the other branch inserted. Formula cells whose results ours and theirs computed differently are written without a cached result (LibreOffice calculates them on opening; other readers see no value) |
| Images | Pixels are not merged | A merge takes the changed side or asks; animated images are compared by their first frame |
| openpyxl-free writing | Only modelled sheet elements are merged at element level | Unmodelled sheet content (drawing anchors, page setup, x14 extensions) is merged as a whole per sheet ("skeleton"); both sides changed -> `sheet_objects` conflict. Hyperlinks and autofilters are modelled individually |
| Part paths | Parts are matched by path | Parts *added* on both sides at the same path are kept as two parts (theirs renamed, references redirected). An existing part changed on both sides is a `part` conflict |
| Tables | Table definitions merge column by column (`excel/tables.py`) | Ranges move with rows/columns inserted on either side and are merged corner by corner (extended on one branch, widened on the other: both). Columns added at the same place on both branches, or two columns with the same name, are a `part` conflict |
| Structure | Rows/columns inserted at the *same* place on both sides | `structure` conflict for that sheet (choose a whole sheet) unless the insertions are identical. Objects anchored to cells move with the rows; drawings and charts changed on both branches are merged object by object (the same shape or chart setting changed differently is a conflict); pivot-cache source ranges are not moved |
| Workbook relationships | External links, pivot caches, connections, VBA project relationships added by theirs | Reported as an `unsupported` conflict (keep ours or take theirs' whole file) |
| Cached values | Formula results are not recalculated | `fullCalcOnLoad` makes Excel recalculate on open |
| .xls / .xlsb | No safe binary writer | Value-only diff; merge refused (conflict) |
| Encrypted workbooks | Need the password | Clear error, no processing |
| Performance | Pure Python; work is skipped rather than parallelised | Sheet cells are parsed only when needed, so sheets identical in every version cost almost nothing: a 4-sheet, 960,000-cell workbook with one sheet changed merges and validates in about 19 s (69 s before), most of it parsing the changed sheet three times. The independent openpyxl read runs in a second process and only reads changed sheets. Cell history parses only the followed sheet, skips versions where it is unchanged, reads single cells straight from the XML and keeps row/column alignments in `.git/binarygit/cache` (30 commits of a 160,000-cell workbook: 38 s before, 6 s first run, 1.6 s afterwards). Word documents with ~400,000 XML elements merge in about 3 s |

## 7. Implementation roadmap (status)

| Phase | Content | Status |
|---|---|---|
| 1 | Requirements, architecture, data model, merge algorithm | Done (this document) |
| 2 | Git integration (status, revisions, history, stages, guarded mutations, LFS) | Done |
| 3 | Excel parsing + structured diff (cells, formulas, formats, structure, CF, DV, names, tables, protection, parts) | Done |
| 4 | Three-way merge + conflict detection | Done |
| 5 | Conflict resolution (per conflict, per category, manual value/formula, whole file, rules files) | Done |
| 6 | UI (React + TypeScript) and REST/WebSocket API | Done |
| 7 | Git diff/merge drivers + installer | Done |
| 8 | Tests (unit + real Git repositories), docs, packaging, demo repositories | Done |
| 9 | Word, PowerPoint, JSON, XML, SQLite, Parquet plugins; cell history; installers and standalone builds | Done |
| 10 | Generated corpus in CI; charts, images and notes that move with rows; word-level Word/PowerPoint paragraph merge; table merge by column; git mergetool / difftool; checks and PR reports for every format; lazy sheet parsing and faster cell history | Done |
| 11 | Windows installer (Inno Setup), code signing and PyPI publishing in the release workflow | Done |
| 12 | YAML / TOML, LibreOffice formats, Parquet row merge, image diff | Done |
| 13 | Word-level merge for LibreOffice paragraphs and table cells; row and column alignment for .ods with formula translation; LibreOffice-driven .ods regression harness | Done |
| 14 | Drawings, charts and threaded comments merged object by object; Parquet without a key column matched by content | Done |
| 15 | Merged-result preview for every format (result diffed against ours / theirs / base); windowless launcher with tray icon, single instance and quit | Done |
| 16 | Git LFS locking hints (Changes page, merge page, `binarygit locks`, `install --lockable`); Debian package and Homebrew formula; VS Code extension (`vscode/`) | Done |
| Next | Backlog: CI status from the command line, signed installer and PyPI publishing (need the maintainers' accounts and certificate). Parsing sheets in worker processes was measured and rejected: rebuilding the parsed cells in the main process costs half as much as parsing them, so three versions of one sheet would gain under 10% | Planned |

## 8. Writing a plugin

```python
from binarygit.core.plugin import FormatPlugin, Capabilities
from binarygit.core.model import FileDiff, Change, CAT_MODIFIED

class YamlPlugin(FormatPlugin):
    name = "yaml"
    label = "YAML"
    extensions = (".yaml", ".yml")
    capabilities = Capabilities(diff=True, merge=False, textconv=True, visual="document")

    def diff(self, old, new, path="", old_label="old", new_label="new", options=None) -> FileDiff:
        ...

    def textconv(self, data, path=""):
        ...
```

Register it in your package's `pyproject.toml`:

```toml
[project.entry-points."binarygit.plugins"]
yaml = "my_package.plugin:YamlPlugin"
```

A tree-shaped format can reuse the shared engine: `core/merge3.merge_seq`
for ordered collections, `formats/treemerge.TreeMerger` with a `Profile`
subclass for XML vocabularies, and `formats/docview.aligned_rows` to build the
side-by-side view (`view = {"kind": "document", "sections": [...]}`).

A plugin that cannot merge safely must say so: set
`capabilities.merge = False`, or raise `UnsupportedFormatError` from
`merge`. The driver then reports a conflict instead of guessing.
