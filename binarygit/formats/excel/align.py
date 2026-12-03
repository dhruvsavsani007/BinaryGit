"""Row / column alignment between two versions of a grid.

An inserted row shifts every cell below it.  A naive cell-by-cell diff would
report hundreds of modifications; instead we align rows (and columns) with a
longest-matching-subsequence algorithm over *row signatures* (values, with
formula references masked so shifted formulas still match) and only then
compare cells pairwise.

The alignment is deliberately conservative: it only reports insertions and
deletions when a large majority of rows still match - otherwise it falls back
to positional (identity) alignment so heavily edited sheets are shown as cell
edits rather than as nonsense structure changes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Callable, Hashable

from binarygit.formats.excel import formula as fx

MAX_ALIGN = 200_000


@dataclass
class AxisMap:
    """Maps old indices (1-based) to new indices along one axis."""
    n_old: int
    n_new: int
    fwd: dict[int, int | None] = field(default_factory=dict)
    inserted: list[int] = field(default_factory=list)   # new indices with no old counterpart
    deleted: list[int] = field(default_factory=list)    # old indices with no new counterpart

    @classmethod
    def identity(cls, n_old: int, n_new: int | None = None) -> "AxisMap":
        return cls(n_old, n_new if n_new is not None else n_old)

    def map(self, i: int) -> int | None:
        if self.is_identity:
            return i
        if i in self.fwd:
            return self.fwd[i]
        if i > self.n_old:
            return i + (self.n_new - self.n_old)
        return i

    def inverse_map(self, j: int) -> int | None:
        """New index -> old index (None for inserted)."""
        if self.is_identity:
            return j
        inv = self.__dict__.get("_inv")
        if inv is None:
            inv = {v: k for k, v in self.fwd.items() if v is not None}
            self.__dict__["_inv"] = inv
        if j in inv:
            return inv[j]
        if j > self.n_new:
            return j - (self.n_new - self.n_old)
        return None

    @property
    def is_identity(self) -> bool:
        return not self.inserted and not self.deleted

    def signature(self) -> tuple:
        return (tuple(self.inserted), tuple(self.deleted))

    def as_callable(self) -> Callable[[int], int | None]:
        return self.map


def _cell_sig(cell) -> Hashable:
    if cell is None:
        return None
    if cell.formula is not None:
        return ("f", fx.strip_refs(cell.formula))
    return cell.content_key()


def _pair_block(a: list, b: list) -> list[tuple[int, int]]:
    """Pair modified rows inside a 'replace' block.  Equal sizes pair
    positionally; otherwise a monotonic DP maximises (number of pairs, shared
    cells) so an inserted row next to an edited row is recognised as such."""
    n, k = len(a), len(b)
    if n == k or n * k > 40_000:
        return [(i, i) for i in range(min(n, k))]
    sa = [set(x) if isinstance(x, tuple) else {x} for x in a]
    sb = [set(x) if isinstance(x, tuple) else {x} for x in b]
    big = 1_000_000
    score = [[0] * (k + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        for j in range(1, k + 1):
            score[i][j] = max(score[i - 1][j], score[i][j - 1],
                              score[i - 1][j - 1] + big + len(sa[i - 1] & sb[j - 1]))
    pairs = []
    i, j = n, k
    while i > 0 and j > 0:
        if score[i][j] == score[i - 1][j - 1] + big + len(sa[i - 1] & sb[j - 1]):
            pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif score[i][j] == score[i - 1][j]:
            i -= 1
        else:
            j -= 1
    return pairs[::-1]


def _align(old_sigs: list, new_sigs: list) -> AxisMap:
    n_old, n_new = len(old_sigs), len(new_sigs)
    if old_sigs == new_sigs:
        return AxisMap.identity(n_old, n_new)
    if n_old > MAX_ALIGN or n_new > MAX_ALIGN:
        return AxisMap.identity(n_old, n_new)
    sm = SequenceMatcher(None, old_sigs, new_sigs, autojunk=n_old > 2000)
    m = AxisMap(n_old, n_new)
    equal = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            equal += i2 - i1
            for k in range(i2 - i1):
                m.fwd[i1 + k + 1] = j1 + k + 1
        elif tag == "replace":
            pairs = _pair_block(old_sigs[i1:i2], new_sigs[j1:j2])
            po = {a for a, _ in pairs}
            pn = {b for _, b in pairs}
            for a, b in pairs:
                m.fwd[i1 + a + 1] = j1 + b + 1
            for a in range(i2 - i1):
                if a not in po:
                    m.fwd[i1 + a + 1] = None
                    m.deleted.append(i1 + a + 1)
            for b in range(j2 - j1):
                if b not in pn:
                    m.inserted.append(j1 + b + 1)
        elif tag == "delete":
            for k in range(i1, i2):
                m.fwd[k + 1] = None
                m.deleted.append(k + 1)
        elif tag == "insert":
            for k in range(j1, j2):
                m.inserted.append(k + 1)
    if m.is_identity:
        return AxisMap.identity(n_old, n_new)
    # pure append at the end does not shift anything -> not structural
    last_mapped = max((j for j in m.fwd.values() if j is not None), default=0)
    if not m.deleted and all(j > last_mapped for j in m.inserted):
        return AxisMap.identity(n_old, n_new)
    # conservative: most non-empty content must have matched exactly
    non_empty = sum(1 for s in old_sigs if s)
    matched_non_empty = sum(1 for i, j in m.fwd.items()
                            if j is not None and old_sigs[i - 1] and old_sigs[i - 1] == new_sigs[j - 1])
    if non_empty == 0 or matched_non_empty < 0.6 * non_empty:
        return AxisMap.identity(n_old, n_new)
    # an insertion plus a deletion that explains no more than leaving everything in place
    # (identical neighbouring rows / columns) is not a move
    if n_old == n_new and sum(1 for a, b in zip(old_sigs, new_sigs, strict=True) if a and a == b) >= matched_non_empty:
        return AxisMap.identity(n_old, n_new)
    # reject alignments that do not actually move any content (padding noise)
    if all(m.fwd.get(i) == i for i in range(1, n_old + 1) if old_sigs[i - 1]):
        return AxisMap.identity(n_old, n_new)
    return m


def align_sheets(old_cells: dict, new_cells: dict, sig_cache: dict | None = None,
                 same: bool = False) -> tuple[AxisMap, AxisMap]:
    """Return (row_map, col_map) mapping old coordinates to new ones.
    ``same``: the caller knows both grids are identical (same sheet XML and
    shared strings) - no alignment needed."""
    n_old_r = max((r for r, _ in old_cells), default=0)
    n_old_c = max((c for _, c in old_cells), default=0)
    if same:
        return AxisMap.identity(n_old_r, n_old_r), AxisMap.identity(n_old_c, n_old_c)
    n_new_r = max((r for r, _ in new_cells), default=0)
    n_new_c = max((c for _, c in new_cells), default=0)
    if n_old_r == 0 or n_new_r == 0:
        return AxisMap.identity(n_old_r, n_new_r), AxisMap.identity(n_old_c, n_new_c)
    osig = sig_cache.get(id(old_cells)) if sig_cache is not None else None
    if osig is None:
        osig = {k: _cell_sig(c) for k, c in old_cells.items()}
        if sig_cache is not None:
            sig_cache[id(old_cells)] = osig
    nsig = {k: _cell_sig(c) for k, c in new_cells.items()}

    def row_sigs(sig, nr, nc, cmap=None):
        rows: list[list] = [[] for _ in range(nr)]
        for (r, c), s in sig.items():
            if s is None:
                continue
            cc = cmap(c) if cmap else c
            if cc is None:
                continue
            rows[r - 1].append((cc, s))
        return [tuple(sorted(x, key=repr)) for x in rows]

    def row_bags(sig, nr):
        """Column-position independent row signature (multiset of values):
        robust when columns are inserted at the same time as rows."""
        return row_sigs(sig, nr, 0, lambda c: 0)

    def col_sigs(sig, nr, nc, rmap=None):
        cols: list[list] = [[] for _ in range(nc)]
        for (r, c), s in sig.items():
            if s is None:
                continue
            rr = rmap(r) if rmap else r
            if rr is None:
                continue
            cols[c - 1].append((rr, s))
        return [tuple(sorted(x, key=lambda t: t[0])) for x in cols]

    # pass 1: rows on raw positions, then columns restricted to aligned rows
    rmap = _align(row_sigs(osig, n_old_r, n_old_c), row_sigs(nsig, n_new_r, n_new_c))
    if rmap.is_identity:
        rmap = _align(row_bags(osig, n_old_r), row_bags(nsig, n_new_r))
    keep_old_row = (lambda r: r) if rmap.is_identity else (lambda r: r if rmap.map(r) is not None else None)
    cmap = _align(col_sigs(osig, n_old_r, n_old_c, keep_old_row),
                  col_sigs(nsig, n_new_r, n_new_c, rmap.inverse_map))
    if not cmap.is_identity:
        # pass 2: re-align rows with the column mapping applied
        keep_old_col = lambda c: c if cmap.map(c) is not None else None  # noqa: E731
        rmap = _align(row_sigs(osig, n_old_r, n_old_c, keep_old_col),
                      row_sigs(nsig, n_new_r, n_new_c, cmap.inverse_map))
    return rmap, cmap
