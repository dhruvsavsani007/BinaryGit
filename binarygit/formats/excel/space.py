"""Combined output coordinate space for a sheet edited structurally on both
sides (rows/columns inserted or deleted by ours *and* theirs).

Given the alignment base->ours and base->theirs of one axis, we lay out the
output axis like a three-way line merge:

    for every gap g between base rows (0 = before row 1):
        base row g (unless deleted by either side)
        rows ours inserted in gap g
        rows theirs inserted in gap g

Every version then gets its own map into the output (``b2out``, ``o2out``,
``t2out``).  If both sides inserted into the *same* gap, the order is
ambiguous: identical insertions are merged into one, different ones are
reported (``conflicting_gaps``) and the caller raises a conflict, just as Git
does for lines inserted at the same place.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from binarygit.formats.excel.align import AxisMap


def _inserted_by_gap(m: AxisMap) -> dict[int, list[int]]:
    """{gap: [side indices inserted after base index gap]}."""
    res: dict[int, list[int]] = {}
    if m.is_identity:
        return res
    last = 0
    for j in range(1, m.n_new + 1):
        b = m.inverse_map(j)
        if b is None:
            res.setdefault(last, []).append(j)
        else:
            last = b
    return res


@dataclass
class AxisSpace:
    b2out: AxisMap
    o2out: AxisMap
    t2out: AxisMap
    conflicting_gaps: list[int] = field(default_factory=list)


def combine_axis(mo: AxisMap, mt: AxisMap,
                 same_insert: Callable[[list[int], list[int]], bool] | None = None) -> AxisSpace:
    n = max(mo.n_old, mt.n_old)
    io, it = _inserted_by_gap(mo), _inserted_by_gap(mt)
    deleted = set(mo.deleted) | set(mt.deleted)
    b2: dict[int, int | None] = {}
    o2: dict[int, int | None] = {}
    t2: dict[int, int | None] = {}
    ins_o_out: list[int] = []
    ins_t_out: list[int] = []
    ins_both: list[int] = []
    conflicts: list[int] = []
    out = 0
    for g in range(0, n + 1):
        if g >= 1:
            if g in deleted:
                b2[g] = None
            else:
                out += 1
                b2[g] = out
        oi, ti = io.get(g, []), it.get(g, [])
        if oi and ti:
            if same_insert is not None and same_insert(oi, ti):
                for j_o, j_t in zip(oi, ti, strict=True):
                    out += 1
                    o2[j_o] = t2[j_t] = out
                    ins_both.append(out)      # new relative to base, present on both sides
                continue
            conflicts.append(g)
        for j in oi:
            out += 1
            o2[j] = out
            ins_o_out.append(out)
        for j in ti:
            out += 1
            t2[j] = out
            ins_t_out.append(out)
    n_out = out
    for side_map, dest in ((mo, o2), (mt, t2)):
        for j in range(1, side_map.n_new + 1):
            if j in dest:
                continue
            b = side_map.inverse_map(j)
            if b is None:
                dest[j] = None
            elif b <= n:
                dest[j] = b2.get(b)
            else:
                # rows appended after the last base row: shift by the net insertions above them
                dest[j] = b + (n_out - n)
    o_deleted = [j for j, v in o2.items() if v is None]
    t_deleted = [j for j, v in t2.items() if v is None]
    b2out = AxisMap(n, n_out, fwd=b2, inserted=sorted(ins_o_out + ins_t_out + ins_both), deleted=sorted(deleted))
    o2out = AxisMap(mo.n_new, n_out, fwd=o2, inserted=sorted(ins_t_out), deleted=sorted(o_deleted))
    t2out = AxisMap(mt.n_new, n_out, fwd=t2, inserted=sorted(ins_o_out), deleted=sorted(t_deleted))
    return AxisSpace(b2out, o2out, t2out, conflicts)


@dataclass
class SheetSpace:
    """All coordinate maps of one sheet (rows and columns)."""
    b2o: tuple[AxisMap, AxisMap]
    b2t: tuple[AxisMap, AxisMap]
    b2out: tuple[AxisMap, AxisMap]
    o2out: tuple[AxisMap, AxisMap]
    t2out: tuple[AxisMap, AxisMap]

    def from_base(self, side: str) -> tuple[AxisMap, AxisMap]:
        return {"o": self.b2o, "t": self.b2t, "b": (AxisMap.identity(0), AxisMap.identity(0))}[side]

    def to_out(self, side: str) -> tuple[AxisMap, AxisMap]:
        return {"o": self.o2out, "t": self.t2out, "b": self.b2out}[side]

    @staticmethod
    def identity_pair(m: tuple[AxisMap, AxisMap]) -> bool:
        return m[0].is_identity and m[1].is_identity
