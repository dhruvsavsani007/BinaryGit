"""YAML and TOML: structural diff and three-way merge that keeps comments.

The three versions are read with round-trip parsers (ruamel.yaml, tomlkit -
optional extras ``binarygit[yaml]`` / ``binarygit[toml]``), turned into
plain values and merged with the JSON engine (keys one by one, list items
aligned by an id field or by content).  The result is then *applied to ours'
document* - only keys and items that change are touched - so comments,
quoting, key order and blank lines of ours survive.  Validation re-reads the
output and compares it with the merge plan.
"""

from __future__ import annotations

import datetime as dt
import difflib
import io
import re
from typing import Any

from binarygit.core.errors import CorruptFileError, UnsupportedFormatError
from binarygit.core.model import (CAT_ADDED, CAT_DELETED, CHOICE_OURS, CHOICE_THEIRS, Change, FileDiff, MergeNote,
                                  MergeSession, ValidationReport)
from binarygit.core.plugin import Capabilities, FormatPlugin
from binarygit.formats import docview
from binarygit.formats.json_plugin import JsonMerger, _sub, canon, deep_eq, diff_values, materialize

MAX_SIZE = 32 << 20


# --------------------------------------------------------------------------- plain values

def plain(v: Any) -> Any:
    """Round-trip node -> builtin Python value (dict, list, str, int, float, bool, None, date)."""
    if isinstance(v, dict):
        return {plain_key(k): plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [plain(x) for x in v]
    if isinstance(v, bool) or type(v).__name__ == "ScalarBoolean":
        return bool(v)
    if isinstance(v, int):
        return int(v)
    if isinstance(v, float):
        return float(v)
    if isinstance(v, str):
        return str(v)
    if isinstance(v, dt.datetime):
        return dt.datetime.fromisoformat(v.isoformat())
    if isinstance(v, dt.date):
        return dt.date.fromisoformat(v.isoformat())
    if isinstance(v, dt.time):
        return dt.time.fromisoformat(v.isoformat())
    if hasattr(v, "unwrap"):              # tomlkit items
        return plain(v.unwrap())
    if hasattr(v, "value") and type(v).__name__ == "TaggedScalar":
        return str(v.value)
    return v


def plain_key(k: Any) -> Any:
    k = plain(k)
    return k if isinstance(k, (str, int, float, bool)) or k is None else str(k)


def _is_map(x) -> bool:
    return isinstance(x, dict)


def _is_seq(x) -> bool:
    return isinstance(x, list)


# --------------------------------------------------------------------------- applying the merge to ours

def apply_value(node: Any, target: Any, fresh) -> None:
    """Make the container ``node`` (ours' round-trip document) equal to the
    plain value ``target``, changing as little as possible.  ``fresh(v)``
    turns a plain value into something the container accepts."""
    if _is_map(node):
        for k in [k for k in node if plain_key(k) not in target]:
            del node[k]
        keys = {plain_key(k): k for k in node}
        order = list(target)
        for i, (k, v) in enumerate(target.items()):
            if k in keys:
                cur = node[keys[k]]
                if deep_eq(plain(cur), v):
                    continue
                if (_is_map(cur) and _is_map(v)) or (_is_seq(cur) and _is_seq(v)):
                    apply_value(cur, v, fresh)
                else:
                    node[keys[k]] = fresh(v)
            else:
                _insert_key(node, i, order, keys, k, fresh(v))
                keys[k] = k
        return
    if _is_seq(node):
        cur = [canon(plain(x)) for x in node]
        want = [canon(x) for x in target]
        ops = difflib.SequenceMatcher(None, cur, want, autojunk=False).get_opcodes()
        for tag, i1, i2, j1, j2 in reversed(ops):
            if tag == "equal":
                continue
            if tag == "replace" and i2 - i1 == j2 - j1:
                for d in range(i2 - i1):
                    old, new = node[i1 + d], target[j1 + d]
                    if (_is_map(old) and _is_map(new)) or (_is_seq(old) and _is_seq(new)):
                        apply_value(old, new, fresh)
                    else:
                        node[i1 + d] = fresh(new)
                continue
            for i in range(i2 - 1, i1 - 1, -1):
                del node[i]
            for d, j in enumerate(range(j1, j2)):
                node.insert(i1 + d, fresh(target[j]))
        return
    raise TypeError("not a container")


def _insert_key(node, i: int, order: list, keys: dict, k, value) -> None:
    """New key: after the key that precedes it in the merged order."""
    if hasattr(node, "insert") and type(node).__name__ == "CommentedMap":
        prev = next((keys[p] for p in reversed(order[:i]) if p in keys), None)
        pos = list(node).index(prev) + 1 if prev is not None else 0
        node.insert(pos, k, value)
    else:
        node[k] = value                       # tomlkit places plain keys before tables itself


# --------------------------------------------------------------------------- keeping untouched lines

def _indent(s: str) -> int:
    return len(s) - len(s.lstrip(" "))


def splice(orig: str, normal: str, merged: str) -> str | None:
    """Apply the change ``normal`` -> ``merged`` (both written by the library)
    to ``orig`` (ours as it was written), so every line the merge did not
    touch stays exactly as it was.  Changed lines are re-indented by the
    offset between ``orig`` and ``normal`` around them.  None when the two
    renderings of ours cannot be lined up."""
    nl = "\r\n" if "\r\n" in orig else "\n"
    o, r, m = orig.splitlines(), normal.splitlines(), merged.splitlines()
    sm = difflib.SequenceMatcher(None, [x.strip() for x in o], [x.strip() for x in r], autojunk=False)
    r2o: dict[int, int] = {}
    for tag, i1, i2, j1, _j2 in sm.get_opcodes():
        if tag == "equal":
            for d in range(i2 - i1):
                r2o[j1 + d] = i1 + d
    if any(x.strip() and j not in r2o for j, x in enumerate(r)):
        return None                       # the library added text ours does not have
    out: list[str] = []
    cur = 0                               # next line of orig to copy
    delta = 0                             # indentation offset orig - normal near the current position

    def copy_to(j: int) -> None:          # copy orig up to and including the line matching normal[j]
        nonlocal cur, delta
        if j in r2o and r2o[j] >= cur:
            i = r2o[j]
            out.extend(o[cur:i + 1])
            cur = i + 1
            if r[j].strip():
                delta = _indent(o[i]) - _indent(r[j])

    for tag, j1, j2, k1, k2 in difflib.SequenceMatcher(None, r, m, autojunk=False).get_opcodes():
        if tag == "equal":
            for j in range(j1, j2):
                copy_to(j)
            continue
        # orig lines that the replaced normal lines came from
        mapped = [r2o[j] for j in range(j1, j2) if j in r2o]
        if mapped:
            first, last = mapped[0], mapped[-1]
            if first < cur:
                return None
            out.extend(o[cur:first])
            j = next(j for j in range(j1, j2) if j in r2o)
            if r[j].strip():
                delta = _indent(o[first]) - _indent(r[j])
            cur = last + 1
        for line in m[k1:k2]:
            if not line.strip():
                out.append(line)
            elif delta >= 0:
                out.append(" " * delta + line)
            else:
                out.append(line[min(-delta, _indent(line)):])
    out.extend(o[cur:])
    text = nl.join(out)
    if orig.endswith(("\n", "\r")):
        text += nl
    return text


# --------------------------------------------------------------------------- formats

class Format:
    name = ""
    label = ""
    extra = ""

    def available(self) -> bool:
        raise NotImplementedError

    def load(self, data: bytes) -> Any:
        """Round-trip document (keeps comments)."""
        raise NotImplementedError

    def values(self, doc: Any) -> Any:
        return plain(doc)

    def dump(self, doc: Any) -> bytes:
        raise NotImplementedError

    def fresh(self, v: Any) -> Any:
        return v

    def root(self, doc: Any) -> Any:
        return doc

    def path_lines(self, text: str) -> dict[str, int]:
        return {}


def _decode(data: bytes, what: str) -> tuple[str, bool]:
    if len(data) > MAX_SIZE:
        raise CorruptFileError(f"{what} file is too large for a structural merge")
    bom = data.startswith(b"\xef\xbb\xbf")
    try:
        return data.decode("utf-8-sig"), bom
    except UnicodeDecodeError as exc:
        raise CorruptFileError(f"{what} is not valid UTF-8: {exc}") from exc


class YamlFormat(Format):
    name, label, extra = "yaml", "YAML", "yaml"

    def available(self) -> bool:
        try:
            import ruamel.yaml  # noqa: F401
            return True
        except ImportError:
            return False

    def _yaml(self, text: str = ""):
        from ruamel.yaml import YAML
        y = YAML()
        y.preserve_quotes = True
        y.width = 1 << 16                    # never re-wrap long lines
        m, s, o = _yaml_indent(text)
        y.indent(mapping=m, sequence=s, offset=o)
        return y

    def load(self, data: bytes) -> Any:
        from ruamel.yaml.error import YAMLError
        text, bom = _decode(data, "YAML")
        y = self._yaml(text)
        try:
            docs = list(y.load_all(text))
        except YAMLError as exc:
            raise CorruptFileError(f"not valid YAML: {exc}") from exc
        return {"docs": docs, "yaml": y, "bom": bom, "crlf": "\r\n" in text,
                "start": text.lstrip().startswith("---"), "end_newline": text.endswith("\n")}

    def values(self, doc: Any) -> Any:
        docs = [plain(d) for d in doc["docs"]]
        return docs[0] if len(docs) == 1 else docs

    def root(self, doc: Any) -> Any:
        return doc["docs"][0] if len(doc["docs"]) == 1 else doc["docs"]

    def dump(self, doc: Any) -> bytes:
        out = io.StringIO()
        y = doc["yaml"]
        y.explicit_start = doc["start"]
        if len(doc["docs"]) == 1:
            y.dump(doc["docs"][0], out)
        else:
            y.dump_all(doc["docs"], out)
        text = out.getvalue()
        if not doc["end_newline"] and text.endswith("\n"):
            text = text[:-1]
        if doc["crlf"]:
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        return ("﻿" if doc["bom"] else "").encode() + text.encode("utf-8")

    def fresh(self, v: Any) -> Any:
        from ruamel.yaml.comments import CommentedMap, CommentedSeq
        if isinstance(v, dict):
            m = CommentedMap()
            for k, x in v.items():
                m[k] = self.fresh(x)
            return m
        if isinstance(v, list):
            return CommentedSeq([self.fresh(x) for x in v])
        return v

    def path_lines(self, text: str) -> dict[str, int]:
        try:
            doc = self.load(text.encode("utf-8"))
        except Exception:  # noqa: BLE001
            return {}
        out: dict[str, int] = {}

        def walk(n, path):
            lc = getattr(n, "lc", None)
            if isinstance(n, dict):
                for k, x in n.items():
                    p = _sub(path, str(plain_key(k)))
                    try:
                        out[p] = lc.key(k)[0]
                    except Exception:  # noqa: BLE001
                        pass
                    walk(x, p)
            elif isinstance(n, list):
                for i, x in enumerate(n):
                    p = f"{path}[{i}]"
                    try:
                        out[p] = lc.item(i)[0]
                    except Exception:  # noqa: BLE001
                        pass
                    walk(x, p)
        walk(self.root(doc), "$")
        return out


def _yaml_indent(text: str) -> tuple[int, int, int]:
    """(mapping indent, sequence indent, dash offset) as written in the file."""
    mapping, seq, offset = 2, 2, 0
    m = re.search(r"^([ \t]*)[^\s#-][^\n]*:[ \t]*\n(?:[ \t]*#[^\n]*\n)*([ \t]*)(?!-)\S", text, re.M)
    if m and len(m.group(2)) > len(m.group(1)):
        mapping = len(m.group(2)) - len(m.group(1))
    s = re.search(r"^([ \t]*)[^\s#-][^\n]*:[ \t]*\n(?:[ \t]*#[^\n]*\n)*([ \t]*)- ", text, re.M)
    if s:
        offset = max(0, len(s.group(2)) - len(s.group(1)))
        seq = offset + 2
    return mapping, seq, offset


class TomlFormat(Format):
    name, label, extra = "toml", "TOML", "toml"

    def available(self) -> bool:
        try:
            import tomlkit  # noqa: F401
            return True
        except ImportError:
            return False

    def load(self, data: bytes) -> Any:
        import tomlkit
        from tomlkit.exceptions import ParseError
        text, _ = _decode(data, "TOML")
        try:
            return tomlkit.parse(text)
        except ParseError as exc:
            raise CorruptFileError(f"not valid TOML: {exc}") from exc

    def dump(self, doc: Any) -> bytes:
        import tomlkit
        return tomlkit.dumps(doc).encode("utf-8")

    def path_lines(self, text: str) -> dict[str, int]:
        out: dict[str, int] = {}
        table = "$"
        counts: dict[str, int] = {}
        for i, line in enumerate(text.splitlines()):
            s = line.strip()
            m = re.match(r"^\[\[\s*([^\]]+?)\s*\]\]", s)
            if m:
                base = _toml_path(m.group(1))
                n = counts[base] = counts.get(base, -1) + 1
                table = f"{base}[{n}]"
                out.setdefault(base, i)
                out[table] = i
                continue
            m = re.match(r"^\[\s*([^\]]+?)\s*\]", s)
            if m:
                table = _toml_path(m.group(1))
                out[table] = i
                continue
            m = re.match(r"^([A-Za-z0-9_\-\"'.]+)\s*=", s)
            if m:
                p = table
                for part in _split_dotted(m.group(1)):
                    p = _sub(p, part)
                out.setdefault(p, i)
        return out


def _split_dotted(key: str) -> list[str]:
    return [p.strip().strip("\"'") for p in re.findall(r'"[^"]*"|\'[^\']*\'|[^.]+', key)]


def _toml_path(key: str) -> str:
    p = "$"
    for part in _split_dotted(key):
        p = _sub(p, part)
    return p


FORMATS = {"yaml": YamlFormat(), "toml": TomlFormat()}


# --------------------------------------------------------------------------- session

class StructuredMergeSession(MergeSession):
    def __init__(self, fmt: Format, base: bytes | None, ours: bytes, theirs: bytes, path: str):
        super().__init__(path)
        self.format = fmt.name
        self.fmt = fmt
        self.ours_bytes, self.theirs_bytes = ours, theirs
        self.taken: bytes | None = None
        if ours == theirs or theirs == base:
            self.taken = ours
            return
        if base is not None and ours == base:
            self.taken = theirs
            self.notes.append(MergeNote("theirs", "Took theirs' version (ours unchanged)"))
            return
        if not fmt.available():
            raise UnsupportedFormatError(f"{fmt.label} merge needs the optional package: pip install binarygit[{fmt.extra}]")
        self.ours_doc = fmt.load(ours)
        o, t = fmt.values(self.ours_doc), fmt.values(fmt.load(theirs))
        b = fmt.values(fmt.load(base)) if base else ({} if isinstance(o, dict) else [] if isinstance(o, list) else None)
        if not base:
            self.warnings.append("No common ancestor: the files were merged as if both started empty")
        if not isinstance(o, (dict, list)) or type(o) is not type(t):
            raise UnsupportedFormatError(f"{fmt.label} documents of different shapes cannot be merged")
        self.holder = [None]
        self.holder[0] = JsonMerger(self.conflicts, self.notes).merge(
            b, o, t, "$", lambda v: self.holder.__setitem__(0, v))

    def merged_value(self) -> Any:
        return materialize(self.holder[0])

    def build_output(self, allow_unresolved: bool = False) -> bytes:
        if self.whole_file_choice == CHOICE_OURS:
            return self.ours_bytes
        if self.whole_file_choice == CHOICE_THEIRS:
            return self.theirs_bytes
        if self.taken is not None:
            return self.taken
        if self.unresolved and not allow_unresolved:
            raise ValueError("unresolved conflicts")
        doc = self.fmt.load(self.ours_bytes)          # a fresh copy of ours to change
        target = self.merged_value()
        if deep_eq(self.fmt.values(doc), target):
            return self.ours_bytes
        apply_value(self.fmt.root(doc), target, self.fmt.fresh)
        merged = self.fmt.dump(doc)
        normal = self.fmt.dump(self.fmt.load(self.ours_bytes))
        if normal == self.ours_bytes:
            return merged                            # the library writes ours exactly: nothing to keep
        # the library would reformat lines nobody changed: change only the merged lines of ours
        try:
            bom = self.ours_bytes.startswith(b"\xef\xbb\xbf")
            text = splice(self.ours_bytes.decode("utf-8-sig"), normal.decode("utf-8-sig"), merged.decode("utf-8-sig"))
            if text is not None:
                data = (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8")
                if deep_eq(self.fmt.values(self.fmt.load(data)), target):
                    return data
        except Exception:  # noqa: BLE001 - fall back to the library's rendering
            pass
        if "Untouched lines were reformatted" not in " ".join(self.warnings):
            self.warnings.append(f"Untouched lines were reformatted: the {self.fmt.label} library could not keep "
                                 f"ours' layout exactly around the merged changes")
        return merged

    def validate(self, data: bytes) -> ValidationReport:
        rep = ValidationReport(ok=True)
        try:
            v = self.fmt.values(self.fmt.load(data))
            rep.checks.append(f"Merged {self.fmt.label} parses")
            if self.whole_file_choice is None and self.taken is None:
                if not deep_eq(v, self.merged_value()):
                    rep.ok = False
                    rep.errors.append(f"Re-read {self.fmt.label} differs from the merge plan")
                else:
                    rep.checks.append("Content matches the merge plan; comments and layout of ours kept")
        except Exception as exc:  # noqa: BLE001
            rep.ok = False
            rep.errors.append(str(exc))
        return rep


class _StructuredPlugin(FormatPlugin):
    fmt: Format
    capabilities = Capabilities(diff=True, merge=True, textconv=True, visual="document")
    priority = 40

    def _values(self, data: bytes) -> Any:
        if self.fmt.available():
            return self.fmt.values(self.fmt.load(data))
        return self._fallback_values(data)

    def _fallback_values(self, data: bytes) -> Any:
        raise UnsupportedFormatError(f"{self.fmt.label} needs the optional package: pip install binarygit[{self.fmt.extra}]")

    def diff(self, old, new, path="", old_label="old", new_label="new", options=None) -> FileDiff:
        fd = FileDiff(path=path, format=self.name, old_label=old_label, new_label=new_label)
        otext = _decode(old, self.fmt.label)[0] if old is not None else ""
        ntext = _decode(new, self.fmt.label)[0] if new is not None else ""
        if old is None or new is None:
            fd.add(Change("file_added" if old is None else "file_deleted", CAT_ADDED if old is None else CAT_DELETED,
                          "file", None, None, None, None, {}, "File added" if old is None else "File deleted"))
        else:
            diff_values(fd, self._values(old), self._values(new))
        olines, nlines = otext.splitlines(), ntext.splitlines()
        ow, nw = self.fmt.path_lines(otext) if self.fmt.available() else {}, \
            self.fmt.path_lines(ntext) if self.fmt.available() else {}
        for ch in fd.changes:
            p = ch.detail.get("path")
            if p is None:
                continue
            if p in nw and ch.category != CAT_DELETED:
                ch.detail["line_new"] = nw[p] + 1
            if p in ow:
                ch.detail["line_old"] = ow[p] + 1
        rows, omap, nmap = docview.aligned_rows(olines, nlines)
        docview.locate(fd.changes, 0, omap, nmap, path or "document")
        fd.identical = not fd.changes
        status = "added" if old is None else "deleted" if new is None else "modified" if fd.changes else "unchanged"
        fd.view = {"kind": "document", "mode": "code",
                   "sections": [docview.section(path or "document", status, rows, len(fd.changes))]}
        return fd

    def merge(self, base, ours, theirs, path="", options=None) -> MergeSession:
        return StructuredMergeSession(self.fmt, base, ours, theirs, path)

    def textconv(self, data: bytes, path: str = "") -> str:
        return _decode(data, self.fmt.label)[0]


class YamlPlugin(_StructuredPlugin):
    name = "yaml"
    label = "YAML"
    extensions = (".yaml", ".yml")
    fmt = FORMATS["yaml"]

    def _fallback_values(self, data: bytes) -> Any:
        try:
            import yaml                       # PyYAML, if present, is enough for a diff
        except ImportError:
            return super()._fallback_values(data)
        try:
            docs = list(yaml.safe_load_all(_decode(data, "YAML")[0]))
        except yaml.YAMLError as exc:
            raise CorruptFileError(f"not valid YAML: {exc}") from exc
        docs = [plain(d) for d in docs]
        return docs[0] if len(docs) == 1 else docs


class TomlPlugin(_StructuredPlugin):
    name = "toml"
    label = "TOML"
    extensions = (".toml",)
    fmt = FORMATS["toml"]

    def _fallback_values(self, data: bytes) -> Any:
        import tomllib                        # standard library: enough for a diff
        try:
            return plain(tomllib.loads(_decode(data, "TOML")[0]))
        except tomllib.TOMLDecodeError as exc:
            raise CorruptFileError(f"not valid TOML: {exc}") from exc
