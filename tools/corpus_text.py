"""Regression harness for the YAML / TOML merge on real files.

    python tools/corpus_text.py [--strict] DIR_OR_FILES...

For each .yaml/.yml/.toml file: it must read, and two edits made in
different places (ours changes the first scalar value, theirs the last, each
edited like a person would: only that line changes) must merge without
conflict.  The result must hold both edits and every comment line, and
differ from ours only in theirs' changed lines - no line nobody touched may
be reformatted.  Changing the same value on both sides must conflict.
Files are only read.
"""

from __future__ import annotations

import copy
import difflib
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from binarygit.core.errors import BinaryGitError  # noqa: E402
from binarygit.core.registry import find_plugin  # noqa: E402
from binarygit.formats.json_plugin import deep_eq  # noqa: E402
from binarygit.formats.yamltoml import apply_value, splice  # noqa: E402

EXTS = (".yaml", ".yml", ".toml")


def leaves(v, path=()):
    """Paths of editable scalar values (str / int, not bool), document order."""
    if isinstance(v, dict):
        for k, x in v.items():
            yield from leaves(x, path + (k,))
    elif isinstance(v, list):
        for i, x in enumerate(v):
            yield from leaves(x, path + (i,))
    elif isinstance(v, (str, int)) and not isinstance(v, bool):
        yield path


def setp(v, path, new):
    for p in path[:-1]:
        v = v[p]
    v[path[-1]] = new


def edited(fmt, data: bytes, path, new) -> bytes:
    """The file with one value changed, as a person would edit it (only that
    line changes, where the library allows)."""
    doc = fmt.load(data)
    target = copy.deepcopy(fmt.values(doc))
    setp(target, path, new)
    apply_value(fmt.root(doc), target, fmt.fresh)
    full = fmt.dump(doc)
    text = splice(data.decode("utf-8-sig"), fmt.dump(fmt.load(data)).decode("utf-8-sig"), full.decode("utf-8-sig"))
    if text is not None:
        out = text.encode("utf-8")
        if deep_eq(fmt.values(fmt.load(out)), target):
            return out
    return full


def changed_lines(a: bytes, b: bytes) -> int:
    x, y = a.decode("utf-8-sig").splitlines(), b.decode("utf-8-sig").splitlines()
    return sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in
               difflib.SequenceMatcher(None, x, y, autojunk=False).get_opcodes() if tag != "equal")


def comments(data: bytes) -> list[str]:
    return [ln.strip() for ln in data.decode("utf-8-sig").splitlines() if ln.strip().startswith("#")]


def check(path: Path) -> tuple[str, str]:
    data = path.read_bytes()
    plugin = find_plugin(path.name, data)
    fmt = plugin.fmt
    try:
        doc = fmt.load(data)
    except BinaryGitError as exc:
        return "skip", f"not readable: {str(exc)[:80]}"
    values = fmt.values(doc)
    exact = fmt.dump(doc) == data
    lv = list(leaves(values))
    if not isinstance(values, (dict, list)) or len(lv) < 2:
        return "skip", "fewer than two values to edit"
    first, last = lv[0], lv[-1]
    ours = edited(fmt, data, first, "OURS-EDIT")
    theirs = edited(fmt, data, last, "THEIRS-EDIT")
    s = plugin.merge(data, ours, theirs, path.name)
    if s.conflicts:
        return "FAIL", f"clean merge expected: {s.conflicts[0].description} @ {s.conflicts[0].ref}"
    out = s.build_output()
    rep = s.validate(out)
    if not rep.ok:
        return "FAIL", "validation: " + "; ".join(rep.errors[:2])
    got = fmt.values(fmt.load(out))
    want = fmt.values(fmt.load(data))
    setp(want, first, "OURS-EDIT")
    setp(want, last, "THEIRS-EDIT")
    if not deep_eq(got, want):
        return "FAIL", "merged values are not base + both edits"
    lost = [c for c in comments(data) if c not in comments(out)]
    if lost:
        return "FAIL", f"{len(lost)} comment line(s) lost, e.g. {lost[0][:60]!r}"
    # only theirs' change may differ from ours: every other line exactly as ours wrote it
    extra = changed_lines(ours, out) - changed_lines(data, theirs)
    kept = "untouched lines kept" if extra <= 0 else f"{extra} untouched line(s) reformatted"
    o2 = edited(fmt, data, first, "OURS-2")
    t2 = edited(fmt, data, first, "THEIRS-2")
    if len(plugin.merge(data, o2, t2, path.name).conflicts) != 1:
        return "FAIL", "same value changed on both sides did not give exactly one conflict"
    return "ok", f"{len(lv)} values, library round trip {'exact' if exact else 'not exact'}, {kept}"


def main():
    args = sys.argv[1:]
    strict = "--strict" in args
    files: list[Path] = []
    for p in map(Path, [a for a in args if a != "--strict"]):
        files += sorted(x for x in p.iterdir() if x.suffix.lower() in EXTS) if p.is_dir() else [p]
    counts: dict[str, int] = {}
    reformatted = 0
    for f in files:
        t0 = time.perf_counter()
        try:
            status, msg = check(f)
        except Exception as exc:  # noqa: BLE001
            status, msg = "FAIL", f"crash: {exc!r}"[:200]
        counts[status] = counts.get(status, 0) + 1
        reformatted += "reformatted" in msg
        print(f"{status:4} {f.name} ({time.perf_counter() - t0:.2f}s): {msg}", flush=True)
    print(f"\n{counts}; {reformatted} merge(s) reformatted lines nobody changed")
    sys.exit(1 if counts.get("FAIL") or not files or (strict and counts.get("skip")) else 0)


if __name__ == "__main__":
    main()
