"""Checks for the formats other than Excel ("binarygit lint").

Word / PowerPoint
  tracked-changes    (warning)  unaccepted tracked changes (insertions, deletions, moves)
  review-comments    (warning)  review comments are still in the file
  broken-link        (error)    a relationship points at a part that is missing from the
                                package, or an internal hyperlink at a missing bookmark / slide
SQLite
  integrity          (error)    PRAGMA integrity_check reports a problem
  foreign-key        (error)    rows violate a foreign key
  wal-not-checkpointed (error)  a non-empty "-wal" file next to the database holds changes
                                that are not in the committed file
JSON / YAML / TOML / XML / CSV
  invalid            (error)    the file does not parse (JSON, YAML, TOML, XML)
  duplicate-key      (warning)  a JSON object repeats a key (only the last value counts)
  conflict-marker    (error)    leftover <<<<<<< / >>>>>>> lines from a merge
  ragged-rows        (warning)  CSV rows with a different number of fields than the header
"""

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

from binarygit.core.errors import BinaryGitError

RULES = ("tracked-changes", "review-comments", "broken-link", "integrity", "foreign-key", "wal-not-checkpointed",
         "invalid", "duplicate-key", "conflict-marker", "ragged-rows")
_MARKER = re.compile(rb"^(<{7}|>{7})( |$)|^={7}$", re.M)


def _f(rule, sev, path, msg, sheet=None, ref=None):
    from binarygit.services.lint import Finding
    return Finding(rule, sev, path, msg, sheet, ref)


def lint_other(kind: str, data: bytes, path: str, repo_root: Path | None, rules: set[str]) -> list:
    fn = {"word": _office, "powerpoint": _office, "sqlite": _sqlite, "json": _json, "xml": _xml, "csv": _csv,
          "yaml": _structured, "toml": _structured}.get(kind)
    if fn is None:
        return []
    try:
        return [f for f in fn(kind, data, path, repo_root) if f.rule in rules]
    except BinaryGitError as exc:
        return [_f("unreadable", "error", path, f"cannot read file: {exc}")]


# --------------------------------------------------------------------------- Office

_TRACKED = {"w:ins", "w:del", "w:moveFrom", "w:moveTo", "w:rPrChange", "w:pPrChange"}


def _office(kind: str, data: bytes, path: str, _root) -> list:
    from binarygit.core.opc import Package
    from binarygit.core.xmltree import parse
    pkg = Package.from_bytes(data, path)
    out = []
    # relationships to missing parts
    missing = []
    for src in [""] + [n for n in pkg.parts if not n.endswith(".rels")]:
        try:
            rels = pkg.rels(src)
        except Exception:  # noqa: BLE001
            continue
        for r in rels:
            if r.mode == "External":
                continue
            try:
                tgt = Package.resolve(src, r.target)
            except Exception:  # noqa: BLE001
                continue
            if not pkg.has(tgt):
                missing.append(f"{src or 'package'} -> {tgt}")
    if missing:
        out.append(_f("broken-link", "error", path, f"{len(missing)} link(s) to parts missing from the file, "
                                                    f"e.g. {missing[0]}"))
    xml_parts = [n for n in pkg.parts if n.endswith(".xml") and (n.startswith("word/") or n.startswith("ppt/"))]
    if kind == "word":
        tracked = 0
        bookmarks: set[str] = set()
        anchors: list[str] = []
        comments = 0
        for n in xml_parts:
            try:
                root = parse(pkg.parts[n], n).root
            except BinaryGitError:
                continue
            for el in root.iter():
                if el.tag in _TRACKED:
                    tracked += 1
                elif el.tag == "w:bookmarkStart":
                    bookmarks.add(el.attrs.get("w:name", ""))
                elif el.tag == "w:hyperlink" and el.attrs.get("w:anchor"):
                    anchors.append(el.attrs["w:anchor"])
                elif el.tag == "w:comment" and n.endswith("comments.xml"):
                    comments += 1
        if tracked:
            out.append(_f("tracked-changes", "warning", path, f"{tracked} tracked change(s) not yet accepted or rejected"))
        if comments:
            out.append(_f("review-comments", "warning", path, f"{comments} review comment(s) in the document"))
        bad = sorted({a for a in anchors if a not in bookmarks and not a.startswith("_")})
        if bad:
            out.append(_f("broken-link", "error", path, f"link(s) to missing bookmark(s): {', '.join(bad[:5])}"))
    else:
        comments = 0
        for n in pkg.parts:
            if re.match(r"ppt/comments/.*\.xml$", n):
                comments += len(re.findall(rb"<p(?:188)?:cm\b", pkg.parts[n]))
        if comments:
            out.append(_f("review-comments", "warning", path, f"{comments} review comment(s) in the presentation"))
    return out


# --------------------------------------------------------------------------- SQLite

def _sqlite(_kind, data: bytes, path: str, root: Path | None) -> list:
    from binarygit.formats.sqlite_plugin import connect
    out = []
    con = connect(data)
    try:
        res = [r[0] for r in con.execute("PRAGMA integrity_check").fetchall()]
        if res != ["ok"]:
            out.append(_f("integrity", "error", path, f"integrity check failed: {'; '.join(map(str, res[:3]))}"))
        fk = con.execute("PRAGMA foreign_key_check").fetchall()
        if fk:
            tables = sorted({r[0] for r in fk})
            out.append(_f("foreign-key", "error", path, f"{len(fk)} row(s) violate foreign keys in {', '.join(tables)}"))
    finally:
        con.close()
    if root is not None:
        wal = Path(root) / (path + "-wal")
        if wal.exists() and wal.stat().st_size > 0:
            out.append(_f("wal-not-checkpointed", "error", path,
                          f"{wal.name} holds changes that are not in the database file; close the application "
                          f"using it (or run PRAGMA wal_checkpoint) before committing"))
    return out


# --------------------------------------------------------------------------- text formats

def _markers(data: bytes, path: str) -> list:
    m = _MARKER.search(data)
    if not m:
        return []
    line = data.count(b"\n", 0, m.start()) + 1
    return [_f("conflict-marker", "error", path, f"merge conflict marker left in the file (line {line})")]


def _json(_kind, data: bytes, path: str, _root) -> list:
    out = _markers(data, path)
    if out:
        return out
    dupes: list[str] = []

    def pairs(items):
        seen = set()
        for k, _v in items:
            if k in seen:
                dupes.append(k)
            seen.add(k)
        return dict(items)
    try:
        text = data.decode("utf-8-sig")
        json.loads(text, object_pairs_hook=pairs)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        if _jsonc_ok(data):
            return []                 # JSON with comments (tsconfig.json, VS Code settings ...)
        return [_f("invalid", "error", path, f"not valid JSON: {exc}")]
    if dupes:
        out.append(_f("duplicate-key", "warning", path,
                      f"duplicate key(s) {', '.join(repr(d) for d in sorted(set(dupes))[:5])}: only the last value counts"))
    return out


def _jsonc_ok(data: bytes) -> bool:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    # strip // and /* */ comments outside strings, and trailing commas
    out, i, n, in_str = [], 0, len(text), False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
            out.append(c)
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
            continue
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        else:
            out.append(c)
        i += 1
    stripped = re.sub(r",(\s*[}\]])", r"\1", "".join(out))
    try:
        json.loads(stripped)
        return True
    except ValueError:
        return False


def _structured(kind, data: bytes, path: str, _root) -> list:
    """YAML / TOML: conflict markers, then does it parse."""
    from binarygit.core.registry import find_plugin
    out = _markers(data, path)
    if out:
        return out
    try:
        find_plugin(path, data)._values(data)
    except BinaryGitError as exc:
        if "optional package" in str(exc):
            return []                 # no parser installed: nothing to check
        return [_f("invalid", "error", path, f"not valid {kind.upper()}: {exc}")]
    return []


def _xml(_kind, data: bytes, path: str, _root) -> list:
    from binarygit.core.xmltree import parse
    out = _markers(data, path)
    if out:
        return out
    try:
        parse(data, path)
    except BinaryGitError as exc:
        msg = str(exc)
        if "DTD" in msg or "entit" in msg.lower():
            return []                 # refused for safety, not necessarily broken
        return [_f("invalid", "error", path, f"not well-formed XML: {msg}")]
    return []


def _csv(_kind, data: bytes, path: str, _root) -> list:
    out = _markers(data, path)
    if out:
        return out
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return []
    delim = "\t" if path.lower().endswith(".tsv") else ","
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|") if delim == "," else None
    except csv.Error:
        dialect = None
    rows = list(csv.reader(io.StringIO(text), dialect) if dialect else csv.reader(io.StringIO(text), delimiter=delim))
    rows = [r for r in rows if r]
    if len(rows) > 1:
        width = len(rows[0])
        bad = [i + 1 for i, r in enumerate(rows) if len(r) != width]
        if bad:
            out.append(_f("ragged-rows", "warning", path,
                          f"{len(bad)} row(s) do not have {width} fields like the header (first: row {bad[0]})"))
    return out
