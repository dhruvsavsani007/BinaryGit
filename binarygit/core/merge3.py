"""Generic three-way merge of ordered sequences (diff3 at item granularity).

Used by every structured-text plugin: JSON arrays, XML child elements, Word
paragraphs, PowerPoint slides and shapes.  The caller describes its items with
three functions:

* ``key(item)``   - hashable identity used to align sequences (e.g. an ``id``
                    attribute, or the canonical content when there is none)
* ``eq(a, b)``    - content equality (may ignore noise such as Word rsids)
* ``sim(a, b)``   - optional 0..1 similarity used to pair *modified* items that
                    no longer share a key (an edited paragraph)

The result is a list of :class:`Slot` objects; each slot holds the output items
for one region.  Conflicts receive the slot so that resolving them later only
replaces that slot's items - the final sequence is ``flatten(slots)``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Callable, Hashable

PAIR_THRESHOLD = 0.5
_MAX_DP = 40_000


@dataclass
class Slot:
    items: list = field(default_factory=list)


def flatten(slots: list[Slot]) -> list:
    return [x for s in slots for x in s.items]


def _pair_similar(a: list, b: list, sim: Callable[[Any, Any], float] | None, threshold: float) -> list[tuple[int, int]]:
    """Monotonic pairing of modified items inside a replace block."""
    n, k = len(a), len(b)
    if sim is None:
        return []
    if n * k > _MAX_DP:
        return [(i, i) for i in range(min(n, k)) if sim(a[i], b[i]) >= threshold]
    s = [[sim(a[i], b[j]) for j in range(k)] for i in range(n)]
    score = [[0.0] * (k + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        for j in range(1, k + 1):
            best = max(score[i - 1][j], score[i][j - 1])
            if s[i - 1][j - 1] >= threshold:
                best = max(best, score[i - 1][j - 1] + 1.0 + s[i - 1][j - 1])
            score[i][j] = best
    pairs = []
    i, j = n, k
    while i > 0 and j > 0:
        v = s[i - 1][j - 1]
        if v >= threshold and abs(score[i][j] - (score[i - 1][j - 1] + 1.0 + v)) < 1e-9:
            pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif score[i][j] == score[i - 1][j]:
            i -= 1
        else:
            j -= 1
    return pairs[::-1]


def align(a: list, b: list, key: Callable[[Any], Hashable], sim: Callable[[Any, Any], float] | None = None,
          threshold: float = PAIR_THRESHOLD) -> list[tuple[int, int]]:
    """Monotonic list of (index in a, index in b) for items that correspond."""
    ka, kb = [key(x) for x in a], [key(x) for x in b]
    if ka == kb:
        return [(i, i) for i in range(len(a))]
    sm = SequenceMatcher(None, ka, kb, autojunk=False)
    pairs: list[tuple[int, int]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            pairs.extend((i1 + d, j1 + d) for d in range(i2 - i1))
        elif tag == "replace":
            pairs.extend((i1 + x, j1 + y) for x, y in _pair_similar(a[i1:i2], b[j1:j2], sim, threshold))
    return pairs


@dataclass
class GapConflict:
    """Both sides changed the same region (insertions / deletions)."""
    base: list
    ours: list
    theirs: list
    slot: Slot
    position: int          # index in base where the region starts


def merge_seq(base: list, ours: list, theirs: list, *, key: Callable[[Any], Hashable],
              eq: Callable[[Any, Any], bool], sim: Callable[[Any, Any], float] | None = None,
              merge_item: Callable[[Any, Any, Any, int, Slot], Any],
              on_gap_conflict: Callable[[GapConflict], None],
              on_theirs: Callable[[list, list], None] | None = None,
              combine_inserts: Callable[[list, list], bool] | None = None,
              positional: Callable[[Any, Any, Any], bool] | None = None,
              threshold: float = PAIR_THRESHOLD) -> list[Slot]:
    """Three-way merge of sequences.

    ``merge_item(b, o, t, base_index, slot)`` is called for items present on
    all three sides (after alignment) and returns the merged item; it decides
    itself whether the item changed and raises conflicts (which may replace
    ``slot.items`` when resolved).  Regions between
    such anchors follow diff3 rules; real clashes go to ``on_gap_conflict``
    (the slot holds ours' items until the conflict is resolved).
    ``combine_inserts(ours_items, theirs_items)`` may accept two different
    insertions at the same place (e.g. items with distinct ids): both are kept,
    ours first.  ``positional(b, o, t)``: when a clashing region has the same
    number of items on all three sides and every position is compatible, the
    items are merged position by position (an edit of the same items).
    """
    bo = dict(align(base, ours, key, sim, threshold))
    bt = dict(align(base, theirs, key, sim, threshold))
    anchors = [i for i in range(len(base)) if i in bo and i in bt]
    slots: list[Slot] = []

    def same(x: list, y: list) -> bool:
        return len(x) == len(y) and all(eq(p, q) for p, q in zip(x, y, strict=False))

    def gap(b0: int, b1: int, o0: int, o1: int, t0: int, t1: int) -> None:
        bg, og, tg = base[b0:b1], ours[o0:o1], theirs[t0:t1]
        if not bg and not og and not tg:
            return
        if same(bg, og):
            if not same(bg, tg) and on_theirs:
                on_theirs(bg, tg)
            slots.append(Slot(list(tg)))
        elif same(bg, tg) or same(og, tg):
            slots.append(Slot(list(og)))
        elif not bg and combine_inserts is not None and combine_inserts(og, tg):
            slots.append(Slot(list(og) + list(tg)))
        elif (positional is not None and len(bg) == len(og) == len(tg)
              and all(positional(x, y, z) for x, y, z in zip(bg, og, tg, strict=False))):
            for k, (x, y, z) in enumerate(zip(bg, og, tg, strict=False)):
                slot = Slot()
                slots.append(slot)
                slot.items = [merge_item(x, y, z, b0 + k, slot)]
        else:
            slot = Slot(list(og))
            slots.append(slot)
            on_gap_conflict(GapConflict(bg, og, tg, slot, b0))

    pb = po = pt = 0
    for i in anchors:
        gap(pb, i, po, bo[i], pt, bt[i])
        slot = Slot()
        slots.append(slot)
        slot.items = [merge_item(base[i], ours[bo[i]], theirs[bt[i]], i, slot)]
        pb, po, pt = i + 1, bo[i] + 1, bt[i] + 1
    gap(pb, len(base), po, len(ours), pt, len(theirs))
    return slots


def text_ratio(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    if len(a) + len(b) > 20_000:
        sa, sb = set(a.split()), set(b.split())
        return 2 * len(sa & sb) / (len(sa) + len(sb) or 1)
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def merge_text(b: str | None, o: str | None, t: str | None) -> tuple[bool, str | None]:
    """Trivial three-way merge of a scalar: (clean, value)."""
    if o == t or t == b:
        return True, o
    if o == b:
        return True, t
    return False, o
