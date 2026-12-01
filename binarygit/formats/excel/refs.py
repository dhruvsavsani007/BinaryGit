"""A1 reference helpers."""

from __future__ import annotations

import re
from functools import lru_cache

MAX_ROW = 1_048_576
MAX_COL = 16_384
_REF_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?(\d+)$")


@lru_cache(maxsize=20000)
def col_letter(col: int) -> str:
    s = ""
    while col > 0:
        col, rem = divmod(col - 1, 26)
        s = chr(65 + rem) + s
    return s


@lru_cache(maxsize=20000)
def col_index(letters: str) -> int:
    n = 0
    for ch in letters.upper():
        n = n * 26 + (ord(ch) - 64)
    return n


def ref(row: int, col: int) -> str:
    return f"{col_letter(col)}{row}"


def parse_ref(a1: str) -> tuple[int, int]:
    m = _REF_RE.match(a1.strip())
    if not m:
        raise ValueError(f"Invalid cell reference: {a1!r}")
    return int(m.group(2)), col_index(m.group(1))


def parse_range(rng: str) -> tuple[int, int, int, int]:
    """'A1:C3' -> (r1, c1, r2, c2); single cells allowed; whole rows/cols too."""
    rng = rng.strip().replace("$", "")
    if ":" not in rng:
        r, c = parse_ref(rng)
        return r, c, r, c
    a, b = rng.split(":", 1)
    if a.isdigit() and b.isdigit():
        return int(a), 1, int(b), MAX_COL
    if a.isalpha() and b.isalpha():
        return 1, col_index(a), MAX_ROW, col_index(b)
    r1, c1 = parse_ref(a)
    r2, c2 = parse_ref(b)
    return min(r1, r2), min(c1, c2), max(r1, r2), max(c1, c2)


def range_str(r1: int, c1: int, r2: int, c2: int) -> str:
    if (r1, c1) == (r2, c2):
        return ref(r1, c1)
    return f"{ref(r1, c1)}:{ref(r2, c2)}"


def ranges_overlap(a: str, b: str) -> bool:
    for x in a.split():
        for y in b.split():
            ar1, ac1, ar2, ac2 = parse_range(x)
            br1, bc1, br2, bc2 = parse_range(y)
            if ar1 <= br2 and br1 <= ar2 and ac1 <= bc2 and bc1 <= ac2:
                return True
    return False


def cell_sort_key(a1: str) -> tuple[int, int]:
    try:
        return parse_ref(a1)
    except ValueError:
        return (MAX_ROW + 1, 0)
