"""Format-agnostic data model shared by every plugin, the Git layer, the API
and the UI.

* ``Change``     - one atomic difference between two versions of a file.
* ``FileDiff``   - the result of comparing two versions (changes + a
                   plugin-specific ``view`` payload used by the visual viewer).
* ``Conflict``   - one decision the user must make during a three-way merge.
* ``MergeSession`` - abstract three-way merge state machine: conflicts are
                   resolved one by one, then an output file is built and
                   validated.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Any, Callable

# --- change categories (drive UI colouring & filtering) --------------------
CAT_ADDED = "added"          # green
CAT_DELETED = "deleted"      # red
CAT_MODIFIED = "modified"    # yellow
CAT_FORMULA = "formula"      # blue
CAT_FORMAT = "format"        # purple
CAT_STRUCTURE = "structure"  # sheets / rows / columns
CAT_METADATA = "metadata"    # workbook-level properties, names, parts

CATEGORIES = [CAT_ADDED, CAT_DELETED, CAT_MODIFIED, CAT_FORMULA, CAT_FORMAT,
              CAT_STRUCTURE, CAT_METADATA]


@dataclass
class Change:
    kind: str                 # e.g. "cell_value", "sheet_renamed", "formula_to_value"
    category: str             # one of CATEGORIES
    scope: str                # "workbook" | "sheet" | "row" | "column" | "cell" | "part" | "file"
    sheet: str | None = None
    ref: str | None = None    # cell/range reference in the NEW version (old ref in detail)
    old: Any = None
    new: Any = None
    detail: dict = field(default_factory=dict)
    description: str = ""
    id: int = 0

    def to_dict(self) -> dict:
        return {
            "id": self.id, "kind": self.kind, "category": self.category,
            "scope": self.scope, "sheet": self.sheet, "ref": self.ref,
            "old": _jsonable(self.old), "new": _jsonable(self.new),
            "detail": _jsonable(self.detail), "description": self.description,
        }


@dataclass
class FileDiff:
    path: str
    format: str
    old_label: str = "old"
    new_label: str = "new"
    changes: list[Change] = field(default_factory=list)
    view: dict = field(default_factory=dict)       # plugin-specific viewer payload
    warnings: list[str] = field(default_factory=list)
    identical: bool = False

    def add(self, change: Change) -> Change:
        change.id = len(self.changes) + 1
        self.changes.append(change)
        return change

    def summary(self) -> dict:
        by_cat: dict[str, int] = {c: 0 for c in CATEGORIES}
        by_kind: dict[str, int] = {}
        for ch in self.changes:
            by_cat[ch.category] = by_cat.get(ch.category, 0) + 1
            by_kind[ch.kind] = by_kind.get(ch.kind, 0) + 1
        return {"total": len(self.changes), "by_category": by_cat, "by_kind": by_kind}

    def to_dict(self) -> dict:
        return {
            "path": self.path, "format": self.format,
            "old_label": self.old_label, "new_label": self.new_label,
            "identical": self.identical,
            "summary": self.summary(),
            "changes": [c.to_dict() for c in self.changes],
            "warnings": list(self.warnings),
            "view": self.view,
        }


# --- merge -----------------------------------------------------------------
CHOICE_OURS = "ours"
CHOICE_THEIRS = "theirs"
CHOICE_BASE = "base"
CHOICE_MANUAL = "manual"

_conflict_ids = itertools.count(1)


@dataclass
class Conflict:
    category: str
    description: str
    sheet: str | None = None
    ref: str | None = None
    base: Any = None
    ours: Any = None
    theirs: Any = None
    options: list[str] = field(default_factory=lambda: [CHOICE_OURS, CHOICE_THEIRS])
    resolution: str | None = None
    manual_value: str | None = None
    id: str = ""
    # internal: apply(choice, manual_value) mutates the merge plan
    apply: Callable[[str, str | None], None] | None = field(default=None, repr=False)

    def __post_init__(self):
        if not self.id:
            self.id = f"c{next(_conflict_ids)}"

    @property
    def resolved(self) -> bool:
        return self.resolution is not None

    def to_dict(self) -> dict:
        return {
            "id": self.id, "category": self.category, "description": self.description,
            "sheet": self.sheet, "ref": self.ref,
            "base": _jsonable(self.base), "ours": _jsonable(self.ours),
            "theirs": _jsonable(self.theirs),
            "options": list(self.options), "resolution": self.resolution,
            "manual_value": self.manual_value,
        }


@dataclass
class MergeNote:
    """Something the merge engine did automatically (for the merge report)."""
    side: str         # "ours" | "theirs" | "both"
    description: str
    sheet: str | None = None
    ref: str | None = None

    def to_dict(self) -> dict:
        return {"side": self.side, "description": self.description,
                "sheet": self.sheet, "ref": self.ref}


@dataclass
class ValidationReport:
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"ok": self.ok, "errors": self.errors, "warnings": self.warnings,
                "checks": self.checks}


class MergeSession:
    """Base class for a plugin's three-way merge.  Subclasses populate
    ``conflicts``, ``notes`` and ``warnings`` and implement ``build_output``
    and ``validate``."""

    format: str = "binary"

    def __init__(self, path: str = ""):
        self.path = path
        self.conflicts: list[Conflict] = []
        self.notes: list[MergeNote] = []
        self.warnings: list[str] = []
        # file-level override: take one side verbatim
        self.whole_file_choice: str | None = None

    # ---- resolution -------------------------------------------------
    def get(self, conflict_id: str) -> Conflict:
        for c in self.conflicts:
            if c.id == conflict_id:
                return c
        raise KeyError(conflict_id)

    def resolve(self, conflict_id: str, choice: str, manual_value: str | None = None) -> Conflict:
        c = self.get(conflict_id)
        if choice not in c.options:
            raise ValueError(f"Option {choice!r} is not available for conflict {conflict_id} "
                             f"(allowed: {', '.join(c.options)})")
        if choice == CHOICE_MANUAL and manual_value is None:
            raise ValueError("A manual resolution requires a value")
        if c.apply is not None:
            c.apply(choice, manual_value)
        c.resolution = choice
        c.manual_value = manual_value if choice == CHOICE_MANUAL else None
        return c

    def resolve_category(self, category: str, choice: str, only_unresolved: bool = True) -> int:
        n = 0
        for c in self.conflicts:
            if c.category == category and (not only_unresolved or not c.resolved) and choice in c.options:
                self.resolve(c.id, choice)
                n += 1
        return n

    def resolve_all(self, choice: str, only_unresolved: bool = True) -> int:
        n = 0
        for c in self.conflicts:
            if (not only_unresolved or not c.resolved) and choice in c.options:
                self.resolve(c.id, choice)
                n += 1
        return n

    def use_whole_file(self, side: str | None) -> None:
        if side not in (None, CHOICE_OURS, CHOICE_THEIRS):
            raise ValueError("side must be 'ours', 'theirs' or None")
        self.whole_file_choice = side

    @property
    def unresolved(self) -> list[Conflict]:
        return [c for c in self.conflicts if not c.resolved]

    @property
    def is_complete(self) -> bool:
        return self.whole_file_choice is not None or not self.unresolved

    # ---- output -----------------------------------------------------
    def build_output(self, allow_unresolved: bool = False) -> bytes:  # pragma: no cover - abstract
        raise NotImplementedError

    def validate(self, data: bytes) -> ValidationReport:  # pragma: no cover - abstract
        raise NotImplementedError

    def to_dict(self) -> dict:
        cats: dict[str, int] = {}
        for c in self.conflicts:
            cats[c.category] = cats.get(c.category, 0) + 1
        return {
            "path": self.path, "format": self.format,
            "complete": self.is_complete,
            "whole_file_choice": self.whole_file_choice,
            "conflict_count": len(self.conflicts),
            "unresolved_count": len(self.unresolved),
            "categories": cats,
            "conflicts": [c.to_dict() for c in self.conflicts],
            "notes": [n.to_dict() for n in self.notes],
            "warnings": list(self.warnings),
        }


def _jsonable(v: Any) -> Any:
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set, frozenset)):
        return [_jsonable(x) for x in v]
    if hasattr(v, "to_dict"):
        return v.to_dict()
    return str(v)
