"""Side-by-side "document" view shared by the text-like plugins (JSON, XML,
Word, PowerPoint).

A view is a list of *sections* (the whole file, or one slide / one part);
each section holds aligned rows::

    {"o": old text | None, "n": new text | None,
     "s": "equal" | "added" | "deleted" | "modified" | "skip",
     "ol": old line/index, "nl": new line/index,
     "tag": optional label (paragraph style, shape name ...),
     "os"/"ns": word-level segments [[text, changed], ...] for modified rows}

Long runs of unchanged rows are collapsed into one ``skip`` row so that the
payload stays small for large files.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from binarygit.core.merge3 import align, text_ratio

CONTEXT = 3
MAX_SEGMENT_TEXT = 4000
_WORD = re.compile(r"\s+|\w+|[^\w\s]")


def word_segments(a: str, b: str) -> tuple[list, list]:
    if len(a) + len(b) > MAX_SEGMENT_TEXT:
        return [[a, True]], [[b, True]]
    ta, tb = _WORD.findall(a), _WORD.findall(b)
    sm = SequenceMatcher(None, ta, tb, autojunk=False)
    oa: list = []
    ob: list = []

    def push(lst, text, changed):
        if not text:
            return
        if lst and lst[-1][1] == changed:
            lst[-1][0] += text
        else:
            lst.append([text, changed])
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        push(oa, "".join(ta[i1:i2]), tag != "equal")
        push(ob, "".join(tb[j1:j2]), tag != "equal")
    return oa, ob


def aligned_rows(old: list[str], new: list[str], old_tags: list | None = None, new_tags: list | None = None,
                 keys_old: list | None = None, keys_new: list | None = None, context: int = CONTEXT,
                 pair_threshold: float = 0.45, collapse_rows: bool = True,
                 groups_old: list | None = None, groups_new: list | None = None) -> tuple[list[dict], dict[int, int], dict[int, int]]:
    """Align two lists of display strings.

    Returns ``(rows, old_index -> row, new_index -> row)`` (0-based indexes).
    ``keys_*`` (optional) identify items for alignment; by default the text
    itself is the key and edited items are paired by similarity.
    """
    ko = keys_old if keys_old is not None else old
    kn = keys_new if keys_new is not None else new
    pairs = _align(ko, kn, old, new, pair_threshold, groups_old, groups_new)
    full: list[dict] = []
    pi = 0
    i = j = 0
    while i < len(old) or j < len(new):
        if pi < len(pairs) and pairs[pi] == (i, j):
            a, b = old[i], new[j]
            row = {"o": a, "n": b, "s": "equal" if a == b else "modified", "ol": i + 1, "nl": j + 1}
            if a != b:
                row["os"], row["ns"] = word_segments(a, b)
            _tags(row, old_tags, new_tags, i, j)
            full.append(row)
            i, j, pi = i + 1, j + 1, pi + 1
            continue
        ni, nj = pairs[pi] if pi < len(pairs) else (len(old), len(new))
        while i < ni:
            row = {"o": old[i], "n": None, "s": "deleted", "ol": i + 1, "nl": None}
            _tags(row, old_tags, None, i, None)
            full.append(row)
            i += 1
        while j < nj:
            row = {"o": None, "n": new[j], "s": "added", "ol": None, "nl": j + 1}
            _tags(row, None, new_tags, None, j)
            full.append(row)
            j += 1
    return collapse(full, context) if collapse_rows else (full, {}, {})


def _tags(row, ot, nt, i, j):
    tag = None
    if ot is not None and i is not None:
        tag = ot[i]
    if nt is not None and j is not None and nt[j]:
        tag = nt[j] if not tag or tag == nt[j] else f"{tag} → {nt[j]}"
    if tag:
        row["tag"] = tag


def _align(ko, kn, old, new, threshold, go=None, gn=None) -> list[tuple[int, int]]:
    """Align by key, pairing similar texts inside replaced blocks (rows of the
    same group - e.g. the same shape - pair more readily)."""
    class _K:
        __slots__ = ("k", "t", "g")

        def __init__(self, k, t, g):
            self.k, self.t, self.g = k, t, g
    a = [_K(k, t, go[i] if go else None) for i, (k, t) in enumerate(zip(ko, old, strict=False))]
    b = [_K(k, t, gn[i] if gn else None) for i, (k, t) in enumerate(zip(kn, new, strict=False))]

    def sim(x, y):
        r = text_ratio(x.t, y.t)
        return r + 0.5 if x.g is not None and x.g == y.g else r
    return align(a, b, key=lambda x: x.k, sim=sim, threshold=threshold)


def collapse(full: list[dict], context: int = CONTEXT) -> tuple[list[dict], dict[int, int], dict[int, int]]:
    keep = [False] * len(full)
    for k, r in enumerate(full):
        if r["s"] != "equal":
            for d in range(max(0, k - context), min(len(full), k + context + 1)):
                keep[d] = True
    rows: list[dict] = []
    omap: dict[int, int] = {}
    nmap: dict[int, int] = {}
    k = 0
    while k < len(full):
        if keep[k]:
            r = full[k]
            if r["ol"] is not None:
                omap[r["ol"] - 1] = len(rows)
            if r["nl"] is not None:
                nmap[r["nl"] - 1] = len(rows)
            rows.append(r)
            k += 1
            continue
        start = k
        while k < len(full) and not keep[k]:
            r = full[k]
            if r["ol"] is not None:
                omap[r["ol"] - 1] = len(rows)
            if r["nl"] is not None:
                nmap[r["nl"] - 1] = len(rows)
            k += 1
        if k - start == 1:
            rows.append(full[start])
        else:
            rows.append({"o": None, "n": None, "s": "skip", "count": k - start,
                         "ol": full[start]["ol"], "nl": full[start]["nl"]})
    return rows, omap, nmap


def section(name: str, status: str, rows: list[dict], change_count: int, **extra) -> dict:
    d = {"name": name, "status": status, "rows": rows, "change_count": change_count}
    d.update(extra)
    return d


def locate(changes, first: int, omap: dict[int, int], nmap: dict[int, int], section_name: str) -> None:
    """Attach the view row of each change (detail.row) from its old/new line."""
    for ch in changes[first:]:
        d = ch.detail
        row = None
        if d.get("line_new") is not None:
            row = nmap.get(d["line_new"] - 1)
        if row is None and d.get("line_old") is not None:
            row = omap.get(d["line_old"] - 1)
        if row is not None:
            d["row"] = row
            d["section"] = section_name
