"""JSON plugin: structural diff and three-way merge.

Git merges JSON line by line, so two branches that each add a key at the end
of an object conflict over a trailing comma.  This plugin merges the parsed
values instead: objects key by key, arrays item by item (aligned by an ``id``
/ ``key`` / ``name`` field when every item has a unique one, otherwise by
content).  The output keeps the file's layout - indentation, key order,
separators, escaping, final newline, CRLF and BOM - and numbers keep their
original spelling (``1.50`` stays ``1.50``).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable

from binarygit.core.errors import CorruptFileError
from binarygit.core.merge3 import GapConflict, Slot, merge_seq, text_ratio
from binarygit.core.model import (CAT_ADDED, CAT_DELETED, CAT_MODIFIED, CAT_STRUCTURE, CHOICE_BASE, CHOICE_MANUAL,
                                  CHOICE_OURS, CHOICE_THEIRS, Change, Conflict, FileDiff, MergeNote, MergeSession,
                                  ValidationReport)
from binarygit.core.plugin import Capabilities, FormatPlugin
from binarygit.formats import docview

CHOICE_BOTH = "both"
CHOICE_BOTH_THEIRS_FIRST = "both_theirs_first"
ID_FIELDS = ("id", "_id", "uuid", "key", "name", "slug", "code", "path")
MAX_JSON = 64 << 20
_MISSING = object()


class JNum(float):
    """A float that remembers how it was written."""
    __slots__ = ("raw",)

    def __new__(cls, raw: str):
        o = super().__new__(cls, float(raw))
        o.raw = raw
        return o


@dataclass
class Layout:
    indent: str | None = "  "
    item_sep: str = ", "
    key_sep: str = ": "
    ensure_ascii: bool = False
    final_newline: bool = True
    crlf: bool = False
    bom: bool = False
    inline: frozenset = frozenset()      # containers written on a single line in the source


_TOK = re.compile(r'"(?:[^"\\]|\\.)*"|[\[\]{}\n]')


def inline_containers(text: str) -> frozenset:
    """Source text of every non-empty container that sits on one line."""
    found: set[str] = set()
    stack: list[list] = []          # [start, has_newline]
    for m in _TOK.finditer(text):
        ch = m.group()
        if ch in "[{":
            stack.append([m.start(), False])
        elif ch in "]}":
            if not stack:
                break
            start, nl = stack.pop()
            if not nl and m.end() - start > 2:
                found.add(text[start:m.end()])
            elif nl and stack:
                stack[-1][1] = True
        elif ch == "\n":
            if stack:
                stack[-1][1] = True
    return frozenset(found)


def _decode(data: bytes) -> tuple[str, bool]:
    bom = data.startswith(b"\xef\xbb\xbf")
    try:
        return data.decode("utf-8-sig"), bom
    except UnicodeDecodeError as exc:
        raise CorruptFileError(f"JSON is not valid UTF-8: {exc}") from exc


def parse_json(data: bytes, path: str = "") -> tuple[Any, Layout]:
    if len(data) > MAX_JSON:
        raise CorruptFileError(f"{path or 'JSON'} is too large for a structural merge")
    text, bom = _decode(data)
    try:
        value = json.loads(text, parse_float=JNum)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise CorruptFileError(f"{path or 'file'} is not valid JSON: {exc}") from exc
    return value, detect_layout(text, bom)


def detect_layout(text: str, bom: bool = False) -> Layout:
    lay = Layout(bom=bom, crlf="\r\n" in text, final_newline=text.endswith("\n"))
    body = text.strip()
    m = re.search(r"\n([ \t]+)\S", body)
    if m:
        ws = m.group(1)
        lay.indent = "\t" if ws.startswith("\t") else " " * len(ws)
        # indentation of the first nested level is the unit
        lay.item_sep = ","
    elif "\n" in body:
        lay.indent = ""
        lay.item_sep = ","
    else:
        lay.indent = None
        lay.item_sep = ", " if re.search(r'[\]}"\d el],\s', body) else ","
    lay.key_sep = ": " if re.search(r'"\s*:\s', body) else ":"
    if lay.indent is not None:
        lay.inline = inline_containers(body)
    has_raw = any(ord(ch) > 127 for ch in body)
    lay.ensure_ascii = not has_raw and bool(re.search(r"\\u00[89a-fA-F][0-9a-fA-F]|\\u0[1-9a-fA-F]|\\u[1-9a-fA-F]", body))
    return lay


# ---------------------------------------------------------------------------
# writing (with a path -> line index for the viewer)

def _scalar(v: Any, ensure_ascii: bool) -> str:
    if isinstance(v, JNum):
        return v.raw
    if v is True:
        return "true"
    if v is False:
        return "false"
    if v is None:
        return "null"
    if isinstance(v, float):
        return json.dumps(v)
    if isinstance(v, int):
        return str(v)
    return json.dumps(v, ensure_ascii=ensure_ascii)


def dump_lines(v: Any, lay: Layout) -> tuple[list[str], dict[str, int]]:
    """Serialise ``v``; returns the lines and the first line (0-based) of every path."""
    lines: list[str] = [""]
    where: dict[str, int] = {}
    ind = lay.indent

    def emit(s: str):
        lines[-1] += s

    def nl(level: int):
        if ind is not None:
            lines.append(ind * level)

    def one_line(x: Any) -> str | None:
        if not lay.inline or not x:
            return None
        for item_sep, key_sep in ((", ", ": "), (",", ":"), (", ", ":"), (",", ": ")):
            raws: list[str] = []
            s = json.dumps(_plain(x, raws), ensure_ascii=lay.ensure_ascii, separators=(item_sep, key_sep))
            s = _restore_numbers(s, raws)
            if s in lay.inline:
                return s
        return None

    def walk(x: Any, path: str, level: int):
        where.setdefault(path, len(lines) - 1)
        if isinstance(x, (dict, list)) and level > 0:
            s = one_line(x)
            if s is not None:
                emit(s)
                return
        if isinstance(x, dict):
            if not x:
                emit("{}")
                return
            emit("{")
            for k, (key, val) in enumerate(x.items()):
                if k:
                    emit(lay.item_sep)
                nl(level + 1)
                sub = f"{path}.{key}" if re.fullmatch(r"[A-Za-z_$][\w$]*", str(key)) else f"{path}[{json.dumps(key)}]"
                where.setdefault(sub, len(lines) - 1)
                emit(json.dumps(key, ensure_ascii=lay.ensure_ascii) + lay.key_sep)
                walk(val, sub, level + 1)
            nl(level)
            emit("}")
        elif isinstance(x, list):
            if not x:
                emit("[]")
                return
            emit("[")
            for k, val in enumerate(x):
                if k:
                    emit(lay.item_sep)
                nl(level + 1)
                walk(val, f"{path}[{k}]", level + 1)
            nl(level)
            emit("]")
        else:
            emit(_scalar(x, lay.ensure_ascii))

    walk(v, "$", 0)
    return lines, where


def _plain(x: Any, raws: list[str]) -> Any:
    """Replace JNum values by marker strings so json.dumps keeps their spelling."""
    if isinstance(x, JNum):
        raws.append(x.raw)
        return f"\x00{len(raws) - 1}\x00"
    if isinstance(x, dict):
        return {k: _plain(v, raws) for k, v in x.items()}
    if isinstance(x, list):
        return [_plain(v, raws) for v in x]
    return x


def _restore_numbers(s: str, raws: list[str]) -> str:
    for i, raw in enumerate(raws):
        s = s.replace(json.dumps(f"\x00{i}\x00"), raw, 1)
    return s

def dump_json(v: Any, lay: Layout) -> bytes:
    lines, _ = dump_lines(v, lay)
    text = "\n".join(lines)
    if lay.final_newline:
        text += "\n"
    if lay.crlf:
        text = text.replace("\n", "\r\n")
    data = text.encode("utf-8")
    return b"\xef\xbb\xbf" + data if lay.bom else data


# ---------------------------------------------------------------------------
# identity & similarity

def canon(v: Any) -> str:
    return json.dumps(v, sort_keys=True, ensure_ascii=False, default=str)


def deep_eq(a: Any, b: Any) -> bool:
    if type(a) is not type(b) and not (isinstance(a, (int, float)) and isinstance(b, (int, float))
                                       and not isinstance(a, bool) and not isinstance(b, bool)):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(deep_eq(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(deep_eq(x, y) for x, y in zip(a, b, strict=False))
    return a == b


def id_field(*arrays: list) -> str | None:
    """A field that identifies every item of the arrays (all objects, unique values)."""
    items = [x for arr in arrays for x in arr]
    if not items or not all(isinstance(x, dict) for x in items):
        return None
    for f in ID_FIELDS:
        ok = True
        for arr in arrays:
            vals = [x.get(f, _MISSING) for x in arr]
            if any(v is _MISSING or isinstance(v, (dict, list)) for v in vals) or len({canon(v) for v in vals}) != len(vals):
                ok = False
                break
        if ok:
            return f
    return None


def similarity(a: Any, b: Any) -> float:
    if isinstance(a, dict) and isinstance(b, dict):
        keys = set(a) | set(b)
        if not keys:
            return 1.0
        same = sum(1 for k in keys if k in a and k in b and deep_eq(a[k], b[k]))
        return same / len(keys)
    if isinstance(a, str) and isinstance(b, str):
        return text_ratio(a, b)
    if isinstance(a, list) and isinstance(b, list):
        return text_ratio(canon(a), canon(b))
    return 0.0


def _show(v: Any) -> Any:
    if v is _MISSING:
        return None
    if isinstance(v, (dict, list)):
        s = json.dumps(v, indent=2, ensure_ascii=False, default=str)
        return s if len(s) < 4000 else s[:4000] + " …"
    return v


def _sub(path: str, key: str) -> str:
    return f"{path}.{key}" if re.fullmatch(r"[A-Za-z_$][\w$]*", key) else f"{path}[{json.dumps(key)}]"


# ---------------------------------------------------------------------------
# diff

def diff_values(fd: FileDiff, o: Any, n: Any, path: str = "$") -> None:
    if deep_eq(o, n):
        return
    if isinstance(o, dict) and isinstance(n, dict):
        for k in o:
            p = _sub(path, k)
            if k not in n:
                fd.add(Change("key_removed", CAT_DELETED, "key", None, p, o[k], None, {"path": p}, f"{p} removed"))
            else:
                diff_values(fd, o[k], n[k], p)
        for k in n:
            if k not in o:
                p = _sub(path, k)
                fd.add(Change("key_added", CAT_ADDED, "key", None, p, None, n[k], {"path": p}, f"{p} added"))
        return
    if isinstance(o, list) and isinstance(n, list):
        from binarygit.core.merge3 import align
        f = id_field(o, n)
        key = (lambda x: ("id", canon(x.get(f)))) if f else canon
        pairs = align(o, n, key=key, sim=similarity)
        po, pn = {a for a, _ in pairs}, {b for _, b in pairs}
        for i, item in enumerate(o):
            if i not in po:
                p = f"{path}[{i}]"
                fd.add(Change("item_removed", CAT_DELETED, "item", None, p, item, None, {"path": p, "side": "old"},
                              f"{p} removed"))
        for j, item in enumerate(n):
            if j not in pn:
                p = f"{path}[{j}]"
                fd.add(Change("item_added", CAT_ADDED, "item", None, p, None, item, {"path": p}, f"{p} added"))
        moved = [(i, j) for i, j in pairs if i != j]
        for i, j in pairs:
            diff_values(fd, o[i], n[j], f"{path}[{j}]")
        if moved and not (len(o) != len(n)):
            fd.add(Change("items_reordered", CAT_STRUCTURE, "item", None, path, None, None, {"path": path},
                          f"{path}: items reordered"))
        return
    kind = "type_changed" if type(o) is not type(n) and not (isinstance(o, (int, float)) and isinstance(n, (int, float))) else "value_changed"
    fd.add(Change(kind, CAT_MODIFIED, "value", None, path, _show(o), _show(n), {"path": path},
                  f"{path}: {_short(o)} → {_short(n)}"))


def _short(v: Any) -> str:
    s = json.dumps(v, ensure_ascii=False, default=str) if not isinstance(v, JNum) else v.raw
    return s if len(s) <= 60 else s[:57] + "…"


# ---------------------------------------------------------------------------
# merge

class _LazyList(list):
    """List result whose items live in merge slots (materialised later)."""

    def __init__(self, slots: list[Slot]):
        super().__init__()
        self.slots = slots


def materialize(v: Any) -> Any:
    if isinstance(v, _LazyList):
        return [materialize(x) for s in v.slots for x in s.items]
    if isinstance(v, dict):
        return {k: materialize(x) for k, x in v.items()}
    if isinstance(v, list):
        return [materialize(x) for x in v]
    return v


class JsonMerger:
    def __init__(self, conflicts: list[Conflict], notes: list[MergeNote]):
        self.conflicts = conflicts
        self.notes = notes

    def merge(self, b: Any, o: Any, t: Any, path: str, put: Callable[[Any], None]) -> Any:
        if deep_eq(o, t) or deep_eq(t, b):
            return o
        if deep_eq(o, b):
            self.notes.append(MergeNote("theirs", f"{path}: took theirs' change", None, path))
            return t
        if isinstance(o, dict) and isinstance(t, dict) and isinstance(b, dict):
            return self._merge_dict(b, o, t, path)
        if isinstance(o, list) and isinstance(t, list) and isinstance(b, list):
            return self._merge_list(b, o, t, path)
        self._value_conflict(b, o, t, path, put)
        return o

    def _merge_dict(self, b: dict, o: dict, t: dict, path: str) -> dict:
        out: dict = {}
        keys = list(o)
        # keys only theirs has (new, or removed by ours) go after the key that precedes them in theirs
        for i, k in enumerate(t):
            if k in keys:
                continue
            prev = next((t_k for t_k in reversed(list(t)[:i]) if t_k in keys), None)
            keys.insert(keys.index(prev) + 1 if prev is not None else 0, k)
        for k in keys:
            bv, ov, tv = b.get(k, _MISSING), o.get(k, _MISSING), t.get(k, _MISSING)
            p = _sub(path, k)
            if ov is not _MISSING and tv is not _MISSING:
                if bv is _MISSING:
                    bv = None if not (isinstance(ov, dict) and isinstance(tv, dict)) else {}
                    if not deep_eq(ov, tv) and not (isinstance(ov, dict) and isinstance(tv, dict)):
                        out[k] = ov
                        self._value_conflict(_MISSING, ov, tv, p, lambda v, k=k: out.__setitem__(k, v), added=True)
                        continue
                out[k] = self.merge(bv, ov, tv, p, lambda v, k=k: out.__setitem__(k, v))
            elif ov is not _MISSING:          # theirs removed it, or ours added it
                if bv is _MISSING:
                    out[k] = ov
                elif deep_eq(ov, bv):
                    self.notes.append(MergeNote("theirs", f"{p}: removed (theirs)", None, p))
                else:
                    out[k] = ov
                    self._presence_conflict(bv, ov, _MISSING, p, out, k)
            elif tv is not _MISSING:          # ours removed it, or theirs added it
                if bv is _MISSING:
                    out[k] = tv
                    self.notes.append(MergeNote("theirs", f"{p}: added (theirs)", None, p))
                elif not deep_eq(tv, bv):
                    self._presence_conflict(bv, _MISSING, tv, p, out, k)
        return out

    def _merge_list(self, b: list, o: list, t: list, path: str) -> list:
        f = id_field(b, o, t)
        key = (lambda x: ("id", canon(x.get(f)))) if f else canon

        def item(bb, oo, tt, i, slot):
            return self.merge(bb, oo, tt, f"{path}[{i}]", lambda v, slot=slot: slot.items.__setitem__(0, v))

        def gap(g: GapConflict):
            self._gap_conflict(g, path)

        def combine(og: list, tg: list) -> bool:
            if not f or {canon(x.get(f)) for x in og} & {canon(x.get(f)) for x in tg}:
                return False
            self.notes.append(MergeNote("both", f"{path}: kept items added on both branches", None, path))
            return True

        slots = merge_seq(b, o, t, key=key, eq=deep_eq, sim=similarity, merge_item=item, on_gap_conflict=gap,
                          combine_inserts=combine,
                          positional=lambda x, y, z: type(x) is type(y) is type(z) and not f,
                          on_theirs=lambda bg, tg: self.notes.append(
                              MergeNote("theirs", f"{path}: took theirs' {'insertion' if not bg else 'removal' if not tg else 'change'}", None, path)))
        return _LazyList(slots)

    # ---- conflicts -----------------------------------------------------------
    def _value_conflict(self, b, o, t, path, put, added=False):
        opts = [CHOICE_OURS, CHOICE_THEIRS] + ([CHOICE_BASE] if b is not _MISSING else []) + [CHOICE_MANUAL]
        c = Conflict(category="value", ref=path,
                     description="Both branches added this key with different values" if added
                     else "Value changed differently on both branches",
                     base=_show(b), ours=_show(o), theirs=_show(t), options=opts)

        def apply(ch, mv):
            if ch == CHOICE_MANUAL:
                try:
                    put(json.loads(mv, parse_float=JNum))
                except json.JSONDecodeError:
                    put(mv)          # plain text becomes a JSON string
            else:
                put({CHOICE_OURS: o, CHOICE_THEIRS: t, CHOICE_BASE: b}[ch])
        c.apply = apply
        self.conflicts.append(c)

    def _presence_conflict(self, b, o, t, path, out: dict, k: str):
        c = Conflict(category="value", ref=path, description="Removed on one branch but changed on the other",
                     base=_show(b), ours=_show(o) if o is not _MISSING else "(removed)",
                     theirs=_show(t) if t is not _MISSING else "(removed)",
                     options=[CHOICE_OURS, CHOICE_THEIRS, CHOICE_BASE])

        def apply(ch, _mv):
            v = {CHOICE_OURS: o, CHOICE_THEIRS: t, CHOICE_BASE: b}[ch]
            if v is _MISSING:
                out.pop(k, None)
            else:
                out[k] = v
        c.apply = apply
        self.conflicts.append(c)

    def _gap_conflict(self, g: GapConflict, path: str):
        insert_only = not g.base
        opts = [CHOICE_OURS, CHOICE_THEIRS] + ([CHOICE_BOTH, CHOICE_BOTH_THEIRS_FIRST] if insert_only else [CHOICE_BASE])
        desc = ("Both branches inserted different items at the same position" if insert_only
                else "Items removed on one branch but changed on the other" if not g.ours or not g.theirs
                else "Both branches changed the same items differently")
        c = Conflict(category="array", ref=f"{path}[{g.position}]", description=desc,
                     base=_show(g.base), ours=_show(g.ours), theirs=_show(g.theirs), options=opts)

        def apply(ch, _mv):
            g.slot.items = {CHOICE_OURS: list(g.ours), CHOICE_THEIRS: list(g.theirs), CHOICE_BASE: list(g.base),
                            CHOICE_BOTH: list(g.ours) + list(g.theirs),
                            CHOICE_BOTH_THEIRS_FIRST: list(g.theirs) + list(g.ours)}[ch]
        c.apply = apply
        self.conflicts.append(c)


class JsonMergeSession(MergeSession):
    format = "json"

    def __init__(self, base: bytes | None, ours: bytes, theirs: bytes, path: str):
        super().__init__(path)
        self.ours_bytes, self.theirs_bytes = ours, theirs
        self.taken: bytes | None = None
        if ours == theirs or theirs == base:
            self.taken = ours
            return
        if base is not None and ours == base:
            self.taken = theirs
            self.notes.append(MergeNote("theirs", "Took theirs' version (ours unchanged)"))
            return
        o, self.layout = parse_json(ours, path)
        t, t_layout = parse_json(theirs, path)
        self.layout.inline = self.layout.inline | t_layout.inline
        b = parse_json(base, path)[0] if base else ({} if isinstance(o, dict) else [] if isinstance(o, list) else None)
        if not base:
            self.warnings.append("No common ancestor: the files were merged as if both started empty")
        self.holder = [None]
        m = JsonMerger(self.conflicts, self.notes)
        self.holder[0] = m.merge(b, o, t, "$", lambda v: self.holder.__setitem__(0, v))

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
        return dump_json(self.merged_value(), self.layout)

    def validate(self, data: bytes) -> ValidationReport:
        rep = ValidationReport(ok=True)
        try:
            v, _ = parse_json(data, self.path)
            rep.checks.append("Merged JSON parses")
            if self.whole_file_choice is None and self.taken is None:
                if not deep_eq(v, self.merged_value()):
                    rep.ok = False
                    rep.errors.append("Re-parsed JSON differs from the merge plan")
                else:
                    rep.checks.append("Content matches the merge plan")
        except Exception as exc:  # noqa: BLE001
            rep.ok = False
            rep.errors.append(str(exc))
        return rep


class JsonPlugin(FormatPlugin):
    name = "json"
    label = "JSON"
    extensions = (".json", ".geojson", ".ipynb", ".jsonld", ".webmanifest")
    capabilities = Capabilities(diff=True, merge=True, textconv=True, visual="document")
    priority = 40

    def diff(self, old, new, path="", old_label="old", new_label="new", options=None) -> FileDiff:
        fd = FileDiff(path=path, format="json", old_label=old_label, new_label=new_label)
        o = parse_json(old, path)[0] if old is not None else _MISSING
        n = parse_json(new, path)[0] if new is not None else _MISSING
        disp = Layout(indent="  ", item_sep=",", key_sep=": ")
        ol, ow = dump_lines(o, disp) if o is not _MISSING else ([], {})
        nl, nw = dump_lines(n, disp) if n is not _MISSING else ([], {})
        if o is _MISSING or n is _MISSING:
            fd.add(Change("file_added" if o is _MISSING else "file_deleted", CAT_ADDED if o is _MISSING else CAT_DELETED,
                          "file", None, None, None, None, {}, "File added" if o is _MISSING else "File deleted"))
        else:
            diff_values(fd, o, n)
        for ch in fd.changes:
            p = ch.detail.get("path")
            if p is None:
                continue
            if p in nw and ch.category != CAT_DELETED:
                ch.detail["line_new"] = nw[p] + 1
            if p in ow:
                ch.detail["line_old"] = ow[p] + 1
            elif ch.category == CAT_DELETED and p in nw:
                ch.detail["line_new"] = nw[p] + 1
        rows, omap, nmap = docview.aligned_rows(ol, nl)
        docview.locate(fd.changes, 0, omap, nmap, path or "document")
        fd.identical = not fd.changes
        status = "added" if o is _MISSING else "deleted" if n is _MISSING else "modified" if fd.changes else "unchanged"
        fd.view = {"kind": "document", "mode": "code",
                   "sections": [docview.section(path or "document", status, rows, len(fd.changes))]}
        return fd

    def merge(self, base, ours, theirs, path="", options=None) -> MergeSession:
        return JsonMergeSession(base, ours, theirs, path)

    def textconv(self, data: bytes, path: str = "") -> str:
        v, _ = parse_json(data, path)
        lines, _ = dump_lines(v, Layout(indent="  ", item_sep=",", key_sep=": "))
        return "\n".join(lines) + "\n"
